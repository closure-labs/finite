#!/usr/bin/env python3
"""The native installer's disk choice, layout and command contract, without touching disks."""
from contextlib import nullcontext, redirect_stdout
from errno import EIO
import hashlib
from importlib.machinery import SourceFileLoader
import importlib.util
from io import BytesIO, StringIO
import json
import dataclasses
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace
import unittest
from subprocess import CalledProcessError, CompletedProcess
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/native-installer/finite-native-install'
loader = SourceFileLoader('finite_native_install', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
installer = importlib.util.module_from_spec(spec)
sys.path[:0] = [str(ROOT / 'scripts/native-installer'), str(ROOT / 'files/system/usr/libexec/finite')]
loader.exec_module(installer)
import kiri_smoke
import serial_records

GIB = 1024**3
PINS = {'schema': 3, 'bootcSha256': 'b' * 64, 'bootcVersion': '1.17.5', 'payloadDigest': 'sha256:' + 'a' * 64,
        'sourceImgref': 'oci:/usr/lib/finite/installer/payload',
        'targetImgref': 'ghcr.io/closure-labs/finite:finite-native'}


def disk(path='/dev/nvme0n1', by_id='nvme-KIOXIA_512GB_X', size=512 * GIB, **changes):
    values = dict(path=path, by_id=by_id, size=size, model='KIOXIA', removable=False,
                  read_only=False, mounted=False, holds_boot_medium=False)
    values.update(changes)
    return installer.Disk(**values)


class DiskChoice(unittest.TestCase):
    def test_last_moment_disk_and_stable_id_changes_prevent_the_wipe(self):
        with tempfile.TemporaryDirectory() as temporary:
            ids = Path(temporary)
            device = ids / 'device'
            device.touch()
            selected = disk(path=str(device))
            link = ids / selected.by_id
            link.symlink_to(device)
            installer.revalidate_disk(selected, [selected], ids)
            for current in ([], [dataclasses.replace(selected, mounted=True)],
                            [dataclasses.replace(selected, active_holders=True)],
                            [dataclasses.replace(selected, size=selected.size + GIB)]):
                with self.subTest(current=current), self.assertRaises(installer.InstallError):
                    installer.revalidate_disk(selected, current, ids)
            other = ids / 'other'
            other.touch()
            link.unlink()
            link.symlink_to(other)
            with self.assertRaisesRegex(installer.InstallError, 'stable disk ID changed'):
                installer.revalidate_disk(selected, [selected], ids)

    def test_unsafe_disks_are_never_offered(self):
        cases = {'holds the installer boot medium': dict(holds_boot_medium=True),
                 'has mounted filesystems or active swap': dict(mounted=True),
                 'is read-only': dict(read_only=True),
                 'is smaller than 64 GiB': dict(size=63 * GIB),
                 'has no stable /dev/disk/by-id name': dict(by_id=''),
                 'has active device-mapper, RAID or other block-device holders': dict(active_holders=True)}
        for reason, change in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(disk(**change).refusal(), reason)
        self.assertIsNone(disk().refusal())

    def test_typed_disk_id_is_required(self):
        out = []
        with self.assertRaisesRegex(installer.InstallError, 'nothing was changed'):
            installer.choose([disk()], ask=lambda _: 'yes', say=out.append)
        self.assertEqual(installer.choose([disk()], ask=lambda _: 'nvme-KIOXIA_512GB_X', say=out.append), disk())
        self.assertTrue(any('permanently erased' in line for line in out))

    def test_multiple_disks_require_an_explicit_eligible_path(self):
        usb = disk('/dev/sda', 'usb-Live', 32 * GIB, holds_boot_medium=True)
        second = disk('/dev/sdb', 'ata-Second', 1000 * GIB)
        answers = iter(['/dev/sdb', 'ata-Second'])
        self.assertEqual(installer.choose([disk(), usb, second], ask=lambda _: next(answers), say=lambda _: None),
                         second)
        with self.assertRaisesRegex(installer.InstallError, 'No eligible disk'):
            installer.choose([disk(), usb, second], ask=lambda _: '/dev/sda', say=lambda _: None)
        with self.assertRaisesRegex(installer.InstallError, 'No disk is eligible'):
            installer.choose([usb], ask=lambda _: '', say=lambda _: None)


class Layout(unittest.TestCase):
    def test_partition_names_follow_kernel_rules(self):
        self.assertEqual(installer.partition('/dev/nvme0n1', 3), '/dev/nvme0n1p3')
        self.assertEqual(installer.partition('/dev/mmcblk0', 1), '/dev/mmcblk0p1')
        self.assertEqual(installer.partition('/dev/sda', 2), '/dev/sda2')
        self.assertEqual(installer.partition('/dev/vdb', 1), '/dev/vdb1')

    def test_gpt_layout_matches_the_vm_qualified_xbootldr_install(self):
        layout = installer.layout()
        self.assertIn('size=600MiB,type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B', layout)
        self.assertIn('size=4096MiB,type=BC13C2FF-59E6-4262-A352-B275FD6F7172', layout)
        # The root is the discoverable x86-64 type and takes the rest of the disk.
        self.assertTrue(layout.rstrip().endswith('type=4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709,name=finite-root'))
        vm = (ROOT / 'scripts/vm-composefs/install-xbootldr.sh').read_text()
        for guid in (installer.ESP_TYPE, installer.XBOOTLDR_TYPE, installer.ROOT_TYPE):
            self.assertIn(guid, vm)


class Plan(unittest.TestCase):
    def argv(self, steps, first):
        matches = [step for step in steps if step.argv[0] == first]
        self.assertEqual(len(matches), 1, first)
        return matches[0]

    def test_bootc_installs_composefs_systemd_boot_without_kernel_arguments(self):
        steps = installer.plan(disk(), PINS)
        bootc = next(step.argv for step in steps if step.argv[:3] == ('bootc', 'install', 'to-filesystem'))
        for flag in ('--composefs-backend', '--generic-image', '--skip-fetch-check'):
            self.assertIn(flag, bootc)
        self.assertEqual(bootc[bootc.index('--bootloader') + 1], 'systemd')
        self.assertEqual(bootc[bootc.index('--source-imgref') + 1], PINS['sourceImgref'])
        self.assertEqual(bootc[bootc.index('--target-imgref') + 1], PINS['targetImgref'])
        self.assertNotIn('--karg', bootc)
        self.assertNotIn('--skip-finalize', bootc)
        self.assertEqual(bootc[-1], str(installer.TARGET))

    def test_destructive_order_and_target_devices(self):
        steps = installer.plan(disk(), PINS)
        order = [step.argv[0] for step in steps]
        self.assertEqual(order[0], 'sfdisk')
        self.assertLess(order.index('cryptsetup'), order.index('mkfs.ext4'))
        self.assertLess(order.index('bootc'), order.index('efibootmgr'))
        self.assertEqual(order[-3:], ['umount', 'cryptsetup', 'sync'])
        luks = next(step.argv for step in steps if step.argv[:2] == ('cryptsetup', 'luksFormat'))
        self.assertEqual(luks[-1], '/dev/nvme0n1p3')
        fats = [step.argv[-1] for step in steps if step.argv[0] == 'mkfs.fat']
        self.assertEqual(fats, ['/dev/nvme0n1p1', '/dev/nvme0n1p2'])
        self.assertEqual(self.argv(steps, 'mkfs.ext4').argv,
                         ('mkfs.ext4', '-O', 'verity', '-L', 'finiteroot', '/dev/mapper/root'))
        efi = self.argv(steps, 'efibootmgr').argv
        self.assertEqual(efi[efi.index('--loader') + 1], r'\EFI\finite\shimx64.efi')
        self.assertEqual(efi[efi.index('--disk') + 1], '/dev/nvme0n1')

    def test_scratch_space_moves_onto_the_target_before_bootc(self):
        steps = installer.plan(disk(), PINS)
        binds = [i for i, s in enumerate(steps) if s.argv[:2] == ('mount', '--bind')]
        bootc = next(i for i, s in enumerate(steps) if s.argv[0] == 'bootc')
        self.assertEqual(len(binds), 2)
        self.assertLess(binds[1], bootc)
        scratch = steps[binds[0]].argv[2]
        self.assertTrue(scratch.startswith(str(installer.TARGET) + '/'))
        self.assertEqual(steps[binds[0]].argv[3], scratch)
        self.assertEqual(steps[binds[1]].argv[2:], (scratch, '/var/tmp'))
        release = next(i for i, step in enumerate(steps) if step.argv == ('umount', scratch))
        reopen = next(i for i, step in enumerate(steps)
                      if step.argv == ('mount', '-o', 'remount,rw', str(installer.TARGET)))
        remove = next(i for i, step in enumerate(steps) if step.argv[0] == 'rm')
        self.assertLess(bootc, release)
        self.assertLess(release, reopen)
        self.assertLess(reopen, remove)

    def test_optional_key_enrollment(self):
        plain = installer.plan(disk(), PINS, recovery_key=False)
        self.assertFalse(any(step.argv[0] == 'systemd-cryptenroll' for step in plain))
        both = installer.plan(disk(), PINS, fido2=True)
        enrolls = [step for step in both if step.argv[0] == 'systemd-cryptenroll']
        self.assertEqual([step.argv[1] for step in enrolls], ['--recovery-key', '--fido2-device=auto'])
        self.assertTrue(all(step.secret == 'env' and step.interactive for step in enrolls))

    def test_rendered_plan_never_contains_the_passphrase(self):
        rendered = json.dumps([step.render() for step in installer.plan(disk(), PINS, fido2=True)])
        self.assertIn('<passphrase>', rendered)
        self.assertNotIn('correct horse', rendered)

    def test_installed_state_and_signed_payload_supply_the_efi_transaction(self):
        steps = installer.plan(disk(), PINS)
        deployment = str(installer.DEPLOYMENT)
        mount = ('bootc', 'install', 'mount', '--sysroot', str(installer.TARGET), '--latest', deployment)
        updater = self.argv(steps, '/usr/bin/python3').argv
        self.assertEqual(updater[:2], ('/usr/bin/python3', '/usr/libexec/finite/update-efi'))
        unit = ROOT / 'files/system/usr/lib/systemd/system/finite-efi-update.service'
        self.assertIn('ExecStart=' + ' '.join(updater[:2]), unit.read_text().splitlines())
        self.assertEqual(updater[updater.index('--install-root') + 1], deployment)
        self.assertEqual(updater[updater.index('--state') + 1], deployment + '/var/lib/finite/efi-updates')
        commands = [step.argv for step in steps]
        self.assertLess(commands.index(('mount', '-o', 'remount,rw', str(installer.TARGET))),
                        commands.index(mount))
        self.assertLess(commands.index(mount), commands.index(updater))
        finish = ('mount', '-o', 'remount,ro', str(installer.TARGET))
        release = ('umount', '--recursive', deployment)
        self.assertLess(commands.index(updater), commands.index(release))
        self.assertLess(commands.index(release), commands.index(finish))
        self.assertLess(commands.index(finish),
                        next(i for i, command in enumerate(commands) if command[0] == 'efibootmgr'))


class Execute(unittest.TestCase):
    def test_passphrase_routing_and_stop_on_failure(self):
        calls = []

        class Result:
            def __init__(self, code):
                self.returncode = code

        def run(argv, input=None, text=None, env=None):
            calls.append((argv, input, (env or {}).get('PASSWORD')))
            return Result(1 if argv[0] == 'mkfs.fat' else 0)

        steps = installer.plan(disk(), PINS, fido2=True)
        with self.assertRaisesRegex(installer.InstallError, r'Format the ESP\) with exit status 1'):
            installer.execute(steps, 'correct horse battery', run=run, say=lambda _: None)
        by_tool = {}
        for argv, stdin, password in calls:
            by_tool.setdefault(argv[0], []).append((stdin, password))
        self.assertEqual(by_tool['cryptsetup'], [('correct horse battery', None)] * 2)
        self.assertEqual(by_tool['systemd-cryptenroll'], [(None, 'correct horse battery')] * 2)
        self.assertEqual(by_tool['sfdisk'][0][0], installer.layout())
        self.assertNotIn('bootc', by_tool)


class Environment(unittest.TestCase):
    def test_embedded_layout_cannot_substitute_another_manifest_or_profile(self):
        good = {'Digest': PINS['payloadDigest'], 'Architecture': 'amd64', 'Os': 'linux',
                'Labels': {'io.finite.profile': 'finite-native',
                           'io.finite.boot-architecture': 'native-composefs'}}
        installer.verify_payload(PINS, good)
        for change in ({'Digest': 'sha256:' + 'f' * 64}, {'Architecture': 'arm64'},
                       {'Os': 'other'}, {'Labels': {'io.finite.profile': 'finite'}},
                       {'Labels': {'io.finite.profile': 'finite-native-dev',
                                   'io.finite.boot-architecture': 'native-composefs'}}):
            with self.subTest(change=change), self.assertRaisesRegex(installer.InstallError, 'Embedded payload'):
                installer.verify_payload(PINS, {**good, **change})

    def test_wrong_repository_default_tag_and_source_transport_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            args = dict(efi_dir=Path(temporary), cmdline='finite.native-installer=1',
                        bootc_version='bootc 1.17.5', bootc_sha256=PINS['bootcSha256'])
            for change in ({'targetImgref': 'ghcr.io/closure-labs/finite:latest'},
                           {'targetImgref': 'ghcr.io/closure-labs/finite-native:latest'},
                           {'sourceImgref': 'docker://ghcr.io/closure-labs/finite:finite-native'},
                           {'sourceImgref': 'oci:/var/tmp/other-payload'},
                           {'sourceImgref': 'containers-storage:ghcr.io/closure-labs/finite:finite-native'},
                           {'bootcSha256': ''}, {'schema': True}):
                with self.subTest(change=change), self.assertRaises(installer.InstallError):
                    installer.check_environment({**PINS, **change}, **args)

    def test_payload_failure_stops_before_disk_selection_and_execution(self):
        with patch.object(installer, 'load_pins', return_value=PINS), \
                patch.object(installer, 'check_environment'), \
                patch.object(installer, 'verify_payload', side_effect=installer.InstallError('bad payload')), \
                patch.object(installer, 'discover') as discover, patch.object(installer, 'execute') as execute:
            self.assertEqual(installer.main(['install']), 1)
            discover.assert_not_called()
            execute.assert_not_called()

    def test_requires_uefi_installer_media_and_pinned_runtime(self):
        with tempfile.TemporaryDirectory() as temporary:
            efi = Path(temporary)
            good = dict(efi_dir=efi, cmdline='quiet finite.native-installer=1', bootc_version='bootc 1.17.5', bootc_sha256=PINS['bootcSha256'])
            installer.check_environment(PINS, **good)
            for change, message in [(dict(efi_dir=efi / 'missing'), 'UEFI'),
                                    (dict(cmdline='quiet'), 'installer media'),
                                    (dict(bootc_version='bootc 1.17.4'), 'differs from the pinned'),
                                    (dict(bootc_sha256='c' * 64), 'runtime bytes differ')]:
                with self.subTest(change=change), self.assertRaisesRegex(installer.InstallError, message):
                    installer.check_environment(PINS, **{**good, **change})
            for pins, message in [({**PINS, 'payloadDigest': 'latest'}, 'immutable'),
                                  ({**PINS, 'schema': 1}, 'Invalid'),
                                  ({k: v for k, v in PINS.items() if k != 'targetImgref'}, 'targetImgref')]:
                with self.subTest(pins=pins), self.assertRaisesRegex(installer.InstallError, message):
                    installer.check_environment(pins, **good)

    def test_passphrase_rules(self):
        answers = iter(['short'])
        with self.assertRaisesRegex(installer.InstallError, 'at least 12'):
            installer.passphrase(read=lambda _: next(answers))
        answers = iter(['correct horse battery', 'different words here'])
        with self.assertRaisesRegex(installer.InstallError, 'differ'):
            installer.passphrase(read=lambda _: next(answers))


class Placement(unittest.TestCase):
    def test_staged_object_readback_flushes_then_checks_the_whole_store(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary)
            objects = target / 'composefs/objects/ab'
            filesystem = Mock()
            with patch.object(installer, 'DROP_CACHES', filesystem.cache), patch.object(
                    installer.subprocess, 'run', filesystem.sync):
                with self.assertRaisesRegex(ValueError, 'no composefs object store'):
                    installer.verify_staged_objects(target)
                self.assertEqual(filesystem.mock_calls, [])
                objects.mkdir(parents=True)
                with self.assertRaisesRegex(ValueError, 'object store is empty'):
                    installer.verify_staged_objects(target)
                stream = BytesIO(b'a' * (2 * 1024 * 1024 + 1))
                obj = objects / 'file'
                obj.touch()
                filesystem.reset_mock()
                with redirect_stdout(StringIO()) as output, patch.object(Path, 'open', return_value=stream), patch.object(
                        stream, 'read', wraps=stream.read) as read:
                    self.assertEqual(installer.main(['verify-staged-objects', str(target)]), 0)
                self.assertIn('Read back 1 staged composefs objects', output.getvalue())
                self.assertEqual(read.call_count, 4)
                self.assertEqual(filesystem.mock_calls, [
                    call.sync(['sync', '-f', target], check=True, timeout=300), call.cache.write_text('3\n')
                ])

    def test_ukis_and_entries_must_be_on_xbootldr_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary)
            with self.assertRaisesRegex(installer.InstallError, 'No UKI'):
                installer.verify_placement(target)
            (target / 'boot/EFI/Linux/bootc').mkdir(parents=True)
            (target / 'boot/EFI/Linux/bootc/finite.efi').write_bytes(b'uki')
            with self.assertRaisesRegex(installer.InstallError, 'No boot entry'):
                installer.verify_placement(target)
            (target / 'boot/loader/entries').mkdir(parents=True)
            (target / 'boot/loader/entries/finite.conf').write_text('uki /EFI/Linux/finite.efi\n')
            installer.verify_placement(target)
            (target / 'efi/EFI/Linux/bootc').mkdir(parents=True)
            (target / 'efi/EFI/Linux/bootc/stray.efi').write_bytes(b'uki')
            with self.assertRaisesRegex(installer.InstallError, 'ESP instead'):
                installer.verify_placement(target)


class TargetConfiguration(unittest.TestCase):
    def test_boot_mounts_replace_stale_entries_and_keep_other_fstab_content(self):
        with tempfile.TemporaryDirectory() as temporary:
            deployment = Path(temporary)
            setup = deployment / 'usr/lib/composefs/setup-root-conf.toml'
            setup.parent.mkdir(parents=True)
            setup.touch()
            fstab = deployment / 'etc/fstab'
            fstab.parent.mkdir()
            original = '# Existing entries\nUUID=other /var/log ext4 defaults 0 0\n'
            fstab.write_text(original + 'UUID=old /boot vfat defaults 0 0\nUUID=old /efi vfat defaults 0 0\n')
            esp = '11111111-1111-1111-1111-111111111111'
            xbootldr = '22222222-2222-2222-2222-222222222222'
            with patch.object(Path, 'is_mount', return_value=True), patch(
                'subprocess.check_output', side_effect=[f'{esp} vfat\n', f'{xbootldr} vfat\n'] * 2
            ) as read_mount:
                installer.configure_target(deployment)
                installer.configure_target(deployment)
            self.assertEqual([c.args[0][-1] for c in read_mount.call_args_list],
                             [str(installer.TARGET / name) for name in ('efi', 'boot')] * 2)
            self.assertEqual(fstab.read_text(), original + f'PARTUUID={esp} /efi vfat umask=0077 0 0\n'
                             f'PARTUUID={xbootldr} /boot vfat ro,umask=0077 0 0\n')
            self.assertTrue(json.loads((deployment / 'etc/finite/bootloader.json').read_text())['manageFallback'])
            with patch.object(Path, 'is_mount', return_value=True), patch(
                'subprocess.check_output', side_effect=[f'{esp} vfat\n'] * 2
            ), self.assertRaisesRegex(installer.InstallError, 'distinct partitions'):
                installer.configure_target(deployment)


class Enrollment(unittest.TestCase):
    def test_pre_enrolled_keys_skip_prompt_and_missing_key_is_queued(self):
        with tempfile.TemporaryDirectory() as temporary:
            boot = Path(temporary) / 'boot.der'
            module = Path(temporary) / 'module.der'
            boot.write_bytes(b'boot cert')
            module.write_bytes(b'module cert')
            with patch.object(installer, 'MOK_BOOT_CERT', boot), patch.object(installer, 'MODULE_CERT', module):
                for exports, missing in (([boot, module], []), ([module], [boot])):
                    commands = []

                    def run(argv, **kwargs):
                        commands.append(argv)
                        if argv[1] == '--export':
                            destination = Path(kwargs['cwd'])
                            for index, cert in enumerate(exports):
                                (destination / f'MOK-{index}.der').write_bytes(cert.read_bytes())
                        return CompletedProcess(argv, 0)

                    with patch.object(installer, 'print', create=True):
                        installer.enroll_mok(run)
                    expected = [['mokutil', '--export']]
                    if missing:
                        expected.append(['mokutil', '--import', *map(str, missing)])
                    self.assertEqual(commands, expected)

    def test_failed_mok_export_does_not_queue_enrollment(self):
        with patch('subprocess.run', side_effect=CalledProcessError(1, ['mokutil', '--export'])) as run:
            with self.assertRaises(CalledProcessError):
                installer.enroll_mok(run)
            run.assert_called_once()


class Media(unittest.TestCase):
    directory = ROOT / 'scripts/native-installer'

    def test_live_kernel_argument_matches_installer_and_service(self):
        lock = json.loads((ROOT / 'sources/native-installer.json').read_text())
        iso = (self.directory / 'iso.yaml').read_text()
        argument = lock['liveKernelArgument']
        self.assertIn('  - ' + argument, iso)
        self.assertIn('label: ' + lock['isoLabel'], iso)
        self.assertLessEqual(len(lock['isoLabel']), 32)
        service = (self.directory / 'finite-native-installer.service').read_text()
        self.assertIn('ConditionKernelCommandLine=' + argument, service)
        self.assertIn('ExecStart=/usr/libexec/finite/finite-native-install install', service)
        self.assertIn(argument, SCRIPT.read_text())

    def test_containerfile_builds_live_media_from_the_exact_payload(self):
        content = (self.directory / 'Containerfile').read_text()
        self.assertIn('FROM ${PAYLOAD}', content)
        self.assertIn('--add dmsquash-live', content)
        self.assertIn('find /kernel', content)
        self.assertIn('install -m644 "/kernel/$kver/vmlinuz"', content)
        self.assertIn('--omit \'bootc ostree\'', content)
        self.assertIn('/usr/share/finite/bootc-runtime.json', content)
        self.assertIn('grub2-efi-x64-cdboot', content)
        self.assertIn('cp -ra /usr/lib/efi/*/*/EFI /boot/efi', content)
        self.assertIn('COPY iso.yaml /usr/lib/image-builder/bootc/iso.yaml', content)
        self.assertIn('/usr/libexec/finite/finite-native-install', content)
        self.assertIn('systemctl enable finite-native-installer.service', content)
        self.assertIn('source="oci:$directory/payload"', content)
        self.assertIn('skopeo inspect --raw "$source" | sha256sum', content)
        # The plan calls the installed copy for placement checks.
        steps = installer.plan(disk(), PINS)
        self.assertTrue(any(step.argv[0] == '/usr/libexec/finite/finite-native-install' for step in steps))
        self.assertEqual(str(installer.PINS), '/usr/lib/finite/installer/pins.json')

    def test_builder_is_pinned_by_digest_and_uses_generic_iso(self):
        lock = json.loads((ROOT / 'sources/native-installer.json').read_text())['imageBuilder']
        self.assertEqual(lock['image'], 'ghcr.io/osbuild/image-builder-cli')
        self.assertRegex(lock['digest'], r'^sha256:[0-9a-f]{64}$')
        self.assertEqual(lock['imageType'], 'generic-iso')
        script = (self.directory / 'build-iso.sh').read_text()
        self.assertIn('.imageBuilder.digest', script)
        self.assertIn('cosign verify', script)
        self.assertIn('--volume "$payload_archive:/run/finite-payload.oci.tar:ro"', script)
        self.assertNotIn('--bootc-installer-payload-ref', script)
        self.assertNotIn('anaconda-iso', script)

    def test_vm_signed_media_is_limited_to_live_validation_branches(self):
        import yaml
        branches = set()
        for workflow in ('native-iso-validation', 'native-lifecycle-validation', 'native-migration-rehearsal'):
            source = (ROOT / '.github/workflows' / f'{workflow}.yml').read_text()
            document = yaml.safe_load(source)
            branches.update(document.get('on', document.get(True))['push']['branches'])
        script = (self.directory / 'build-iso.sh').read_text()
        selector = script.split('case ${GITHUB_REF:-} in', 1)[1].split('esac', 1)[0]
        self.assertEqual(set(re.findall(r'refs/heads/([^|)\s]+)', selector)), branches)
        self.assertIn('*) exit 2 ;;', selector)

    def test_migration_rescue_supplies_the_ostree_default_for_legacy_install(self):
        container = (self.directory / 'Containerfile').read_text()
        before, migration = container.split('if [ "$MIGRATION" = true ]; then', 1)
        migration, after = migration.split('    fi\n', 1)
        setup = '/etc/ostree/prepare-root.conf'
        self.assertIn('test "$VALIDATION" = true', migration)
        self.assertIn(setup, migration)
        self.assertNotIn(setup, before + after)
        guest = (self.directory / 'migration-guest.py').read_text()
        self.assertIn("(TARGET / 'ostree/repo/config').is_file()", guest)
        self.assertIn("'--composefs-backend', '--bootloader', 'systemd'", guest)

    def test_migration_stops_on_staged_object_eio_before_mount_or_activation(self):
        native = runpy.run_path(str(self.directory / 'migration-guest.py'))['native']
        with tempfile.TemporaryDirectory() as temporary:
            top = Path(temporary)
            target, deployment = top / 'target', top / 'deployment'
            shim = target / 'efi/EFI/fedora/shimx64.efi'
            shim.parent.mkdir(parents=True)
            shim.write_bytes(b'legacy shim')
            obj = target / 'composefs/objects/ab/uki'
            obj.parent.mkdir(parents=True)
            obj.touch()
            failed_read = Mock(side_effect=[b'a' * (1024 * 1024), OSError(EIO, 'Input/output error')])
            placement = Mock(side_effect=AssertionError('Placement ran before integrity was checked'))
            rescue = {'load_pins': Mock(return_value=PINS), 'check_environment': Mock(),
                      'verify_payload': Mock(), 'verify_placement': placement,
                      'verify_staged_objects': installer.verify_staged_objects}
            open_path = Path.open

            def read(path, *args, **kwargs):
                if path == obj:
                    return nullcontext(SimpleNamespace(read=failed_read))
                return open_path(path, *args, **kwargs)

            with patch.dict(native.__globals__, TOP=top, TARGET=target, DEPLOYMENT=deployment,
                            mount=Mock(), process=Mock(), boot_firmware=Mock(return_value=([], '0003'))), \
                    patch('runpy.run_path', return_value=rescue), patch.object(Path, 'open', read), \
                    patch.object(installer, 'DROP_CACHES', top / 'drop-caches'), \
                    patch.object(installer.subprocess, 'run'):
                with self.assertRaisesRegex(ValueError, 'composefs/objects/ab/uki: Input/output error'):
                    native('/dev/vdb', 'native')
            placement.assert_not_called()
            self.assertEqual(failed_read.call_count, 2)
            self.assertFalse(deployment.exists())

    def test_migration_rescue_arms_the_iso_gpt_entry_without_reordering(self):
        module = runpy.run_path(str(self.directory / 'observe-migration.py'))
        arm_rescue = module['arm_rescue']
        disk = Path('/dev/vdb')
        uuid = '764a2f75-84eb-4586-a4e3-ad5375069711'
        esp_type = 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b'
        dump = {'partitiontable': {'label': 'gpt', 'partitions': [
            {'node': '/dev/vdb2', 'type': esp_type.upper(), 'uuid': uuid.upper()}]}}
        order = '0003,0000,0001,0002,0004'
        initial = f'BootOrder: {order}\nBoot0002* UEFI Misc Device PciRoot(0x0)/Pci(0x2,0x0)'
        loader = r'\EFI\BOOT\BOOTX64.EFI'
        new = f'Boot0005* Finite migration rescue HD(2,GPT,{uuid},0x100,0x200)/File({loader})'
        for valid in (True, False):
            with self.subTest(valid=valid):
                discovered = new if valid else new.replace(uuid, 'deadbeef')
                command = Mock(side_effect=['1', json.dumps(dump), '2', '1', initial, '',
                                            initial + '\n' + discovered, '',
                                            f'BootNext: 0005\nBootOrder: {order}'])
                media = SimpleNamespace(resolve=lambda **kwargs: disk)
                with patch.dict(arm_rescue.__globals__, Path=lambda _: media, run=command):
                    if valid:
                        self.assertEqual(arm_rescue(order, '0003'), ('0005', uuid))
                    else:
                        with self.assertRaises(ValueError):
                            arm_rescue(order, '0003')
                command.assert_any_call('efibootmgr', '--create-only', '--disk', disk, '--part', '2',
                                        '--label', 'Finite migration rescue', '--loader', loader)
                self.assertEqual(('efibootmgr', '--bootnext', '0005') in [call.args for call in command.call_args_list], valid)

    def test_capped_guest_keeps_the_complete_failure_line_in_its_serial_log(self):
        spec = importlib.util.spec_from_file_location('qualify_iso', self.directory / 'qualify-iso.py')
        qual = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(qual)
        for message in (b'Installation stopped: Embedded payload manifest digest differs',
                        b'FINITE_NATIVE_FRESH_BOOT_FAILED The installed EFI updater failed'):
            with self.subTest(message=message):
                guest = qual.Guest.__new__(qual.Guest)
                guest.deadline = time.monotonic() + 10
                guest.output = b''
                guest.log = BytesIO()
                guest.selector = SimpleNamespace(select=lambda timeout: True)
                guest.process = SimpleNamespace(stdout=SimpleNamespace(fileno=lambda: 0))
                chunks = [b'Guest output\r\n' + message[:-5], message[-5:] + b'\r\n']
                with patch.object(qual, 'available_mib', return_value=qual.RESERVE_MIB), \
                        patch.object(qual.os, 'read', side_effect=chunks), \
                        self.assertRaisesRegex(RuntimeError, 'Guest reported a failure'):
                    guest.expect(rb'Installation complete\.')
                self.assertEqual(guest.log.getvalue(), b''.join(chunks))

    def test_unlock_prompt_survives_a_kernel_message_inside_passphrase(self):
        qual = runpy.run_path(str(self.directory / 'qualify-iso.py'))
        for kernel_message in (b'bochs-drm 0000:00:01.0: [drm] Registered 1 planes with drm panic',
                               b'Kernel panic - not syncing: fatal exception'):
            with self.subTest(kernel_message=kernel_message):
                guest = qual['Guest'].__new__(qual['Guest'])
                guest.deadline = time.monotonic() + 10
                guest.output = b''
                guest.log = BytesIO()
                guest.selector = SimpleNamespace(select=lambda timeout: True)
                guest.process = SimpleNamespace(stdout=SimpleNamespace(fileno=lambda: 0))
                device = b'luks-813bb974-c701-42f4-8b96-2464bdcc120f'
                chunks = [b'\x1b[0;1;39mPlease enter pas[    4.038',
                          b'408] ' + kernel_message + b'\r\nsphrase for disk ' + device + b': (press TAB for no echo)']
                with patch.dict(qual['Guest'].read_console.__globals__, available_mib=lambda: qual['RESERVE_MIB']), \
                        patch.object(qual['os'], 'read', side_effect=chunks):
                    if kernel_message.startswith(b'Kernel panic'):
                        with self.assertRaisesRegex(RuntimeError, 'Guest reported a failure'):
                            guest.expect_unlock()
                    else:
                        self.assertEqual(guest.expect_unlock().group(),
                                         b'Please enter passphrase for disk ' + device + b':')
                self.assertEqual(guest.log.getvalue(), b''.join(chunks))

    def test_hybrid_iso_uses_a_distinct_read_only_boot_device(self):
        spec = importlib.util.spec_from_file_location('qualify_iso', self.directory / 'qualify-iso.py')
        qual = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(qual)
        iso = Path('/tmp/finite-native-dev.iso')
        args = qual.install_media(iso)
        self.assertEqual(args, [
            '-drive', 'if=none,id=media,format=raw,readonly=on,file=/tmp/finite-native-dev.iso',
            '-device', 'virtio-blk-pci,drive=media,serial=FINITEINSTALLMEDIA,bootindex=1',
        ])
        self.assertEqual(qual.install_media(iso, prioritize=False),
                         [*args[:-1], args[-1].removesuffix(',bootindex=1')])
        self.assertNotEqual('FINITEINSTALLMEDIA', qual.DISK_SERIAL)

    def test_evidence_is_independent_of_interleaved_console_and_partial_file_reads(self):
        qual = runpy.run_path(str(self.directory / 'qualify-iso.py'))
        guest = qual['Guest'].__new__(qual['Guest'])
        guest.deadline = time.monotonic() + 10
        guest.output = b''
        guest.log = BytesIO()
        guest.selector = SimpleNamespace(select=lambda timeout: True)
        guest.process = SimpleNamespace(stdout=SimpleNamespace(fileno=lambda: 0))
        payload = {'phase': 'stage', 'status': {'deployed': 'a' * 1024, 'staged': 'µ' * 1024}}
        with tempfile.TemporaryDirectory() as temporary:
            port = Path(temporary) / 'port'
            port.touch()
            with patch.object(serial_records, 'EVIDENCE_PORT', port):
                serial_records.emit_record('TRANSITION', payload)
            wire = port.read_bytes()
        console = b'FINITE_NATIVE_FRESH_BOOT 3/5 ZWxSZWxlYXNl[27.930631] EXT4-fs: mounted filesystem\r\n'
        guest.records = SimpleNamespace(readline=Mock(side_effect=[wire[:23], b'', wire[23:]]))
        with patch.dict(qual['Guest'].read_console.__globals__, available_mib=lambda: qual['RESERVE_MIB']), \
                patch.object(qual['os'], 'read', side_effect=[console, b'WQ2Y2YzYm|END|\r\n']):
            self.assertEqual(guest.record('TRANSITION'), payload)
        self.assertEqual(guest.log.getvalue(), console + b'WQ2Y2YzYm|END|\r\n')

    def test_evidence_requires_the_expected_marker_and_a_bounded_complete_line(self):
        qual = runpy.run_path(str(self.directory / 'qualify-iso.py'))
        guest = qual['Guest'].__new__(qual['Guest'])
        guest.deadline = time.monotonic() + 10
        guest.output = b''
        guest.read_console = lambda timeout: False
        for data, error, message in (
                (b'{"marker":"other","value":{}}\n', ValueError, 'Unexpected VM evidence'),
                (b'a' * (serial_records.MAX_RECORD_BYTES + 1), ValueError, '64 KiB'),
                (b'{"marker":"expected","value":{}}', RuntimeError, 'QEMU exited')):
            with self.subTest(message=message), self.assertRaisesRegex(error, message):
                guest.records = BytesIO(data)
                guest.record('expected')

    def test_boot_receipt_requires_signed_modules_from_the_upstream_image(self):
        qual = runpy.run_path(str(self.directory / 'qualify-iso.py'))
        seal = {'profile': 'finite-native', 'bootableRootDigest': 'a' * 128}
        common = dict(seal, secureBoot=True, selinuxEnforcing=True, encryptedRoot=True,
                      efiUpdaterSucceeded=True, espBytes=600 * 1024**2, xbootldrBytes=4 * GIB)
        for provided, modules in ((True, ['zfs', 'v4l2loopback']), (False, ['v4l2loopback'])):
            with self.subTest(zfs=provided):
                facts = dict(common, zfsProvided=provided, signedModules=modules)
                guest = SimpleNamespace(expect_unlock=lambda: None, send=lambda _: None, record=lambda _: facts)
                self.assertEqual(qual['boot_facts'](guest, 'disposable-password', seal), facts)
                facts['signedModules'] = []
                with self.assertRaisesRegex(ValueError, 'required boot facts'):
                    qual['boot_facts'](guest, 'disposable-password', seal)

    def test_dx_smoke_boot_requires_exact_kiri_receipt(self):
        boot = runpy.run_path(str(self.directory / 'qualify-iso.py'))['boot_facts']
        seal = {'profile': 'finite-native-dev', 'bootableRootDigest': 'a' * 128}
        facts = dict(seal, secureBoot=True, selinuxEnforcing=True, encryptedRoot=True,
                     efiUpdaterSucceeded=True, zfsProvided=False, signedModules=['v4l2loopback'],
                     espBytes=600 * 1024**2, xbootldrBytes=4 * GIB)
        guest = SimpleNamespace(expect_unlock=Mock(), send=Mock(), record=lambda _: facts)
        receipt = {'package': 'kiri-lite-0.3.0-1.x86_64', 'podman': 'podman version 5.7.0',
                   'socket': '/run/kiri/docker.sock', 'offlineImage': 'sha256:' + 'b' * 64,
                   'smokeBinarySha256': 'c' * 64, 'disabledByDefault': True, 'unauthorizedDenied': True,
                   'globalSocketUnclaimed': True, 'serviceStopped': True}
        with self.assertRaisesRegex(ValueError, 'required Kiri smoke evidence'):
            boot(guest, 'disposable-password', seal, kiri=True)
        self.assertEqual(boot(guest, 'disposable-password', seal), facts)
        facts['kiriSmoke'] = receipt
        self.assertEqual(boot(guest, 'disposable-password', seal, kiri=True), facts)
        for changes in ({'disabledByDefault': False}, {'unauthorizedDenied': False}, {'serviceStopped': 1},
                        {'socket': '/run/docker.sock'}, {'offlineImage': 'latest'}, {'podman': []}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'required Kiri smoke evidence'):
                facts['kiriSmoke'] = {**receipt, **changes}
                boot(guest, 'disposable-password', seal, kiri=True)

    def test_kiri_probe_cannot_start_a_host_service(self):
        with patch.object(kiri_smoke, 'capture', return_value='none') as capture, \
                self.assertRaisesRegex(ValueError, 'disposable native DX guest'):
            kiri_smoke.probe()
        capture.assert_called_once_with('systemd-detect-virt', '--vm')

    def test_kiri_container_loads_only_the_local_payload_and_runs_its_image_id(self):
        image = 'sha256:' + 'd' * 64
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = root / 'kiri-cli'
            engine.write_bytes(b'signed build fixture')
            commands = []

            def capture(*args, stdin=None):
                commands.append(args)
                if 'import' in args:
                    with tarfile.open(mode='r', fileobj=stdin) as layer:
                        self.assertEqual(layer.getnames(), ['kiri'])
                        self.assertEqual(layer.extractfile('kiri').read(), engine.read_bytes())
                    self.assertEqual(args[-2:], ('-', 'localhost/finite-kiri-smoke:fixture'))
                    return image
                return 'kiri 0.3.0'

            with patch.multiple(kiri_smoke, ENGINE=engine, capture=capture,
                                tempfile=SimpleNamespace(TemporaryDirectory=lambda **_: nullcontext(directory))):
                self.assertEqual(kiri_smoke.offline_container(), (image, hashlib.sha256(engine.read_bytes()).hexdigest()))
            self.assertEqual(commands[0][:5], ('/usr/bin/docker', '--config', root / 'docker',
                                               '--host', 'unix:///run/kiri/docker.sock'))
            self.assertEqual(commands[1][5:], ('run', '--rm', '--pull=never', '--network=none', '--read-only',
                                             '--user=65534:65534', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                                             image, '/kiri', '--version'))

    def test_production_console_validates_recovery_key_and_ignores_monitor_events(self):
        production = runpy.run_path(str(self.directory / 'qualify-production.py'))
        from re import fullmatch

        key = b'cbdefghi-jklnrtuv-cbdefghi-jklnrtuv-cbdefghi-jklnrtuv-cbdefghi-jklnrtuv'
        self.assertIsNotNone(fullmatch(production['RECOVERY_KEY'], key))
        self.assertIsNone(fullmatch(production['RECOVERY_KEY'], key.replace(b'c', b'x')))
        self.assertTrue(production['UNLOCK_SCREEN'].search('Please enter pass phrase for disk'))
        for status in ('Login:', 'Started Forward Password Requests to Plymouth Directory Watch',
                       'Started systemd-ask-password-console.service', 'Listening on encrypted volumes.'):
            self.assertFalse(production['UNLOCK_SCREEN'].search(status))
        channel = Mock()
        channel.__iter__ = Mock(return_value=iter((b'{"event":"RESUME"}\r\n', b'{"return": {}}\r\n')))
        self.assertEqual(production['qmp_command'](channel, 'send-key', **{'hold-time': 30}), {})
        self.assertEqual(json.loads(channel.write.call_args.args[0]),
                         {'execute': 'send-key', 'arguments': {'hold-time': 30}})

    def test_production_installer_diagnostics_retain_only_validated_checkpoint_fields(self):
        diagnostics = runpy.run_path(str(self.directory / 'qualify-production.py'))['installer_diagnostics']
        steps = installer.plan(disk(), PINS)
        description = 'Install shim, MokManager and the signed systemd-boot'
        index = next(number for number, step in enumerate(steps, 1) if step.description == description)
        progress = f'[{index}/{len(steps)}] {description}\r\n'.encode()
        failure = f'Installation stopped: Step failed ({description}) with exit status 1. '.encode()
        secret = b'cbdefghi-jklnrtuv-cbdefghi-jklnrtuv-cbdefghi-jklnrtuv-cbdefghi-jklnrtuv'
        raw = BytesIO(secret + b'\r\n' + progress + b'[1/99] ' + secret + b'\r\n' + failure + secret + b'\r\n')
        checkpoint = {'phase': 'install', 'step': index, 'totalSteps': len(steps), 'description': description}
        self.assertEqual(diagnostics(raw), {**checkpoint, 'exitStatus': 1})
        self.assertEqual(diagnostics(BytesIO(progress + secret + b'\r\n')), checkpoint)
        self.assertEqual(diagnostics(BytesIO(secret + b'\r\n')), {'phase': 'start installer'})
        self.assertEqual(diagnostics(BytesIO(progress + b'Installation complete.\r\n')),
                         {'phase': 'setup installed observer'})

    def test_production_update_removes_only_the_exact_inactive_test_candidate(self):
        guest = runpy.run_path(str(self.directory / 'validation-guest.py'))
        production = runpy.run_path(str(self.directory / 'qualify-production.py'))
        identity = production['deployment_identity']
        predecessor = identity({'image': 'example@sha256:' + 'a' * 64, 'bootableRootDigest': 'a' * 128})
        candidate = identity({'image': 'example@sha256:' + 'b' * 64, 'bootableRootDigest': 'b' * 128})
        receipt = {'booted': predecessor, 'target': candidate}

        def deployment(value):
            return {'image': {'imageDigest': value['imageDigest']}, 'composefs': {'verity': value['verity']},
                    'pinned': False}

        before = {'booted': deployment(predecessor), 'rollback': deployment(candidate),
                  'staged': None, 'rollbackQueued': False}
        after = {**before, 'rollback': None}
        remove = guest['remove_test_candidate']
        with patch.dict(remove.__globals__, bootc_status=Mock(side_effect=[before, after])), \
                patch('subprocess.run') as run:
            remove(receipt)
            run.assert_called_once_with(['bootc', 'delete-deployment', candidate['verity']], check=True, timeout=300)

        for changes in ({'rollbackQueued': True}, {'staged': deployment(candidate)},
                        {'booted': deployment(candidate)}, {'rollback': deployment(predecessor)},
                        {'rollback': {**deployment(candidate), 'pinned': True}}):
            with self.subTest(changes=changes), patch.dict(remove.__globals__, bootc_status=Mock(
                    return_value={**before, **changes})), patch('subprocess.run') as run:
                with self.assertRaisesRegex(ValueError, 'inactive, unpinned copy of the candidate'):
                    remove(receipt)
                run.assert_not_called()

    def test_production_update_registers_distinct_archive_sources_with_bootc(self):
        lifecycle = runpy.run_path(str(self.directory / 'validation-guest.py'))['lifecycle']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mounts = root / 'mounts'
            phases = ('stage-predecessor', 'stage-candidate')
            archives = [mounts / phase / 'update.oci.tar' for phase in phases]
            for archive in archives:
                archive.parent.mkdir(parents=True)
                archive.write_bytes(archive.parent.name.encode())
                (archive.parent / 'update.json').write_text(json.dumps({
                    'archiveSha256': lifecycle.__globals__['sha256'](archive),
                }))
            capture = Mock(return_value='1')
            with patch.dict(lifecycle.__globals__, {
                'Path': lambda path: mounts if path == '/var/mnt/finite-validation' else Path(path),
                'SENTINELS': (root / 'persistence',),
                'capture': capture,
                'bootc_status': Mock(),
                'emit_record': Mock(),
                'remove_test_candidate': Mock(),
            }), patch('subprocess.run') as run:
                for phase in phases:
                    lifecycle(phase)
                self.assertEqual([call.args[0] for call in run.call_args_list], [
                    ['bootc', 'switch', '--transport', 'oci-archive', archive] for archive in archives
                ])

    def test_production_unlock_waits_and_rejects_a_prompt_after_emergency(self):
        production = runpy.run_path(str(self.directory / 'qualify-production.py'))
        wait = production['wait_for_unlock_screen']
        prompt = 'Please enter passphrase for disk'
        guest = Mock(output=b'')
        guest.read_console.return_value = True
        with patch.dict(wait.__globals__, {'qmp_command': Mock()}), \
                patch('time.monotonic', side_effect=(0, 0, 30, 30, 56, 57, 57)), \
                patch('subprocess.check_output', side_effect=(prompt, prompt, 'boot log', prompt)):
            wait(guest, None, Path('screen.ppm'), 80, 55)
        self.assertEqual(guest.read_console.call_count, 3)

        guest.output = b'Entering emergency mode. Exit the shell to continue.'
        with patch('time.monotonic', return_value=60), patch('subprocess.check_output') as read_screen:
            with self.assertRaisesRegex(ValueError, 'before unlocking root'):
                wait(guest, None, Path('screen.ppm'), 80, 55)
        read_screen.assert_not_called()

    def test_graphical_unlock_checks_running_cmdline_and_password_agent(self):
        check = runpy.run_path(str(self.directory / 'validation-guest.py'))['graphical_unlock_agent']
        started = '39f53479d3a045ac8e11786248231fbf'
        with patch.dict(check.__globals__, capture=Mock(return_value=started)) as scope:
            self.assertEqual(check(['rw', 'plymouth.use-simpledrm=0']), 'systemd-ask-password-plymouth.service')
            self.assertIn('UNIT=systemd-ask-password-plymouth.service', scope['capture'].call_args.args)
            for event_field in ('--boot', '_PID=1', '_RUNTIME_SCOPE=initrd'):
                self.assertIn(event_field, scope['capture'].call_args.args)
        for args in ([], ['plymouth.use-simpledrm=1'], ['plymouth.use-simpledrm=0', 'plymouth.use-simpledrm']):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, 'renderer preference'):
                check(args)
        with patch.dict(check.__globals__, capture=Mock(return_value='')), self.assertRaisesRegex(ValueError, 'agent'):
            check(['plymouth.use-simpledrm=0'])

    def test_graphical_unlock_rejects_details_prompt_before_escape(self):
        wait = runpy.run_path(str(self.directory / 'qualify-production.py'))['wait_for_unlock_screen']
        guest = Mock(output=b'')
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'frame.ppm'
            image.write_bytes(b'P6\n1024 768\n255\n')
            ocr = ('level\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\ttext\n'
                   '5\t1\t1\t1\t4\t702\t220\tEnter passphrase for disk\n')
            with patch.dict(wait.__globals__, qmp_command=Mock()), patch('time.monotonic', return_value=1), \
                    patch('subprocess.check_output', return_value=ocr), self.assertRaisesRegex(ValueError, 'before Escape'):
                wait(guest, None, image, 5, 0, layout='graphical')
            guest.read_console.assert_not_called()

    def test_graphical_unlock_requires_the_requested_screen_layout(self):
        production = runpy.run_path(str(self.directory / 'qualify-production.py'))
        classify = production['prompt_in_layout']
        columns = 'level\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\ttext\n'
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'frame.ppm'
            image.write_bytes(b'P6\n1024 768\n255\n')
            for left, top, mode in ((365, 290, 'graphical'), (4, 702, 'details')):
                row = f'5\t1\t1\t1\t{left}\t{top}\t220\tEnter passphrase for disk\n'
                self.assertTrue(classify(image, columns + row, mode))
                other = 'details' if mode == 'graphical' else 'graphical'
                self.assertFalse(classify(image, columns + row, other))
            self.assertFalse(classify(image, columns + '5\t1\t1\t1\t400\t280\t200\tLogin\n', 'graphical'))
            for status in ('Started Forward Password Requests to Plymouth Directory Watch',
                           'systemd-ask-password-plymouth.path'):
                log_line = f'5\t1\t1\t1\t4\t702\t480\t{status}\n'
                self.assertFalse(classify(image, columns + log_line, 'details'))

    def test_production_observer_uses_bounded_private_unlock_checkpoints(self):
        production = runpy.run_path(str(self.directory / 'qualify-production.py'))
        guest = Mock()
        with patch('builtins.print') as progress:
            production['setup_observer'](guest, 'disposable-password')
        actions = guest.method_calls
        self.assertEqual(actions[0].args[0], production['LIVE_SHELL'])
        self.assertEqual(actions[1][0], 'send')
        self.assertIn('observer bootstrap failed', actions[1].args[0])
        self.assertEqual(actions[2].args[0], rb'FINITE_PRODUCTION_OBSERVER_UNLOCK\r*\n')
        self.assertEqual(actions[3].args, ('disposable-password',))
        self.assertEqual([action.args[0] for action in actions[4:]], [
            rb'FINITE_PRODUCTION_OBSERVER_UNLOCKED\r*\n',
            rb'FINITE_PRODUCTION_OBSERVER_MOUNTED\r*\n',
            rb'FINITE_PRODUCTION_OBSERVER_CONFIGURED\r*\n',
            rb'FINITE_PRODUCTION_OBSERVER_READY\r*\n',
        ])
        self.assertTrue(all(action.kwargs.get('timeout') for action in actions if action[0] == 'expect'))
        self.assertNotIn('disposable-password', str(progress.call_args_list))
        setup = (self.directory / 'production-observer-setup.sh').read_text()
        self.assertIn('IFS= read -rs passphrase', setup)
        self.assertIn('cryptsetup open --type luks2 --key-file -', setup)
        self.assertIn('unset passphrase', setup)
        self.assertRegex(b'FINITE_NATIVE_FRESH_BOOT_FAILED observer setup failed at unlock\r\r\n',
                         production['ISO']['GUEST_FAILURE'])

    def test_production_graphics_rejects_different_uki_or_reused_boot(self):
        production = runpy.run_path(str(self.directory / 'qualify-production.py'))
        qualify = production['qualify_graphical_boots']
        baseline = {'bootId': 'baseline', 'installedUkiSha256': 'sealed'}
        graphical = {**baseline, 'bootId': 'graphical'}
        details = {**baseline, 'bootId': 'details'}
        proof = {'profile': 'finite-native'}
        with patch.dict(qualify.__globals__, graphical_guest=Mock(side_effect=(graphical, details))) as scope, \
                patch.dict(production['ISO'], validate_boot_facts=Mock()), patch('builtins.print'):
            self.assertEqual(qualify([], Path('.'), Path('.'), 'recovery', proof, baseline),
                             {'graphical': graphical, 'details': details})
            self.assertEqual([call.args[-2:] for call in scope['graphical_guest'].call_args_list],
                             [('graphical', 'recovery'), ('details', 'recovery')])
        for invalid in ({**details, 'installedUkiSha256': 'other'}, graphical, baseline):
            with self.subTest(invalid=invalid), \
                    patch.dict(qualify.__globals__, graphical_guest=Mock(side_effect=(graphical, invalid))), \
                    patch.dict(production['ISO'], validate_boot_facts=Mock()), patch('builtins.print'):
                with self.assertRaisesRegex(ValueError, 'distinct boot of the same production UKI'):
                    qualify([], Path('.'), Path('.'), 'recovery', proof, baseline)

    def test_production_workflow_keeps_branch_readiness_outside_signing(self):
        import yaml

        readiness = yaml.safe_load((ROOT / '.github/workflows/native-production-validation.yml').read_text())
        self.assertEqual(list(readiness['jobs']), ['importer-readiness'])
        self.assertIn("github.ref == 'refs/heads/qualification/native-production-readiness'",
                      readiness['jobs']['importer-readiness']['if'])
        document = yaml.safe_load((ROOT / '.github/workflows/build.yml').read_text())
        self.assertEqual(document['permissions'], {'contents': 'read'})
        jobs = {name.removeprefix('native-'): job for name, job in document['jobs'].items()
                if name.startswith('native-')}
        for name in ('root', 'seal', 'exact-media', 'security', 'attest', 'registry-sign', 'promote'):
            self.assertIn("github.ref == 'refs/heads/main'", jobs[name]['if'])
        seal = jobs['seal']
        self.assertEqual(seal['environment'], 'boot-signing')
        self.assertIn('native-root', seal['needs'])
        self.assertIn("needs.native-root.result == 'success'", seal['if'])
        self.assertIn("github.event_name == 'workflow_dispatch'", seal['if'])
        self.assertNotIn('uses', seal)
        secret_steps = [(name, step['name'], key) for name, job in jobs.items()
                        for step in job.get('steps', []) for key, value in step.get('env', {}).items()
                        if 'secrets.' in value]
        self.assertEqual(secret_steps, [
            ('seal', 'Seal native archive with scoped production key', 'FINITE_BOOT_SIGNING_KEY'),
            ('registry-sign', 'Sign only the independently accepted immutable digest', 'COSIGN_PRIVATE_KEY'),
            ('registry-sign', 'Sign only the independently accepted immutable digest', 'COSIGN_PASSWORD'),
            ('stable-promote', 'Decrypt and verify the authorized exact ISO locally', 'FINITE_NATIVE_ISO_AGE_IDENTITY'),
        ])
        triggers = document.get('on', document.get(True))
        self.assertNotIn('schedule', triggers)
        self.assertIn('workflow_dispatch', triggers)
        for name, job in jobs.items():
            self.assertIn("github.event_name == 'workflow_dispatch'", job['if'], name)
            self.assertNotIn("github.event_name == 'schedule'", job['if'], name)
            self.assertNotIn("github.event_name == 'push'", job['if'], name)
        self.assertIn('finite-native-candidate-', jobs['root']['concurrency']['group'])
        self.assertNotIn('concurrency', seal)
        self.assertIn('needs.checks.outputs.native_channel', jobs['promote']['concurrency']['group'])
        signer = jobs['registry-sign']
        self.assertEqual(signer['needs'], ['checks', 'native-seal', 'native-exact-media', 'native-security', 'native-attest'])
        self.assertEqual(signer['environment'], 'image-signing')
        self.assertLess(next(i for i, step in enumerate(signer['steps']) if 'native-publication.py' in step.get('run', '')),
                        next(i for i, step in enumerate(signer['steps']) if 'COSIGN_PRIVATE_KEY' in step.get('env', {})))
        self.assertIn('native-registry-sign', jobs['promote']['needs'])
        for job in (signer, jobs['promote']):
            review = next(step for step in job['steps'] if step.get('id') == 'review-token')
            admission = next(step for step in job['steps'] if 'native-publication.py' in step.get('run', ''))
            self.assertLess(job['steps'].index(review), job['steps'].index(admission))
            self.assertIn('steps.review-token.outputs.token', admission['env']['GH_TOKEN'])
        self.assertNotIn('always()', jobs['promote']['if'])
        upload = next(step['run'] for step in seal['steps'] if 'skopeo' in step.get('run', '')
                      and 'copy --preserve-digests' in step['run'])
        self.assertIn('python3 scripts/bluebuild/native_oci.py', upload)
        self.assertIn('candidate-sealed-$PROFILE-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT', upload)
        self.assertIn('--digestfile "$RUNNER_TEMP/native-uploaded-digest" "$layout" "docker://$stage"', upload)
        inspect = next(step['run'] for step in seal['steps'] if 'inspect-built.sh' in step.get('run', ''))
        self.assertIn('true "$(cat "$RUNNER_TEMP/native-uploaded-digest")"', inspect)
        self.assertEqual(jobs['exact-media']['needs'], ['checks', 'native-tools', 'native-root', 'native-seal'])
        consumer = next(step for step in jobs['exact-media']['steps'] if 'hosted-production.sh' in step.get('run', ''))
        self.assertEqual(consumer['env']['DIGEST'], '${{ needs.native-seal.outputs.digest }}')
        self.assertEqual(consumer['env']['SEAL_ARTIFACT'], '${{ needs.native-seal.outputs.evidence }}')
        self.assertEqual(consumer['env']['SOURCE_REVISION'], '${{ needs.native-root.outputs.source_revision }}')
        self.assertEqual(consumer['env']['GRAPHICAL_UNLOCK'], 'true')
        self.assertNotIn('GRAPHICAL_UNLOCK', jobs['seal']['env'])
        self.assertEqual(jobs['exact-media']['permissions']['packages'], 'read')
        self.assertNotIn('secrets', jobs['exact-media'])
        self.assertNotIn('always()', jobs['exact-media']['steps'][-1].get('if', ''))

    def test_native_receipts_follow_successful_producers_across_partial_retries(self):
        attempt = runpy.run_path(str(self.directory / 'artifact-attempt.py'))['producer_attempt']
        for producer in ('1', '3'):
            self.assertEqual(attempt(f'image-finite-native-dev-10-{producer}', 'image-finite-native-dev', '10', '3'),
                             producer)
        for invalid in ('image-finite-native-dev-10-4', 'image-finite-native-dev-10-0',
                        'image-finite-native-dev-11-2', 'image-finite-native-10-1', 'image-finite-native-dev-10-01'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                attempt(invalid, 'image-finite-native-dev', '10', '3')

        import yaml
        build = yaml.safe_load((ROOT / '.github/workflows/build.yml').read_text())['jobs']
        jobs = {name.removeprefix('native-'): job for name, job in build.items() if name.startswith('native-')}
        for name in ('registry-sign', 'promote'):
            self.assertEqual(jobs[name]['env']['SECURITY_ATTEMPT'], '${{ needs.native-security.outputs.attempt }}')
            self.assertEqual(jobs[name]['env']['VM_ATTEMPT'], '${{ needs.native-exact-media.outputs.attempt }}')
        self.assertEqual(jobs['attest']['with']['evidence_attempt'], '${{ needs.native-security.outputs.attempt }}')
        self.assertIs(jobs['tools']['with']['build_payload'], False)
        self.assertEqual(jobs['root']['with']['runtime_artifact_id'], '${{ needs.native-tools.outputs.runtime_id }}')

    def test_workflow_is_manual_main_only_and_uploads_unqualified_media(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/native-iso.yml').read_text())
        triggers = workflow.get('on', workflow.get(True))
        self.assertEqual(set(triggers), {'workflow_dispatch'})
        self.assertEqual(triggers['workflow_dispatch']['inputs']['channel']['options'],
                         ['finite-native-dev'])
        job = workflow['jobs']['iso']
        self.assertIn("github.ref == 'refs/heads/main'", job['if'])
        self.assertEqual(job['permissions'], {'contents': 'read', 'packages': 'read'})
        self.assertNotIn('environment', job)
        text = (ROOT / '.github/workflows/native-iso.yml').read_text()
        self.assertNotIn('secrets.', text)
        self.assertIn('bash scripts/native-installer/build-iso.sh', text)


class ProductionQualificationContext(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.evidence = Path(temporary.name)
        self.context = runpy.run_path(str(ROOT / 'scripts/native-installer/production-context.py'))
        self.repository = 'ghcr.io/closure-labs/finite'
        self.profile = 'finite-native-dev'
        self.previous = 'sha256:' + 'a' * 64
        self.image = self.repository + '@sha256:' + 'b' * 64
        self.source = 'c' * 40
        self.iso = 'd' * 64
        self.write_fixture()

    def write(self, name, content):
        path = self.evidence / name
        path.write_text(json.dumps(content))
        return path

    def write_fixture(self):
        self.publication = self.write('publication.json', {'profile': self.profile, 'publishedDigest': self.previous,
                                                           'sourceRevision': self.source})
        self.write('production-input.json', {'schema': 1, 'profile': self.profile, 'image': self.image,
                                            'sourceRevision': self.source, 'bootCertificateDerSha256': 'e' * 64,
                                            'producerRun': '42', 'producerAttempt': '1', 'artifact': 'image-42-1'})
        self.write('production-acceptance.json', {'schema': 1, 'profile': self.profile, 'image': self.image,
                    'sourceRevision': self.source, 'validationOnly': False, 'freshAccepted': True,
                    'recoveryKeyUnlock': True, 'graphicalUnlockBoots': {'graphical': {}, 'details': {}},
                    'isoSha256': self.iso})
        installation = self.write('installation.json', {'schema': 1, 'payload': self.image,
            'payloadTag': self.repository + ':' + self.profile, 'finiteRevision': self.source,
            'validationOnly': False, 'installerImageId': 'f' * 64,
            'imageBuilder': 'ghcr.io/osbuild/image-builder-cli@sha256:' + '0' * 64})
        self.manifest = hashlib.sha256(installation.read_bytes()).hexdigest()
        (self.evidence / 'SHA256SUMS').write_text(f'{self.iso}  finite-native-installer-{self.profile}.iso\n'
                                                f'{self.manifest}  installation.json\n')
        self.write('production-lifecycle.json', {'image': self.image, 'switchAccepted': True,
            'rollbackAccepted': True, 'predecessor': {'image': self.repository + '@' + self.previous}})

    def capture(self, predecessor=None):
        capture = self.context['capture']
        with patch.dict(capture.__globals__, {'source_inputs': lambda _: {'installer': 'reviewed'},
                                              'runtime_inputs': lambda: {'firmware': 'verified'}}):
            return capture(self.evidence, self.publication, self.previous if predecessor is None else predecessor)

    def test_receipt_commits_to_installer_bytes_predecessor_and_runtime(self):
        receipt = self.capture()
        self.assertEqual(receipt['schema'], 2)
        self.assertFalse(receipt['authorizesReuse'])
        self.assertEqual(receipt['image'], self.image)
        self.assertEqual(receipt['publishedPredecessor'], self.previous)
        self.assertEqual(receipt['qualifiedPredecessor'], self.previous)
        self.assertEqual(receipt['installer']['isoSha256'], self.iso)
        self.assertEqual(receipt['producer'], {'run': '42', 'attempt': '1', 'artifact': 'image-42-1'})
        self.assertEqual(receipt['installer']['installationSha256'], self.manifest)
        self.assertEqual(receipt['receipts']['installation.json'], self.manifest)
        self.assertEqual(receipt['runtimeInputs'], {'firmware': 'verified'})
        self.assertEqual(receipt['sourceInputs'], {'installer': 'reviewed'})
        with self.assertRaisesRegex(ValueError, 'exact qualified predecessor'):
            self.capture('sha256:' + '8' * 64)
        (self.evidence / 'installation.json').write_text((self.evidence / 'installation.json').read_text() + '\n')
        with self.assertRaisesRegex(ValueError, 'differ from qualified checksums'):
            self.capture()

    def test_runtime_uses_sudo_paths_for_privileged_tools_and_records_the_media_formatter(self):
        root = self.evidence
        globals_ = self.context['runtime_inputs'].__globals__
        executable = root / 'tool'
        executable.write_bytes(b'runner tool')
        executable.chmod(0o755)
        podman = root / 'root-podman'
        podman.write_bytes(b'privileged podman')
        podman.chmod(0o755)
        for name in globals_['FIRMWARE']:
            (root / name).write_bytes(b'firmware')
        with (patch.dict(os.environ, {'FINITE_VM_FIRMWARE_DIR': str(root)}),
              patch.object(globals_['vm_tools'], 'identity', return_value={'provider': 'nix'}),
              patch.object(globals_['shutil'], 'which', return_value=str(executable)) as unprivileged,
              patch.dict(globals_, {'host_context': lambda: {'kvm': {'usable': True}}}),
              patch.object(subprocess, 'check_output', return_value=str(podman) + '\n') as sudo):
            receipt = self.context['runtime_inputs']()
        self.assertIn('mkfs.ext4', receipt['hostExecutables'])
        self.assertTrue(receipt['host']['kvm']['usable'])
        self.assertNotIn('podman', [call.args[0] for call in unprivileged.call_args_list])
        self.assertEqual([call.args[0][-1] for call in sudo.call_args_list], ['podman', 'skopeo'])
        self.assertEqual(receipt['privilegedExecutables']['podman'],
                         {'path': str(podman), 'sha256': hashlib.sha256(podman.read_bytes()).hexdigest()})

    def test_executable_identity_rejects_paths_that_cannot_identify_a_single_executable(self):
        for path in (None, 'relative', '/usr/bin/skopeo\n/usr/bin/other'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'ambiguous'):
                self.context['executable_identity']('skopeo', path)

    def test_stable_context_binds_migration_to_the_same_installation(self):
        self.profile = 'finite-native'
        self.write_fixture()
        migration = {'image': self.image, 'rescueIsoSha256': self.iso,
                     'installationManifestSha256': self.manifest}
        self.write('migration-acceptance.json', migration)
        self.assertIn('migration-acceptance.json', self.capture()['receipts'])
        self.write('migration-acceptance.json', {**migration, 'rescueIsoSha256': '9' * 64})
        with self.assertRaisesRegex(ValueError, 'migration with the same qualified ISO'):
            self.capture()


if __name__ == '__main__':
    unittest.main()
