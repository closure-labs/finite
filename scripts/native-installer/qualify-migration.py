#!/usr/bin/env python3
"""Rehearse workstation migration and recovery on capped file-backed guests."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import subprocess
import sys

import migration_layout as layout

HERE = Path(__file__).resolve().parent
iso_harness = runpy.run_path(str(HERE / 'qualify-iso.py'))
Guest = iso_harness['Guest']


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_media(args, iso, record, seal, iso_hash):
    manifest = iso.parent / 'installation.json'
    checksum = (iso.parent / 'SHA256SUMS').read_text().splitlines()
    require(seal['profile'] == 'finite-native'
            and record['finiteRevision'] == seal['sourceRevision']
            and f'{iso_hash}  {iso.name}' in checksum
            and f'{iso_harness["file_sha256"](manifest)}  installation.json' in checksum,
            'Rescue ISO identity differs')
    if args.production_input is None:
        require(record['validationOnly'] is True and record['migrationRehearsal'] is True
                and seal['validationOnly'] is True and args.module_certificate is not None,
                'Expected a disposable migration ISO and module certificate')
        return None
    proof = json.loads(args.production_input.read_bytes())
    certificate = subprocess.check_output(
        ['openssl', 'x509', '-in', args.certificate, '-outform', 'DER'], timeout=30)
    require(record['validationOnly'] is False and not record.get('migrationRehearsal', False)
            and seal['validationOnly'] is False and proof['profile'] == seal['profile']
            and proof['image'] == record['payload']
            and proof['sourceRevision'] == seal['sourceRevision']
            and proof['bootableRootDigest'] == seal['bootableRootDigest']
            and hashlib.sha256(certificate).hexdigest() == proof['bootCertificateDerSha256']
            == seal['certificateDerSha256'], 'The ISO does not match the verified production seal')
    return proof


def qualify(args):
    branch = 'qualification/native-production-btrfs' if args.production_input else 'qualification/native-migration'
    require(os.environ.get('GITHUB_ACTIONS') == 'true'
            and os.environ.get('GITHUB_REPOSITORY') == 'closure-labs/finite'
            and os.environ.get('GITHUB_REF') == 'refs/heads/' + branch,
            'Migration rehearsal requires its dedicated hosted branch')
    require(os.access('/dev/kvm', os.R_OK | os.W_OK), 'KVM is unavailable')
    iso = args.iso.resolve(strict=True)
    record = json.loads((iso.parent / 'installation.json').read_text())
    seal = json.loads(args.seal.read_text())
    iso_hash = iso_harness['file_sha256'](iso)
    production = verify_media(args, iso, record, seal, iso_hash)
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
        harness = state / 'harness'
        harness.mkdir()
        for name in ('migration-guest.py', 'migration_layout.py', 'migration_steps.py',
                     'verity_stress.py', 'observe-migration.py', 'serial_records.py'):
            shutil.copyfile(HERE / name, harness / name)
        shutil.copyfile(HERE.parent / 'workstation/systemd-boot-preflight.py',
                        harness / 'systemd-boot-preflight.py')
        harness_media = state / 'harness.raw'
        iso_harness['prepare_readonly_inputs'](harness_media, harness, 0)
    guid = iso_harness['MOK_GUID']
    module_mok = ['--add-mok', guid, args.module_certificate] if args.module_certificate else []
    subprocess.run(['virt-fw-vars', '--input', firmware / 'OVMF_VARS_4M.ms.fd',
                    '--output', variables, '--add-mok', guid, args.certificate,
                    *module_mok], check=True, timeout=30)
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
            # Keep the same PCI topology on disk and rescue boots. OVMF
            # can add a BootOrder entry if the helper drive reappears.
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
                        # Match the disposable ISO's OSTree backend selection
                        # only in the live overlay used to create the fixture.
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
    require(before['kernelRelease'] == seal['kernelRelease'],
            'The legacy fixture and the native seal do not use the shared upstream kernel')
    recovery = {}
    # A measurement, not a gate: staging has failed intermittently with
    # fs-verity corruption on this Btrfs, and this looks for it directly.
    disk, vars_file = fork('verity-stress')
    try:
        stress = rescue(disk, vars_file, 'verity-stress', ['verity-stress'], baseline=before)['verity-stress']
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        stress = {'error': str(error)}
    (args.evidence / 'verity-stress.json').write_text(json.dumps(stress, indent=2) + '\n')
    print('Verity stress: ' + json.dumps(stress), flush=True)
    disk.unlink()
    vars_file.unlink()
    for phase, events in (
            ('shrink-fault', ['before-gpt-change']),
            ('efi-fault', ['before-gpt-change', 'partitioned', 'efi-recovered']),
            ('selector-fault', ['before-gpt-change', 'partitioned', 'native-armed'])):
        disk, vars_file = fork(phase)
        recovery[phase] = rescue(disk, vars_file, phase, events, baseline=before)
        boots[phase] = boot(disk, vars_file, 'old', phase + '-old-boot')
        if phase == 'selector-fault':
            require(boots[phase]['bootCurrent'] != recovery[phase]['native-armed']['bootNext'],
                    'Failed native selection did not return to the existing boot entry')
        disk.unlink()
        vars_file.unlink()
    disk, vars_file = fork('native')
    staged = rescue(disk, vars_file, 'native', ['before-gpt-change', 'partitioned', 'native-armed'],
                    baseline=before)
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
              'legacyArchiveSha256': legacy_hash, 'nativeRootDigest': seal['bootableRootDigest'],
              'nativeKernelRelease': seal['kernelRelease'],
              'guestMemoryMiB': iso_harness['MEMORY_MIB'], 'hostReserveMiB': iso_harness['RESERVE_MIB'], 'vcpu': 2,
              'legacyFixture': created, 'verityStress': stress, 'recovery': recovery, 'staged': staged, 'boots': boots}
    output = json.dumps(report, indent=2) + '\n'
    (args.evidence / 'migration-acceptance.json').write_text(output)
    print(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('iso', 'seal', 'legacy-archive', 'certificate', 'state', 'evidence'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--module-certificate', type=Path)
    parser.add_argument('--production-input', type=Path)
    try:
        qualify(parser.parse_args())
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'Stopped workstation-layout rehearsal: {error}')
