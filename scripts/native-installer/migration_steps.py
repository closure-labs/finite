"""Disk, EFI and firmware steps of the parallel native migration.

The VM rehearsal (`migration-guest.py`) and the operator command
(`scripts/workstation/migrate-native.py`) both call these functions, so the
hardware run executes the code the rehearsal qualified. Callers verify the
disk identity first and supply the LUKS secret; nothing here selects a disk.
"""
import dataclasses
import hashlib
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys

import migration_layout as layout

INSTALLER = Path('/usr/libexec/finite/finite-native-install')
UPDATER = '/usr/libexec/finite/update-efi'
NATIVE_ROOT = 'root-native'
SCRATCH = 'native-scratch'
FALLBACK = 'EFI/BOOT/BOOTX64.EFI'
# Directories the native installation itself may create or change on the ESP.
NATIVE_EFI = {'finite', 'systemd', 'Linux'}
DROP_CACHES = Path('/proc/sys/vm/drop_caches')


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


@dataclasses.dataclass(frozen=True)
class Paths:
    work: Path
    mapper: str = 'finite-migration'

    @property
    def top(self):
        return self.work / 'top'

    @property
    def target(self):
        return self.work / 'target'

    @property
    def deployment(self):
        return self.work / 'deployment'

    @property
    def device(self):
        return Path('/dev/mapper') / self.mapper


def mount(device, target, options=None):
    command = ['mount', '--mkdir']
    if options:
        command.extend(['-o', options])
    process(*command, device, target)


def table(disk):
    return json.loads(run('sfdisk', '--json', disk))


def load_installer(path=INSTALLER):
    """Load the media's installer. It imports helpers that sit beside it."""
    directory = str(Path(path).parent)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    return runpy.run_path(str(path))


def verified_pins(installer):
    pins = installer['load_pins']()
    installer['check_environment'](pins)
    installer['verify_payload'](pins)
    return pins


def boot_firmware():
    values = run('efibootmgr', '-v').splitlines()
    order = next(line.split(': ', 1)[1] for line in values if line.startswith('BootOrder: '))
    require(not any(line.startswith('BootNext: ') for line in values), 'A BootNext selection already exists')
    return values, order


def open_root(partition, paths, secret):
    process('cryptsetup', 'open', '--type', 'luks2', '--key-file=-', partition, paths.mapper, stdin=secret)


def payload_offset(partition):
    segments = json.loads(run('cryptsetup', 'luksDump', '--dump-json-metadata', partition))['segments']
    require(set(segments) == {'0'} and segments['0']['type'] == 'crypt',
            'Expected one standard dm-crypt segment')
    return int(segments['0']['offset'])


def shrink(disk, paths, secret):
    """Shrink Btrfs, then the open mapping. The GPT is not touched.

    Reopening the unchanged partition maps its full size again and resizing
    Btrfs to its current size does nothing, so an interrupted run can repeat
    this step.
    """
    root = layout.partition(disk, 8)
    layout.verify_table(disk, table(disk), layout.LEGACY)
    open_root(root, paths, secret)
    offset = payload_offset(root)
    sectors, size = layout.shrink_sizes(offset, int(run('blockdev', '--getsize64', paths.device)))
    mount(paths.device, paths.top, 'subvolid=5')
    process('btrfs', 'filesystem', 'resize', str(size), paths.top, timeout=3600)
    devices = re.findall(r'\bdevid\s+(\d+)\s+size\s+(\d+)', run('btrfs', 'filesystem', 'show', '--raw', paths.top))
    require(devices == [('1', str(size))], 'Unexpected Btrfs size after shrinking')
    process('umount', paths.top)
    process('cryptsetup', 'resize', '--key-file=-', '--size', str(sectors), paths.mapper, stdin=secret)
    require(int(run('blockdev', '--getsz', paths.device)) == sectors, 'Encrypted mapping did not shrink')
    process('cryptsetup', 'close', paths.mapper)
    return {'btrfsBytes': size, 'mappedSectors': sectors, 'luksPayloadOffset': offset}


def repartition(disk, paths, secret, sectors):
    """Write the native GPT once, recheck the filesystem, format only p9.

    Leaves the encrypted root open for staging.
    """
    original = table(disk)
    new_table = layout.native_table(disk, original)
    process('sfdisk', '--wipe', 'never', '--wipe-partitions', 'never', disk, stdin=new_table.encode())
    process('udevadm', 'settle')
    verify_native_table(disk, original)
    open_checked(disk, paths, secret, sectors)
    process('btrfs', 'check', '--readonly', paths.device, timeout=3600)
    process('mkfs.fat', '-F', '32', '-n', 'XBOOTLDR', layout.partition(disk, 9))


def verify_native_table(disk, original):
    actual_id, actual = layout.verify_table(disk, table(disk), layout.NATIVE)
    old_id, old = layout.verify_table(disk, original, layout.LEGACY)
    require(actual_id == old_id and all(actual[number] == uuid for number, uuid in old.items()),
            'Original GPT identity changed')


def open_checked(disk, paths, secret, sectors):
    open_root(layout.partition(disk, 8), paths, secret)
    require(int(run('blockdev', '--getsz', paths.device)) == sectors, 'Reopened dm-crypt geometry differs')


def efi_inventory(esp, names):
    return {str(path.relative_to(esp)): sha256(path) for name in names
            for path in (esp / name).rglob('*') if path.is_file()}


def existing_efi(esp):
    """Every boot directory already on the ESP that the native install must not change."""
    efi = esp / 'EFI'
    return sorted(f'EFI/{path.name}' for path in efi.iterdir() if path.is_dir() and path.name not in NATIVE_EFI)


def esp_entries(esp):
    """Loader entries and a default selection already on the ESP.

    The native systemd-boot reads `loader/` on the ESP as well as XBOOTLDR.
    An older entry or `default` line there can win over the native UKI.
    """
    entries = sorted(str(path.relative_to(esp)) for path in (esp / 'loader/entries').glob('*.conf'))
    config = esp / 'loader/loader.conf'
    default = [line for line in config.read_text().splitlines()
               if line.split()[:1] == ['default']] if config.is_file() else []
    return entries, default


def corrupt_objects(target):
    """Read every stored object of the installed image back from disk.

    Returns the object count and the paths that failed. The objects carry
    fs-verity, so a block that does not match its hash fails the read. Cached
    pages predate that check, hence the flush and cache drop first.
    """
    objects = target / 'composefs/objects'
    require(objects.is_dir(), 'The installed image has no composefs object store')
    process('sync')
    DROP_CACHES.write_text('3\n')
    count, failed = 0, []
    for path in sorted(item for item in objects.rglob('*') if item.is_file() and not item.is_symlink()):
        count += 1
        try:
            with path.open('rb') as stream:
                while stream.read(1 << 20):
                    pass
        except OSError as error:
            failed.append(f'{path.relative_to(target)}: {error.strerror}')
    return count, failed


def verify_objects(target):
    count, failed = corrupt_objects(target)
    require(count, 'The composefs object store is empty')
    require(not failed, f'{len(failed)} of {count} installed objects are corrupt on disk: ' + '; '.join(failed[:5]))
    return count


def stage(disk, paths, pins, installer, protected=None, *, bootc_timeout=3600):
    """Install the native image into a new subvolume beside the old root.

    Expects the encrypted root open. Leaves top, target and deployment mounted
    and returns the hashes of the protected original EFI files.
    """
    esp_device, xbootldr = (layout.partition(disk, idx) for idx in (1, 9))
    mount(paths.device, paths.top, 'subvolid=5')
    require(not (paths.top / NATIVE_ROOT).exists(), 'A native root subvolume already exists')
    process('btrfs', 'subvolume', 'create', paths.top / NATIVE_ROOT)
    mount(paths.device, paths.target, 'subvol=/' + NATIVE_ROOT)
    mount(esp_device, paths.target / 'efi')
    mount(xbootldr, paths.target / 'boot')
    esp = paths.target / 'efi'
    protected = existing_efi(esp) if protected is None else protected
    original = efi_inventory(esp, protected)
    require('EFI/fedora/shimx64.efi' in original, 'Old Fedora shim entry not found on ESP')
    fallback = {name: (esp / name).read_bytes() for name in original if name.startswith('EFI/BOOT/')}
    # bootc unpacks under /var/tmp, which is RAM-backed on live media.
    scratch = paths.top / SCRATCH
    scratch.mkdir(exist_ok=True)
    process('mount', '--bind', scratch, '/var/tmp')
    try:
        process('bootc', 'install', 'to-filesystem', '--composefs-backend', '--bootloader', 'systemd',
                '--generic-image', '--skip-fetch-check', '--skip-finalize',
                '--source-imgref', pins['sourceImgref'], '--target-imgref', pins['targetImgref'],
                paths.target, timeout=bootc_timeout)
    finally:
        process('umount', '/var/tmp')
        # bootctl may install its own fallback. Keep the original fallback
        # bytes and remove only this installer-created fallback file.
        for name, data in fallback.items():
            path = esp / name
            if not path.exists() or path.read_bytes() != data:
                path.write_bytes(data)
        for name in set(efi_inventory(esp, ['EFI/BOOT'])) - set(fallback):
            require(name.upper() == FALLBACK, 'Unexpected replacement fallback path')
            (esp / name).unlink()
    require(efi_inventory(esp, protected) == original, 'Original shim, GRUB or fallback files changed')
    process('rm', '-rf', '--one-file-system', scratch)
    # bootc only reads back the files it copies to the boot partition.
    verify_objects(paths.target)
    installer['verify_placement'](paths.target)
    paths.deployment.mkdir(exist_ok=True)
    process('bootc', 'install', 'mount', '--sysroot', paths.target, '--latest', paths.deployment)
    installer['configure_target'](paths.deployment, paths.target)
    # The old fallback loader stays the legacy one until acceptance.
    (paths.deployment / 'etc/finite/bootloader.json').write_text('{"schema":1,"manageFallback":false}\n')
    return protected, original


def add_account(root, name, uid, gid, *, group=None, comment=None, shell=None):
    process('groupadd', '--root', root, '--gid', str(gid), group or name)
    command = ['useradd', '--root', root, '--no-create-home', '--uid', str(uid), '--gid', str(gid),
               '--home-dir', '/var/home/' + name]
    if comment:
        command.extend(['--comment', comment])
    if shell:
        command.extend(['--shell', shell])
    process(*command, name)


def add_home(root, fsuuid, options=''):
    fstab = root / 'etc/fstab'
    require(not any(len(fields := line.split()) > 1 and not fields[0].startswith('#') and fields[1] == '/var/home'
                    for line in fstab.read_text().splitlines()), 'The native fstab already mounts /var/home')
    with fstab.open('a') as stream:
        stream.write(f'\nUUID={fsuuid} /var/home btrfs {",".join(filter(None, ["subvol=/home", options]))} 0 0\n')


def restorecon(root, *names):
    process('chroot', root, 'restorecon', '-RF', *names)


def install_efi(paths):
    """Add Finite's shim, MokManager and signed systemd-boot under EFI/finite."""
    state = paths.deployment / 'var/lib/finite/efi-updates'
    process('python3', UPDATER, '--esp', paths.target / 'efi', '--state', state,
            '--install-root', paths.deployment)
    restorecon(paths.deployment, '/etc/finite', '/var/lib/finite/efi-updates')


def set_default_root(paths):
    process('btrfs', 'subvolume', 'set-default', paths.top / NATIVE_ROOT)


def create_entry(disk, label, loader_name, order):
    """Create a firmware entry outside BootOrder and return its number."""
    values, before = boot_firmware()
    pattern = r'Boot([0-9A-Fa-f]{4})\*?\s+' + re.escape(label) + r'\s'
    require(before == order and not any(re.match(pattern, line) for line in values),
            'BootOrder changed or the native firmware entry already exists')
    loader = r'\EFI\finite' + '\\' + loader_name
    process('efibootmgr', '--create-only', '--disk', disk, '--part', '1', '--label', label, '--loader', loader)
    values, after = boot_firmware()
    partuuid = run('lsblk', '-dnro', 'PARTUUID', layout.partition(disk, 1))
    numbers = [match[1] for line in values if (match := re.match(pattern, line))
               and f'HD(1,GPT,{partuuid},'.casefold() in line.casefold() and loader.casefold() in line.casefold()]
    require(len(numbers) == 1 and after == order and numbers[0] not in order.split(','),
            'Could not create a separate native boot entry')
    return numbers[0]


def arm(number, order):
    process('efibootmgr', '--bootnext', number)
    armed = run('efibootmgr').splitlines()
    require(f'BootNext: {number}' in armed and f'BootOrder: {order}' in armed,
            'Could not arm the one-time native boot without changing BootOrder')


def release(paths):
    """Unmount and close whatever this run still holds, in order."""
    for mountpoint in (paths.deployment, paths.target):
        if mountpoint.is_mount():
            process('umount', '--recursive', mountpoint)
    if paths.top.is_mount():
        process('umount', paths.top)
    if paths.device.exists():
        process('cryptsetup', 'close', paths.mapper)
    process('sync')
