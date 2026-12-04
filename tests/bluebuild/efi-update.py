#!/usr/bin/env python3
"""Inject interruption at every EFI write and restore the previous boot files."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import runpy
import stat
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SYSTEM = ROOT / 'files/system/usr'
loader = importlib.machinery.SourceFileLoader('efi', str(SYSTEM / 'libexec/finite/update-efi'))
spec = importlib.util.spec_from_loader(loader.name, loader)
efi = importlib.util.module_from_spec(spec)
loader.exec_module(efi)
aspect = runpy.run_path(str(SYSTEM / 'libexec/finite/bootloader-aspect'))


def setup(root):
    esp, state = root / 'esp', root / 'state'
    esp.mkdir()
    state.mkdir(mode=0o700)
    for name, value in {'EFI/finite/grubx64.efi': b'old loader', 'EFI/BOOT/BOOTX64.EFI': b'old fallback',
                        'EFI/fedora/grubx64.efi': b'GRUB recovery', 'EFI/refind/refind_x64.efi': b'old refind'}.items():
        path = esp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
    payload = {name: ('new ' + name).encode() for name in efi.PAYLOAD_NAMES}
    return esp, state, payload


def snapshot(directory):
    return {str(path.relative_to(directory)): path.read_bytes() for path in directory.rglob('*') if path.is_file()}


class EFIUpdate(unittest.TestCase):
    def test_bootloader_aspects_use_the_active_boot_instead_of_installed_files(self):
        digest = 'composefs.digest=v1-sha512-12:' + 'a' * 128
        systemd = 'systemd-boot 262'
        uki = 'systemd-stub 262'
        cases = (
            (digest, False, systemd, uki, 'systemd-boot-uki'),
            ('rw', True, None, None, 'grub'),
            ('rw', True, 'GRUB 2.12', None, 'grub'),
            ('rw', True, systemd, None, 'unknown'),
            ('rw', True, None, uki, 'unknown'),
            ('rw', False, None, None, 'unknown'),
            (digest, False, 'GRUB 2.12', uki, 'unknown'),
            (digest, False, systemd, None, 'unknown'),
            (digest, True, systemd, uki, 'unknown'),
            (f'{digest} composefs.digest=?optional', False, systemd, uki, 'unknown'),
            ('composefs.digest=?optional', True, None, None, 'unknown'),
        )
        for cmdline, ostree, loader_name, stub, expected in cases:
            with self.subTest(cmdline=cmdline, ostree=ostree, loader=loader_name, stub=stub), \
                    tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / 'proc').mkdir()
                (root / 'proc/cmdline').write_text(cmdline)
                if ostree:
                    (root / 'run').mkdir()
                    (root / 'run/ostree-booted').touch()
                variables = root / aspect['EFI_VARIABLES']
                variables.mkdir(parents=True)
                for name, value in (('LoaderInfo', loader_name), ('StubInfo', stub)):
                    if value is not None:
                        variable = variables / f"{name}-{aspect['BOOT_LOADER_GUID']}"
                        variable.write_bytes(b'\x07\0\0\0' + (value + '\0').encode('utf-16-le'))
                self.assertEqual(aspect['bootloader_aspect'](root), expected)

    def test_systemd_units_use_the_matching_aspect(self):
        units = SYSTEM / 'lib/systemd'
        self.assertIn('ExecCondition=/usr/libexec/finite/bootloader-aspect systemd-boot-uki',
                      (units / 'system/finite-efi-update.service').read_text())
        for unit in ('system/bootloader-update', 'system/grub-boot-indeterminate',
                     'system/grub2-systemd-integration', 'user/grub-boot-success'):
            config = units / (unit + '.service.d') / 'finite-grub-only.conf'
            self.assertIn('ExecCondition=/usr/libexec/finite/bootloader-aspect grub', config.read_text())

    def test_shared_state_is_traversable_with_private_efi_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            shared = Path(directory) / 'finite'
            mask = os.umask(0o077)
            try:
                efi.prepare_shared_state(shared)
                journal = shared / 'efi-updates'
                journal.mkdir(mode=0o700)
                self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o711)
                shared.chmod(0o700)
                efi.prepare_shared_state(shared)
                self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o711)
                self.assertEqual(stat.S_IMODE(journal.stat().st_mode), 0o700)
                shared.chmod(0o777)
                with self.assertRaisesRegex(ValueError, 'protected from writes'):
                    efi.prepare_shared_state(shared)
                alias = Path(directory) / 'alias'
                alias.symlink_to(shared, target_is_directory=True)
                with self.assertRaises(OSError):
                    efi.prepare_shared_state(alias)
            finally:
                os.umask(mask)

    def test_shared_state_can_be_created_in_a_fresh_deployment(self):
        with tempfile.TemporaryDirectory() as directory:
            var = Path(directory) / 'var'
            var.mkdir(mode=0o750)
            shared = var / 'lib/finite'
            mask = os.umask(0o077)
            try:
                efi.prepare_shared_state(shared)
                journal = shared / 'efi-updates'
                journal.mkdir(mode=0o700)
            finally:
                os.umask(mask)
            self.assertEqual(stat.S_IMODE(var.stat().st_mode), 0o750)
            self.assertEqual(stat.S_IMODE(shared.parent.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o711)
            self.assertEqual(stat.S_IMODE(journal.stat().st_mode), 0o700)

    def test_runtime_refresh_still_requires_a_strict_native_boot(self):
        good = ['rw', 'composefs.digest=v1-sha512-12:' + 'a' * 128]
        self.assertEqual(efi.refresh_root(None, None, None, good, False), Path('/'))
        for arguments, ostree in ((['rw'], False), (good, True),
                                  (['composefs.digest=?optional'], False)):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                efi.refresh_root(None, None, None, arguments, ostree)

    def test_offline_refresh_requires_installer_mount_and_persistent_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / 'usr/lib/composefs/setup-root-conf.toml'
            marker.parent.mkdir(parents=True)
            marker.touch()
            state = root / 'var/lib/finite/efi-updates'
            esp = root / 'esp'
            args = (root, esp, state, ['finite.native-installer=1'], False)
            # No actual mounts or firmware changes: emulate only the deployment
            # mountpoint observation while exercising the production guard.
            with patch.object(Path, 'is_mount', return_value=True):
                self.assertEqual(efi.refresh_root(*args), root)
                for changed in ((root, esp, state, [], False),
                                (root, esp, state, args[3], True),
                                (root, None, state, args[3], False),
                                (root, esp, None, args[3], False),
                                (root, esp, Path('/tmp/live-state'), args[3], False)):
                    with self.subTest(changed=changed), self.assertRaises(ValueError):
                        efi.refresh_root(*changed)
            with self.assertRaisesRegex(ValueError, 'mounted native deployment'):
                efi.refresh_root(*args)

    def test_rescue_mount_path_can_change_but_filesystem_identity_cannot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            esp, state, payload = setup(root)
            before = snapshot(esp)
            generation = efi.apply(esp, state, efi.mapping(payload, False), esp_uuid='1234-ABCD')
            rescue = root / 'rescue-esp'
            esp.rename(rescue)
            current = snapshot(rescue)
            for identity in [None, '5678-ABCD']:
                with self.subTest(identity=identity), self.assertRaisesRegex(ValueError, 'this ESP'):
                    efi.recover(rescue, state, generation.name, esp_uuid=identity)
                self.assertEqual(snapshot(rescue), current)
            efi.recover(rescue, state, generation.name, esp_uuid='1234-ABCD')
            self.assertEqual(snapshot(rescue), before)

    def test_each_interrupted_write_can_restore_the_complete_previous_generation(self):
        for interrupted_write in range(1, 8):
            with self.subTest(write=interrupted_write), tempfile.TemporaryDirectory() as directory:
                esp, state, payload = setup(Path(directory))
                before = snapshot(esp)
                atomic = efi.atomic_bytes
                writes = 0

                def interrupt(path, data):
                    nonlocal writes
                    if path.is_relative_to(esp):
                        writes += 1
                        if writes == interrupted_write:
                            raise InterruptedError('injected power-loss boundary')
                    atomic(path, data)

                with patch.object(efi, 'atomic_bytes', side_effect=interrupt):
                    with self.assertRaises(InterruptedError):
                        efi.apply(esp, state, efi.mapping(payload, True))
                generation = next(state.glob('*/journal.json')).parent
                with self.assertRaisesRegex(ValueError, 'Interrupted EFI update'):
                    efi.apply(esp, state, efi.mapping(payload, True))
                efi.recover(esp, state, generation.name)
                self.assertEqual(snapshot(esp), before)
                self.assertEqual(json.loads((generation / 'journal.json').read_text())['phase'], 'recovered')

    def test_coexistence_preserves_grub_refind_and_fallback_and_updates_all_managed_loaders(self):
        with tempfile.TemporaryDirectory() as directory:
            esp, state, payload = setup(Path(directory))
            before = snapshot(esp)
            generation = efi.apply(esp, state, efi.mapping(payload, False))
            self.assertIsNotNone(generation)
            for name in ['EFI/fedora/grubx64.efi', 'EFI/refind/refind_x64.efi', 'EFI/BOOT/BOOTX64.EFI']:
                self.assertEqual((esp / name).read_bytes(), before[name])
            for name in ['EFI/finite/grubx64.efi', 'EFI/systemd/systemd-bootx64.efi']:
                self.assertEqual((esp / name).read_bytes(), payload['grubx64.efi'])
            self.assertIsNone(efi.apply(esp, state, efi.mapping(payload, False)))
            efi.recover(esp, state, generation.name)
            self.assertEqual(snapshot(esp), before)

    def test_unknown_external_change_is_not_overwritten_by_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            esp, state, payload = setup(Path(directory))
            generation = efi.apply(esp, state, efi.mapping(payload, False))
            (esp / 'EFI/finite/grubx64.efi').write_bytes(b'admin intervention')
            before = snapshot(esp)
            with self.assertRaisesRegex(ValueError, 'outside this transaction'):
                efi.recover(esp, state, generation.name)
            self.assertEqual(snapshot(esp), before)

    def test_insufficient_space_and_symlink_targets_do_not_modify_efi_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            esp, state, payload = setup(root)
            before = snapshot(esp)
            from collections import namedtuple
            usage = namedtuple('usage', 'total used free')
            with patch.object(efi.shutil, 'disk_usage', return_value=usage(1, 1, 0)):
                with self.assertRaisesRegex(ValueError, 'Insufficient ESP space'):
                    efi.apply(esp, state, efi.mapping(payload, False))
            self.assertEqual(snapshot(esp), before)
            outside = root / 'outside'
            outside.write_bytes(b'untouched')
            (esp / 'EFI/finite/grubx64.efi').unlink()
            (esp / 'EFI/finite/grubx64.efi').symlink_to(outside)
            with self.assertRaises(ValueError):
                efi.apply(esp, state, efi.mapping(payload, False))
            self.assertEqual(outside.read_bytes(), b'untouched')


if __name__ == '__main__':
    unittest.main()
