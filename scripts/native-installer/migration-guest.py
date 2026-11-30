#!/usr/bin/python3
"""Create and migrate the dedicated file-backed workstation rehearsal disk."""
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
import tempfile

import migration_layout as layout
import migration_steps as steps
import verity_stress
from serial_records import emit_record

WORK = Path('/run/finite-migration')
TOP = WORK / 'top'
TARGET = WORK / 'target'
DEPLOYMENT = WORK / 'deployment'
MEDIA = WORK / 'media'
MAPPER = 'finite-migration'
DEVICE = Path('/dev/mapper') / MAPPER
PATHS = steps.Paths(WORK, MAPPER)
UID, GID = 1234, 2345
ACCOUNT = 'finite-rehearsal'
HOME_MARKER = f'{ACCOUNT}/documents/example.txt'
MARKER = 'disposable workstation layout fixture\n'
OBSERVATION = Path('/usr/libexec/finite/observe-migration.py')


def run(*args, stdin=None, timeout=120):
    return subprocess.run(args, input=stdin, check=True, stdout=subprocess.PIPE,
                          timeout=timeout).stdout.decode().strip()


def process(*args, stdin=None, timeout=120):
    subprocess.run(args, input=stdin, check=True, timeout=timeout)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def mark(phase, **facts):
    emit_record('FINITE_MIGRATION', {'phase': phase, **facts})


def mount(device, target, options=None):
    command = ['mount', '--mkdir']
    if options:
        command.extend(['-o', options])
    process(*command, device, target)


def table(disk):
    return json.loads(run('sfdisk', '--json', disk))


def disk_for(phase):
    require(os.geteuid() == 0 and run('systemd-detect-virt', '--vm') in {'kvm', 'qemu'},
            'The rehearsal requires an isolated KVM guest')
    identifier = Path('/sys/class/dmi/id/product_serial').read_text().strip()
    require(identifier == 'finite-migration-' + phase and
            'finite.native-installer=1' in Path('/proc/cmdline').read_text().split(),
            'The rehearsal requires the dedicated native rescue guest')
    disk = str(layout.REHEARSAL_DISK.resolve(strict=True))
    require(re.fullmatch(r'/dev/vd[a-z]', disk) is not None and stat.S_ISBLK(Path(disk).stat().st_mode)
            and int(run('blockdev', '--getsz', disk)) == layout.DISK_SECTORS
            and int(run('blockdev', '--getss', disk)) == layout.SECTOR_BYTES
            and run('blockdev', '--getro', disk) == '0', 'Unexpected target disk identity or size')
    devices = json.loads(run('lsblk', '--json', '--output', 'NAME,MOUNTPOINTS', disk))['blockdevices']
    require(len(devices) == 1 and not any(devices[0]['mountpoints']), 'Mounted rehearsal target')
    for child in devices[0].get('children', []):
        require(not any(child['mountpoints']) and not child.get('children', []),
                'Rehearsal disk has active child mappings or mounts')
    return disk


def open_root(partition, secret):
    process('cryptsetup', 'open', '--type', 'luks2', '--key-file=-', partition, MAPPER, stdin=secret)


def boot_firmware():
    values = run('efibootmgr', '-v').splitlines()
    order = next(line.split(': ', 1)[1] for line in values if line.startswith('BootOrder: '))
    require(not any(line.startswith('BootNext: ') for line in values), 'A BootNext selection already exists')
    return values, order


def add_observation(root):
    unit = '[Unit]\nAfter=local-fs.target finite-efi-update.service nix.mount\nRequiresMountsFor=/var/home /nix\n\n' \
           '[Service]\nType=oneshot\nExecStart=/usr/bin/python3 /etc/finite-migration/observe.py\n' \
           'StandardOutput=journal+console\nStandardError=journal+console\n'
    etc = root / 'etc'
    (etc / 'finite-migration').mkdir(mode=0o700)
    (etc / 'finite-migration/observe.py').write_bytes(OBSERVATION.read_bytes())
    (etc / 'finite-migration/preflight.py').write_bytes(
        Path('/usr/libexec/finite/systemd-boot-preflight.py').read_bytes())
    (etc / 'finite-migration/serial_records.py').write_bytes(
        OBSERVATION.with_name('serial_records.py').read_bytes())
    (etc / 'finite-migration/migration_layout.py').write_bytes(
        OBSERVATION.with_name('migration_layout.py').read_bytes())
    unit_path = etc / 'systemd/system/finite-migration-observe.service'
    unit_path.write_text(unit)
    wants = unit_path.parent / 'multi-user.target.wants'
    wants.mkdir(parents=True, exist_ok=True)
    (wants / unit_path.name).symlink_to('../' + unit_path.name)


def account_and_home(root, fsuuid):
    process('groupadd', '--root', root, '--gid', str(GID), ACCOUNT)
    process('useradd', '--root', root, '--no-create-home', '--uid', str(UID),
            '--gid', str(GID), '--home-dir', '/var/home/' + ACCOUNT, ACCOUNT)
    fstab = root / 'etc/fstab'
    with fstab.open('a') as stream:
        stream.write(f'\nUUID={fsuuid} /var/home btrfs subvol=/home 0 0\n')
    add_observation(root)
    process('chroot', root, 'restorecon', '-RF', '/etc/finite-migration', '/etc/systemd/system',
            '/etc/fstab', '/etc/passwd', '/etc/group', '/etc/shadow', '/etc/gshadow')


def legacy(disk, secret, alternate):
    require(not run('lsblk', '-nr', '-o', 'PARTTYPE', disk), 'Legacy creation requires a blank fixture')
    process('sfdisk', disk, stdin=layout.original_table(disk).encode())
    process('udevadm', 'settle')
    layout.verify_table(disk, table(disk), layout.LEGACY)
    esp, boot, root = (layout.partition(disk, idx) for idx in (1, 7, 8))
    process('mkfs.fat', '-F', '32', '-n', 'FINITEESP', esp)
    process('mkfs.ext4', '-L', 'LEGACYBOOT', boot)
    process('cryptsetup', 'luksFormat', '--type', 'luks2', '--batch-mode', '--key-file=-', root, stdin=secret)
    # Both synthetic keys stay on the host or in the guest's private /run.
    # The raw file is ephemeral and never attached to a qualification receipt.
    with tempfile.NamedTemporaryFile(prefix='luks-key-', dir=WORK) as key:
        key.write(alternate)
        key.flush()
        process('cryptsetup', 'luksAddKey', '--batch-mode', '--key-file=-', root, key.name, stdin=secret)
    keyslots = json.loads(run('cryptsetup', 'luksDump', '--dump-json-metadata', root))['keyslots']
    require(len(keyslots) == 2, 'Fixture requires a distinct alternate LUKS keyslot')
    open_root(root, secret)
    process('mkfs.btrfs', '-L', 'REHEARSAL', DEVICE)
    mount(DEVICE, TOP, 'subvolid=5')
    for name in ('root', 'home'):
        process('btrfs', 'subvolume', 'create', TOP / name)
    path = TOP / 'home' / HOME_MARKER
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(MARKER)
    os.chown(TOP / 'home' / ACCOUNT, UID, GID)
    os.chown(TOP / 'home' / HOME_MARKER, UID, GID)
    mount(DEVICE, TARGET, 'subvol=/root')
    mount(boot, TARGET / 'boot')
    mount(esp, TARGET / 'boot/efi')
    media = Path('/dev/disk/by-id/virtio-FINITEMIGRATIONDATA')
    require(run('blockdev', '--getro', media) == '1', 'Legacy input is writable')
    mount(media, MEDIA, 'ro,noload,nodev,nosuid,noexec')
    archive = MEDIA / 'legacy.oci.tar'
    require(sha256(archive) == (MEDIA / 'legacy.sha256').read_text().strip(), 'Legacy archive hash differs')
    luks = run('cryptsetup', 'luksUUID', root)
    fsuuid = run('blkid', '-s', 'UUID', '-o', 'value', DEVICE)
    root_spec = 'UUID=' + fsuuid
    subvolume = 'rootflags=subvol=/root'
    scratch = TOP / 'scratch'
    scratch.mkdir()
    process('mount', '--bind', scratch, '/var/tmp')
    process('bootc', 'install', 'to-filesystem', '--bootloader', 'grub', '--skip-fetch-check',
            '--skip-finalize', '--bound-images', 'skip', '--source-imgref', 'oci-archive:' + str(archive),
            '--target-imgref', 'ghcr.io/closure-labs/finite:finite',
            '--root-mount-spec', root_spec, '--karg', subvolume,
            '--karg', 'rd.luks.uuid=' + luks, '--karg', 'console=ttyS0,115200n8',
            '--karg', 'rd.plymouth=0', '--karg', 'plymouth.enable=0', TARGET, timeout=1800)
    process('umount', '/var/tmp')
    require((TARGET / 'ostree/repo/config').is_file(), 'Legacy fixture install did not create an OSTree repository')
    DEPLOYMENT.mkdir()
    process('bootc', 'install', 'mount', '--sysroot', TARGET, '--latest', DEPLOYMENT)
    account_and_home(DEPLOYMENT, fsuuid)
    process('umount', '--recursive', DEPLOYMENT)
    boot_dir = TARGET / 'boot'
    loader = boot_dir / 'loader'
    # Retain the offline view for triage. The running GRUB entry and actual
    # mounted old subvolume are the gate before opening any migration fork.
    bls_entries = {}
    for entry in sorted(boot_dir.glob('loader*/entries/*.conf')):
        options = [words[1:] for line in entry.read_text().splitlines()
                   if (words := line.split()) and words[0] == 'options']
        bls_entries[str(entry.relative_to(boot_dir))] = [
            arg for row in options for arg in row if arg.startswith(('root=', 'rootflags=', 'ostree='))]
    boot_inventory = {'loaderLink': os.readlink(loader) if loader.is_symlink() else None,
                      'topLevel': sorted(entry.name for entry in boot_dir.iterdir()), 'blsEntries': bls_entries}
    process('umount', '--recursive', TARGET)
    process('umount', TOP, MEDIA)
    process('cryptsetup', 'close', MAPPER)
    _, order = boot_firmware()
    mark('legacy-created', bootOrder=order, gpt=table(disk), luksKeyslots=len(keyslots),
         rootMountSpec=root_spec, rootFlags=subvolume, bootInventory=boot_inventory)


def resize(disk, secret, *, interrupt=False):
    sizes = steps.shrink(disk, PATHS, secret)
    mark('before-gpt-change', **sizes)
    if interrupt:
        return False
    steps.repartition(disk, PATHS, secret, sizes['mappedSectors'])
    mark('partitioned', btrfsBytes=sizes['btrfsBytes'], mappedSectors=sizes['mappedSectors'], gpt=table(disk))
    return True


def native(disk, phase):
    installer = steps.load_installer()
    pins = steps.verified_pins(installer)
    _, order = boot_firmware()
    protected, original = steps.stage(disk, PATHS, pins, installer, bootc_timeout=1800)
    require(protected == ['EFI/BOOT', 'EFI/fedora'], 'Unexpected original EFI directories')
    esp = TARGET / 'efi'
    account_and_home(DEPLOYMENT, run('blkid', '-s', 'UUID', '-o', 'value', DEVICE))
    state = DEPLOYMENT / 'var/lib/finite/efi-updates'
    updater = steps.UPDATER
    if phase == 'efi-fault':
        update = runpy.run_path(updater)
        functions = update['apply'].__globals__
        atomic_bytes = functions['atomic_bytes']

        def stop_after_write(path, data):
            atomic_bytes(path, data)
            if path.is_relative_to(esp / 'EFI/finite'):
                raise InterruptedError('Fixture interruption after the first EFI write')

        functions['atomic_bytes'] = stop_after_write
        payload = update['load_payload'](DEPLOYMENT / 'usr/lib/finite/efi',
                                         DEPLOYMENT / 'usr/share/finite/secure-boot/finite-boot.pem')
        state.mkdir(mode=0o700, parents=True)
        uuid = run('blkid', '-s', 'UUID', '-o', 'value', layout.partition(disk, 1)).upper()
        try:
            update['apply'](esp, state, update['mapping'](payload, False), esp_uuid=uuid)
        except InterruptedError:
            journal, = state.glob('*/journal.json')
            require(json.loads(journal.read_text())['phase'] == 'prepared', 'Prepared journal missing')
        else:
            raise ValueError('Fixture did not reach an EFI write')
        process('python3', updater, '--esp', esp, '--state', state, '--recover', journal.parent.name)
        require(json.loads(journal.read_text())['phase'] == 'recovered', 'Recovery journal was not resolved')
        require(not steps.efi_inventory(esp, ['EFI/finite']), 'Recovery left a partial native shim path')
        mark('efi-recovered', generation=journal.parent.name, bootOrder=order)
    else:
        steps.install_efi(PATHS)
        steps.set_default_root(PATHS)
        loader_name = 'not-installed.efi' if phase == 'selector-fault' else 'shimx64.efi'
        require((esp / 'EFI/finite' / loader_name).exists() == (phase != 'selector-fault'),
                'Unexpected native selection target')
        number = steps.create_entry(disk, 'Finite native rehearsal', loader_name, order)
        steps.arm(number, order)
        mark('native-armed', bootOrder=order, bootNext=number, selectedLoader=loader_name, oldEfi=original)
    require(steps.efi_inventory(esp, protected) == original, 'Original EFI files differ after staging')
    steps.release(PATHS)


def stress(disk, secret):
    """Measure fs-verity read-back failures on the legacy Btrfs. The fork is discarded."""
    steps.open_root(layout.partition(disk, 8), PATHS, secret)
    mount(DEVICE, TOP, 'subvolid=5')
    directory = TOP / 'verity-stress'
    process('btrfs', 'subvolume', 'create', directory)
    try:
        summary = verity_stress.run(directory)
    finally:
        process('btrfs', 'subvolume', 'delete', directory)
        process('umount', TOP)
        process('cryptsetup', 'close', MAPPER)
    mark('verity-stress', **summary)


def diagnose():
    """Describe a half-staged native root: how it is mounted and which objects are bad."""
    try:
        if not (PATHS.target / 'composefs/objects').is_dir():
            return
        mounts = [line for line in Path('/proc/mounts').read_text().splitlines() if str(WORK) in line]
        count, failed = steps.corrupt_objects(PATHS.target)
        report = {'mounts': mounts, 'objects': count, 'corrupt': failed[:20], 'corruptCount': len(failed)}
        print('FINITE_MIGRATION_OBJECTS ' + json.dumps(report), flush=True)
        for name in failed[:2]:
            path = PATHS.target / name.split(': ')[0]
            for command in (['stat', '--format=%n inode=%i size=%s blocks=%b', path], ['filefrag', '-v', path]):
                result = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
                print('\n'.join((result.stdout + result.stderr).splitlines()[:60]), flush=True)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'FINITE_MIGRATION_OBJECTS unavailable: {error}', flush=True)


def main():
    phase = Path('/sys/class/dmi/id/product_serial').read_text().strip().removeprefix('finite-migration-')
    require(phase in {'legacy', 'verity-stress', 'shrink-fault', 'efi-fault', 'selector-fault', 'native'},
            'Unexpected rescue rehearsal phase')
    disk = disk_for(phase)
    firmware, order = boot_firmware()
    current = next(line.split(': ', 1)[1] for line in firmware if line.startswith('BootCurrent: '))
    require(re.fullmatch(r'[0-9A-Fa-f]{4}', current), 'Invalid rescue boot entry number')
    entry = next((line for line in firmware if re.match(r'Boot' + current + r'\*?\s+', line)), '')
    require(entry, 'The running rescue boot entry is missing')
    mark('rescue-boot', bootCurrent=current, bootOrder=order, bootDevice=entry,
         kernelRelease=os.uname().release)
    # A real tty with echo disabled keeps even the disposable password out of
    # retained serial transcripts. cryptsetup reads it through stdin pipes.
    secret = getpass.getpass('LUKS passphrase: ').encode()
    require(bool(secret), 'Empty disposable LUKS passphrase')
    if phase == 'legacy':
        WORK.mkdir()
        alternate = getpass.getpass('LUKS alternate passphrase: ').encode()
        require(alternate and alternate != secret, 'Expected a distinct alternate LUKS passphrase')
        legacy(disk, secret, alternate)
    elif phase == 'verity-stress':
        stress(disk, secret)
    elif resize(disk, secret, interrupt=phase == 'shrink-fault'):
        native(disk, phase)
    process('sync')
    mark('shutdown', action=phase)
    process('systemctl', '--no-block', 'poweroff')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        # The console is quiet. Keep the kernel's account of a storage or
        # filesystem failure beside the command that reported it.
        kernel = subprocess.run(['dmesg', '--level=emerg,alert,crit,err,warn', '--notime'],
                                capture_output=True, text=True, timeout=30, check=False).stdout
        print('FINITE_MIGRATION_KERNEL\n' + '\n'.join(kernel.splitlines()[-40:]), flush=True)
        diagnose()
        sys.exit(f'FINITE_MIGRATION_FAILED {error}')
