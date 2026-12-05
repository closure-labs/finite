#!/usr/bin/env python3
"""Rehearse workstation migration and recovery on capped file-backed guests."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import subprocess
import sys

import migration_layout as layout
from migration_result import verify_production_result, verify_stress

HERE = Path(__file__).resolve().parent
REPOSITORY = 'closure-labs/finite'
PRODUCTION_WORKFLOW = REPOSITORY + '/.github/workflows/build.yml@refs/heads/main'
iso_harness = runpy.run_path(str(HERE / 'qualify-iso.py'))
Guest = iso_harness['Guest']


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_media(args, iso, record, seal, iso_hash, installation_hash):
    checksum = (iso.parent / 'SHA256SUMS').read_text().splitlines()
    require(record['schema'] == seal['schema'] == 1 and seal['profile'] == 'finite-native'
            and record['finiteRevision'] == seal['sourceRevision']
            and checksum == [f'{iso_hash}  {iso.name}', f'{installation_hash}  installation.json'],
            'Rescue ISO identity differs')
    if args.production_input is None:
        require(record['validationOnly'] is True and record['migrationRehearsal'] is True
                and seal['validationOnly'] is True, 'Expected a disposable migration ISO')
        return None

    proof = json.loads(args.production_input.read_bytes())
    certificate = subprocess.check_output(
        ['openssl', 'x509', '-in', args.certificate, '-outform', 'DER'], timeout=30)
    require(record['validationOnly'] is False and not record.get('migrationRehearsal', False)
            and seal['validationOnly'] is False and seal['integrity']['strictVerity'] is True
            and proof['schema'] == 1 and proof['profile'] == seal['profile']
            and proof['image'] == record['payload']
            and re.fullmatch(r'ghcr\.io/closure-labs/finite@sha256:[0-9a-f]{64}', proof['image'])
            and record['payloadTag'] == 'ghcr.io/closure-labs/finite:' + proof['profile']
            and proof['sourceRevision'] == seal['sourceRevision'] == os.environ['GITHUB_SHA']
            and proof['producerRun'] == os.environ['GITHUB_RUN_ID']
            and proof['producerAttempt'] == os.environ['GITHUB_RUN_ATTEMPT']
            and proof['artifact'] == os.environ['SEAL_ARTIFACT']
            and proof['bootableRootDigest'] == seal['bootableRootDigest'] == seal['integrity']['bootableRootDigest']
            and proof['ukis'] and proof['ukis'] == seal['integrity']['ukis']
            and hashlib.sha256(certificate).hexdigest() == proof['bootCertificateDerSha256']
            == seal['certificateDerSha256'] == seal['integrity']['certificateDerSha256'],
            'The ISO does not match the verified same-run production seal')
    version = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)-(\d+)\.fc(\d+)\.x86_64', seal['kernelRelease'])
    # Fedora's first qualified Btrfs fs-verity backport is 7.3.6-300.fc45.
    require(version and tuple(map(int, version.groups()[:4])) >= (7, 3, 6, 300)
            and int(version[5]) >= 45, 'Production kernel predates the qualified Btrfs fs-verity fix')
    fresh = json.loads((args.evidence / 'production-acceptance.json').read_bytes())
    require(fresh['schema'] == 1 and fresh['validationOnly'] is False and fresh['freshAccepted'] is True
            and fresh['image'] == proof['image'] and fresh['sourceRevision'] == proof['sourceRevision']
            and fresh['isoSha256'] == iso_hash and fresh['kernelRelease'] == seal['kernelRelease'],
            'The Btrfs rehearsal requires the exact ISO accepted by the fresh production VM')
    return proof


def qualify(args):
    require(os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('GITHUB_REPOSITORY') == REPOSITORY,
            'Migration rehearsal requires the Finite hosted workflow')
    if args.production_input:
        require(os.environ.get('GITHUB_REF') == 'refs/heads/main'
                and os.environ.get('GITHUB_WORKFLOW_REF') == PRODUCTION_WORKFLOW
                and os.environ.get('GITHUB_JOB') == 'native-exact-media',
                'Production migration rehearsal requires the protected exact-media job')
    else:
        require(os.environ.get('GITHUB_REF') == 'refs/heads/qualification/native-migration',
                'Disposable migration rehearsal requires its dedicated hosted branch')
    require(os.access('/dev/kvm', os.R_OK | os.W_OK), 'KVM is unavailable')
    iso = args.iso.resolve(strict=True)
    installation = iso.parent / 'installation.json'
    record = json.loads(installation.read_text())
    seal = json.loads(args.seal.read_text())
    iso_hash = iso_harness['file_sha256'](iso)
    installation_hash = iso_harness['file_sha256'](installation)
    production = verify_media(args, iso, record, seal, iso_hash, installation_hash)
    _, rescue_partuuid = layout.rescue_esp(json.loads(subprocess.check_output(
        ['sfdisk', '--json', iso], timeout=30)))
    inputs = args.legacy_archive.resolve(strict=True).parent
    require(args.legacy_archive.name == 'legacy.oci.tar'
            and {path.name for path in inputs.iterdir()} == {'legacy.oci.tar', 'legacy.sha256'},
            'Legacy inputs must occupy a dedicated directory')
    legacy_hash = (inputs / 'legacy.sha256').read_text().strip()
    require(legacy_hash == iso_harness['file_sha256'](args.legacy_archive), 'Legacy OCI archive hash differs')
    state = args.state.resolve()
    state.mkdir(mode=0o700)
    args.evidence.mkdir(parents=True, exist_ok=True)
    firmware = Path(os.environ['FINITE_VM_FIRMWARE_DIR'])
    variables = state / 'original-vars.fd'
    original = state / 'original.qcow2'
    media = state / 'legacy-input.raw'
    if production:
        production_harness = runpy.run_path(str(HERE / 'qualify-production.py'))
        helpers = state / 'harness'
        helpers.mkdir()
        for name in ('migration-guest.py', 'migration_layout.py', 'verity_stress.py',
                     'observe-migration.py', 'serial_records.py'):
            shutil.copyfile(HERE / name, helpers / name)
        shutil.copyfile(HERE.parent / 'workstation/systemd-boot-preflight.py',
                        helpers / 'systemd-boot-preflight.py')
        harness_media = state / 'harness.raw'
        iso_harness['prepare_readonly_inputs'](harness_media, helpers, 0)
    guid = iso_harness['MOK_GUID']
    subprocess.run(['virt-fw-vars', '--input', firmware / 'OVMF_VARS_4M.ms.fd',
                    '--output', variables, '--add-mok', guid, args.certificate,
                    '--add-mok', guid, args.module_certificate], check=True, timeout=30)
    subprocess.run(['qemu-img', 'create', '-f', 'qcow2', original, str(layout.DISK_SECTORS * layout.SECTOR_BYTES)],
                   check=True, timeout=30)
    iso_harness['prepare_readonly_inputs'](media, inputs, args.legacy_archive.stat().st_size)
    password = secrets.token_hex(16)
    alternate = secrets.token_hex(16)

    def guest_command(disk, vars_file, phase):
        command = iso_harness['qemu_arguments'](firmware, vars_file, disk, 'FINITEMIGRATION')
        command.extend(['-smbios', f'type=1,serial=finite-migration-{phase}'])
        command.extend(iso_harness['install_media'](iso, prioritize=phase == 'legacy'))
        if production:
            # Keep device topology stable so OVMF retains the legacy boot order.
            command.extend(['-drive', f'if=none,id=harness,format=raw,file={harness_media},readonly=on',
                            '-device', 'virtio-blk-pci,drive=harness,serial=FINITEHARNESS'])
        return command

    def rescue(disk, vars_file, phase, events, *, baseline=None):
        command = guest_command(disk, vars_file, phase)
        if phase == 'legacy':
            command.extend(['-drive', f'if=none,id=inputs,format=raw,file={media},readonly=on',
                            '-device', 'virtio-blk-pci,drive=inputs,serial=FINITEMIGRATIONDATA'])
        observations = {}
        print('Rehearsal rescue phase ' + phase, flush=True)
        with (args.evidence / f'{phase}-serial.log').open('xb') as log:
            with Guest(command, log, 2400) as guest:
                if production:
                    production_harness['grub_rescue'](guest)
                    prepare = ''
                    if phase == 'legacy':
                        # Select OSTree only in the disposable live overlay.
                        prepare = ('udevadm wait --timeout=60 /dev/disk/by-id/virtio-FINITEMIGRATIONDATA && '
                                   'mkdir -p /etc/ostree && '
                                   "printf '[sysroot]\\nreadonly=true\\n' > /etc/ostree/prepare-root.conf && ")
                    guest.send('mkdir -p /run/finite-harness && '
                               'device=/dev/disk/by-id/virtio-FINITEHARNESS && '
                               'udevadm wait --timeout=60 "$device" /dev/disk/by-id/virtio-FINITEMIGRATION && '
                               'test "$(blockdev --getro "$device")" = 1 && '
                               'mount -o ro,noload,nodev,nosuid,noexec "$device" /run/finite-harness && '
                               + prepare + 'python3 /run/finite-harness/migration-guest.py || '
                               'echo FINITE_MIGRATION_FAILED live harness')
                firmware_boot = guest.record('FINITE_MIGRATION', timeout=300)
                require(firmware_boot['phase'] == 'rescue-boot'
                        and firmware_boot['kernelRelease'] == seal['kernelRelease'],
                        'Rescue guest did not boot the sealed kernel')
                observations['rescue-boot'] = firmware_boot
                if baseline is not None:
                    device = firmware_boot['bootDevice'].lower()
                    require(firmware_boot['bootCurrent'] == baseline['nextRescue']
                            and firmware_boot['bootOrder'] == baseline['bootOrder']
                            and f',gpt,{rescue_partuuid},' in device
                            and r'\efi\boot\bootx64.efi' in device,
                            'Unexpected firmware selection of the rescue ISO')
                print(f'{phase}: verified rescue firmware entry {firmware_boot["bootCurrent"]}', flush=True)
                guest.expect(rb'LUKS passphrase:', filter_kernel_messages=True)
                guest.send(password)
                if phase == 'legacy':
                    guest.expect(rb'LUKS alternate passphrase:', filter_kernel_messages=True)
                    guest.send(alternate)
                for event in [*events, 'shutdown']:
                    outcome = guest.record('FINITE_MIGRATION')
                    require(outcome['phase'] == event, 'Out-of-order rescue checkpoint for ' + phase)
                    if event == 'staged-readback':
                        require(type(outcome['objects']) is int and outcome['objects'] > 0,
                                'Missing cold staged-object readback for ' + phase)
                    observations[event] = outcome
                guest.shutdown()
        return observations

    def boot(disk, vars_file, phase, name):
        print('Rehearsal disk boot ' + name, flush=True)
        command = guest_command(disk, vars_file, phase)
        graphical = production and phase == 'new'
        if graphical:
            monitor = state / 'native-unlock.sock'
            command.extend(['-qmp', f'unix:{monitor},server=on,wait=off'])
        with (args.evidence / f'{name}-serial.log').open('xb') as log:
            with Guest(command, log, 900) as guest:
                if graphical:
                    production_harness['unlock'](guest, monitor, state / 'unlock-screen.ppm', alternate)
                else:
                    guest.expect_unlock()
                    guest.send(alternate if phase == 'new' else password)
                result = guest.record('FINITE_MIGRATION_BOOT')
                guest.shutdown()
        result['unlockKeyslot'] = 'alternate' if phase == 'new' else 'primary'
        return result

    def fork(name):
        disk = state / f'{name}.qcow2'
        vars_file = state / f'{name}-vars.fd'
        subprocess.run(['qemu-img', 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', original, disk],
                       check=True, timeout=30)
        shutil.copyfile(variables, vars_file)
        return disk, vars_file

    created = rescue(original, variables, 'legacy', ['legacy-created'])
    media.unlink()
    before = boot(original, variables, 'old-initialize', 'legacy-before')
    require(before['rescueEspPartuuid'] == rescue_partuuid and before['nextRescue'] not in before['bootOrder'].split(','),
            'Legacy boot did not arm the exact rescue ISO ESP outside the default order')
    root_spec = created['legacy-created']['rootMountSpec']
    require(before['rootMountSpec'] == root_spec and before['rootSubvolume'] == '/root',
            'Original firmware path did not boot the exact legacy Btrfs root')
    boots = {'legacyBefore': before}
    recovery = {}
    if production:
        disk, vars_file = fork('verity-stress')
        probe = rescue(disk, vars_file, 'verity-stress', ['verity-stress'], baseline=before)
        stress = probe['verity-stress']
        (args.evidence / 'verity-stress.json').write_text(json.dumps(stress, indent=2) + '\n')
        verify_stress(stress)
        require(probe['shutdown']['kernelCorruptionReports'] == 0, 'Unexpected verity warning during stress')
        disk.unlink()
        vars_file.unlink()
    for phase, events in (
            ('shrink-fault', ['before-gpt-change']),
            ('efi-fault', ['before-gpt-change', 'partitioned', 'staged-readback', 'efi-recovered']),
            ('selector-fault', ['before-gpt-change', 'partitioned', 'staged-readback', 'native-armed'])):
        disk, vars_file = fork(phase)
        recovery[phase] = rescue(disk, vars_file, phase, events, baseline=before)
        require(recovery[phase]['shutdown']['kernelCorruptionReports'] == 0,
                'Unexpected verity warning during ' + phase)
        boots[phase] = boot(disk, vars_file, 'old', phase + '-old-boot')
        if phase == 'selector-fault':
            require(boots[phase]['bootCurrent'] != recovery[phase]['native-armed']['bootNext'],
                    'Failed native selection did not return to the existing boot entry')
        disk.unlink()
        vars_file.unlink()
    disk, vars_file = fork('native')
    staged = rescue(disk, vars_file, 'native', ['before-gpt-change', 'partitioned', 'staged-readback', 'native-armed'],
                    baseline=before)
    require(staged['shutdown']['kernelCorruptionReports'] == 0, 'Unexpected verity warning during staging')
    boots['nativeBootNext'] = boot(disk, vars_file, 'new', 'native-bootnext')
    boots['legacyAfter'] = boot(disk, vars_file, 'old', 'legacy-after')
    for name, phase in boots.items():
        require(phase['bootOrder'] == before['bootOrder']
                and phase['native'] == (name == 'nativeBootNext'), 'Unexpected BootOrder or boot path for ' + name)
        if name != 'nativeBootNext':
            require(phase['bootCurrent'] == before['bootCurrent'], 'Original Fedora entry changed for ' + name)
            require(phase['rootMountSpec'] == root_spec and phase['rootSubvolume'] == '/root',
                    'Original Btrfs root changed for ' + name)
    native = boots['nativeBootNext']
    require(native['bootCurrent'] == staged['native-armed']['bootNext']
            and native['kernelRelease'] == seal['kernelRelease']
            and 'composefs.digest=v1-sha512-12:' + seal['bootableRootDigest'] in native['preflight']['cmdline'].split(),
            'BootNext did not select the exact sealed native root')
    report = {'schema': 1, 'sourceRevision': seal['sourceRevision'], 'rescueIsoSha256': iso_hash,
              'installationManifestSha256': installation_hash, 'nativeKernelRelease': seal['kernelRelease'],
              'legacyArchiveSha256': legacy_hash, 'nativeRootDigest': seal['bootableRootDigest'],
              'guestMemoryMiB': iso_harness['MEMORY_MIB'], 'hostReserveMiB': iso_harness['RESERVE_MIB'], 'vcpu': 2,
              'legacyFixture': created, 'recovery': recovery, 'staged': staged, 'boots': boots}
    if production:
        report.update({key: production[key] for key in (
            'image', 'profile', 'producerRun', 'producerAttempt', 'artifact', 'bootCertificateDerSha256')})
        report.update(validationOnly=False, verityStress=stress)
        verify_production_result(report, production)
    output = json.dumps(report, indent=2) + '\n'
    (args.evidence / 'migration-acceptance.json').write_text(output)
    print(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('iso', 'seal', 'legacy-archive', 'certificate', 'module-certificate', 'state', 'evidence'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--production-input', type=Path)
    try:
        qualify(parser.parse_args())
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'Stopped workstation-layout rehearsal: {error}')
