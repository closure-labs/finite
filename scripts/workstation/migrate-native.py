#!/usr/bin/env python3
"""Stage the native system beside the workstation's OSTree installation.

Run from the verified native rescue media, as root, one phase at a time:

  check      read-only: media, disk identity, both LUKS secrets, space, ESP
  shrink     shrink Btrfs and the open mapping (GPT unchanged)
  partition  write the native GPT once and format only the new XBOOTLDR
  stage      install into a new root subvolume, carry over the account, add EFI/finite
  arm        create a firmware entry outside BootOrder and select it once
  release    unmount and close anything a stopped phase left open
  recover-efi  finish or undo an interrupted EFI update
  status     show the disk layout and recorded progress

`accept` runs later, on the first native boot. Every phase re-verifies the
disk from its own contents; the progress file only stores what it reports.
The disk steps are the ones the VM rehearsal runs (`migration_steps.py`).
"""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'scripts/native-installer'))
import migration_layout as layout  # noqa: E402
import migration_steps as steps  # noqa: E402
from migration_steps import process, require, run  # noqa: E402

DISK = '/dev/nvme0n1'
ESP_PARTUUID = '5bc0db94-2336-4824-b55c-1c6d8395221b'
LUKS_UUID = 'c9dbefef-23cd-4ca8-86f2-8332f16e8bd4'
PATHS = steps.Paths(Path('/run/finite-migration'))
ESP_VIEW = PATHS.work / 'esp'
LABEL = 'Finite native'
TARGET_IMGREF = 'ghcr.io/closure-labs/finite:finite-native'
MIN_FREE_BYTES = 40 * 1024**3
MIN_ESP_FREE_BYTES = 64 * 1024**2
NATIVE_SECTORS = layout.NATIVE[8][1] - layout.NATIVE[8][0]


def load_identity(records):
    identity = json.loads((records / 'identity.json').read_text())
    account = identity['account']
    require(identity['schema'] == 1 and re.fullmatch(r'[a-z_][a-z0-9_-]*', account['name'])
            and type(account['uid']) is int and type(account['gid']) is int and account['uid'] >= 1000
            and re.fullmatch(r'[0-9A-Fa-f]{4}(,[0-9A-Fa-f]{4})*', identity['bootOrder'])
            and re.fullmatch(r'[0-9a-f-]{36}', identity['rootUuid'])
            and identity['diskById'].startswith('/dev/disk/by-id/nvme-'), 'Invalid identity record')
    return identity


def gpt_state(disk):
    dump = steps.table(disk)
    for name, expected in (('legacy', layout.LEGACY), ('native', layout.NATIVE)):
        try:
            layout.verify_table(disk, dump, expected)
            return name
        except ValueError:
            pass
    raise ValueError('The partition table is neither the recorded legacy layout nor the native layout')


def idle(node):
    return not any(node.get('mountpoints') or []) and all(idle(child) for child in node.get('children') or [])


def verify_rescue():
    require(os.geteuid() == 0 and Path('/sys/firmware/efi/efivars').is_dir(), 'Run as root on UEFI rescue media')
    require('finite.native-installer=1' in Path('/proc/cmdline').read_text().split(),
            'Run from the Finite native rescue media')
    require(run('systemctl', 'show', '-p', 'LoadState', '--value', 'finite-native-installer.service') == 'masked',
            'The whole-disk installer is not masked on this boot')
    require(run('mokutil', '--sb-state').splitlines()[0] == 'SecureBoot enabled', 'Secure Boot is not enabled')


def verify_disk(identity, records):
    """The recorded workstation disk, idle, with records kept somewhere else."""
    verify_rescue()
    link = Path(identity['diskById'])
    require(link.is_symlink() and str(link.resolve(strict=True)) == DISK, 'Recorded disk ID does not name ' + DISK)
    require(int(run('blockdev', '--getsz', DISK)) == layout.DISK_SECTORS
            and int(run('blockdev', '--getss', DISK)) == layout.SECTOR_BYTES
            and run('lsblk', '-dnro', 'PARTUUID', layout.partition(DISK, 1)) == ESP_PARTUUID
            and run('cryptsetup', 'luksUUID', layout.partition(DISK, 8)) == LUKS_UUID
            and run('blkid', '-s', 'TYPE', '-o', 'value', layout.partition(DISK, 7)) == 'ext4',
            'This is not the recorded workstation disk')
    require_passphrase_only(steps.run('cryptsetup', 'luksDump', '--dump-json-metadata', layout.partition(DISK, 8)))
    devices = json.loads(run('lsblk', '--json', '--output', 'PATH,TYPE,MOUNTPOINTS', DISK))['blockdevices']
    require(len(devices) == 1 and idle(devices[0])
            and all(not child.get('children') for child in devices[0].get('children', []))
            and not PATHS.device.exists(),
            'The disk has mounts or open mappings; run the release phase first')
    source, kind = run('findmnt', '-no', 'SOURCE,FSTYPE', '-T', records).split()[:2]
    require(not source.startswith(DISK) and kind not in {'tmpfs', 'ramfs', 'overlay'},
            'Keep the records on the external volume, not on the workstation disk or in memory')
    _, order = steps.boot_firmware()
    require(order == identity['bootOrder'], f'BootOrder {order} differs from the recorded {identity["bootOrder"]}')
    return order


def read_secret(prompt='LUKS passphrase or recovery key: '):
    secret = getpass.getpass(prompt).encode()
    require(bool(secret), 'Empty LUKS secret')
    process('cryptsetup', 'open', '--type', 'luks2', '--test-passphrase', '--key-file=-',
            layout.partition(DISK, 8), stdin=secret)
    return secret


def confirm(word, summary):
    print('\n' + summary)
    require(input(f'Type "{word}" to continue: ').strip() == word, 'Not confirmed; nothing was changed')


def progress(records, **facts):
    path = records / 'progress.json'
    state = json.loads(path.read_text()) if path.exists() else {}
    state.update(facts)
    path.write_text(json.dumps(state, indent=2) + '\n')
    return state


def verify_media(records, payload):
    """Authenticate the embedded payload and the boot certificate before any write."""
    installer = steps.load_installer()
    pins = steps.verified_pins(installer)
    require(pins['payloadDigest'] == payload and pins['targetImgref'] == TARGET_IMGREF,
            'The media payload is not the qualified production digest')
    der = records / 'finite-boot.der'
    process('openssl', 'x509', '-in', '/usr/share/finite/secure-boot/finite-boot.pem', '-outform', 'DER', '-out', der)
    pinned = json.loads((REPO / 'sources/boot-signing.json').read_text())['certificateDerSha256']
    require(steps.sha256(der) == pinned, 'The media boot certificate differs from the reviewed pin')
    from finite_mok import enrolled_mok_certificates
    require(der.read_bytes() in enrolled_mok_certificates(),
            'The production boot certificate is not enrolled in MOK; enroll it from the legacy system first')
    return installer, pins


def btrfs_bytes(top):
    devices = re.findall(r'\bdevid\s+(\d+)\s+size\s+(\d+)', run('btrfs', 'filesystem', 'show', '--raw', top))
    require(len(devices) == 1 and devices[0][0] == '1', 'Expected a single-device Btrfs filesystem')
    return int(devices[0][1])


def require_passphrase_only(metadata):
    """The rehearsal unlocked with passphrase keyslots only; a hardware token is untested.

    The sealed native boot carries no rd.luks options, so how it treats an
    enrolled FIDO2, TPM2 or PKCS#11 token is unknown.
    """
    tokens = sorted({token['type'] for token in json.loads(metadata).get('tokens', {}).values()}
                    - {'systemd-recovery'})
    require(not tokens, f'The LUKS header holds {tokens} tokens. Wipe them from the legacy system '
                        '(systemd-cryptenroll --wipe-slot=fido2), reboot it once and take a new backup')


def shrunk_bytes():
    offset = steps.payload_offset(layout.partition(DISK, 8))
    return NATIVE_SECTORS * layout.SECTOR_BYTES - offset - layout.BTRFS_SLACK_BYTES, NATIVE_SECTORS - offset // 512


def inspect_root(identity, secret, *, native_root=None):
    """Read-only look inside the encrypted root. Returns Btrfs size and free bytes."""
    steps.open_root(layout.partition(DISK, 8), PATHS, secret)
    try:
        require(run('blkid', '-s', 'UUID', '-o', 'value', PATHS.device) == identity['rootUuid'],
                'The filesystem UUID differs from the legacy root=UUID= argument')
        steps.mount(PATHS.device, PATHS.top, 'ro,subvolid=5')
        try:
            name = identity['account']['name']
            owner = (PATHS.top / 'home' / name).stat()
            require((PATHS.top / 'root/ostree/repo/config').is_file() and (PATHS.top / 'home/nix/store').is_dir(),
                    'Expected the OSTree root subvolume and /nix inside the home subvolume')
            require((owner.st_uid, owner.st_gid) == (identity['account']['uid'], identity['account']['gid']),
                    'The home directory owner differs from the recorded account')
            require(native_root is None or (PATHS.top / steps.NATIVE_ROOT).exists() == native_root,
                    'Unexpected state of the native root subvolume')
            usage = run('btrfs', 'filesystem', 'usage', '-b', PATHS.top)
            free = int(re.search(r'Free \(estimated\):\s+(\d+)', usage)[1])
            return btrfs_bytes(PATHS.top), free
        finally:
            process('umount', PATHS.top)
    finally:
        process('cryptsetup', 'close', PATHS.mapper)


def view_esp():
    steps.mount(layout.partition(DISK, 1), ESP_VIEW, 'ro')
    return ESP_VIEW


def check(args, identity):
    verify_disk(identity, args.records)
    verify_media(args.records, args.payload)
    state = gpt_state(DISK)
    secret = read_secret('First LUKS secret (the one you will type at the native boot): ')
    read_secret('Second LUKS secret: ')
    size, free = inspect_root(identity, secret)
    target, _ = shrunk_bytes()
    require(free >= MIN_FREE_BYTES, f'Only {free // 1024**3} GiB free; the shrink and second root need 40 GiB')
    esp = view_esp()
    try:
        available = os.statvfs(esp)
        entries, default = steps.esp_entries(esp)
        report = {'gpt': state, 'btrfsBytes': size, 'btrfsTargetBytes': target, 'btrfsFreeBytes': free,
                  'alreadyShrunk': size == target, 'protectedEfi': steps.existing_efi(esp),
                  'espFreeBytes': available.f_bavail * available.f_frsize,
                  'espLoaderEntries': entries, 'espLoaderDefault': default}
    finally:
        process('umount', esp)
    require(report['espFreeBytes'] >= MIN_ESP_FREE_BYTES, 'The ESP has too little free space for EFI/finite')
    require((size == target) or (state == 'legacy' and size > target), 'Unexpected Btrfs size for this layout')
    progress(args.records, check=report)
    print(json.dumps(report, indent=2))
    if entries or default:
        print('\nThe ESP already holds loader entries or a default selection (the earlier boot trial).\n'
              'The native systemd-boot would read them. The stage phase stops unless you pass\n'
              '--retire-esp-entries, which removes them after saving the whole ESP to the records.')


def shrink(args, identity):
    verify_disk(identity, args.records)
    require(gpt_state(DISK) == 'legacy', 'The partition table is already native; the shrink is done')
    secret = read_secret()
    target, sectors = shrunk_bytes()
    confirm('shrink', f'Shrink Btrfs to {target} bytes and the open mapping to {sectors} sectors.\n'
                      'The partition table is not changed. The old system keeps booting afterwards.')
    sizes = steps.shrink(DISK, PATHS, secret)
    require((sizes['btrfsBytes'], sizes['mappedSectors']) == (target, sectors), 'Shrink sizes differ from the plan')
    progress(args.records, shrink=sizes)
    print('Shrunk. The GPT is unchanged. Next: partition')


def partition(args, identity):
    verify_disk(identity, args.records)
    secret = read_secret()
    target, sectors = shrunk_bytes()
    xbootldr = layout.partition(DISK, 9)
    if gpt_state(DISK) == 'legacy':
        size, _ = inspect_root(identity, secret, native_root=False)
        require(size == target, 'Btrfs is not shrunk to the planned size; run the shrink phase first')
        (args.records / 'original.sfdisk').write_text(run('sfdisk', '--dump', DISK) + '\n')
        (args.records / 'original.gpt.json').write_text(json.dumps(steps.table(DISK), indent=2) + '\n')
        confirm('partition', f'Write the native GPT to {DISK}: p8 ends at sector {layout.XBOOTLDR_START} and becomes\n'
                             'the discoverable root type; a new 4 GiB p9 is formatted as XBOOTLDR.\n'
                             'p1 and p7 are not touched. This is the one partition-table write.')
        steps.repartition(DISK, PATHS, secret, sectors)
    else:
        # The GPT write finished earlier; complete only what is missing.
        original = json.loads((args.records / 'original.gpt.json').read_text())
        steps.verify_native_table(DISK, original)
        steps.open_checked(DISK, PATHS, secret, sectors)
        process('btrfs', 'check', '--readonly', PATHS.device, timeout=3600)
        kind = run('blkid', '-s', 'TYPE', '-o', 'value', xbootldr)
        require(kind in {'', 'vfat'}, 'The new partition holds an unexpected filesystem')
        if not kind:
            process('mkfs.fat', '-F', '32', '-n', 'XBOOTLDR', xbootldr)
    steps.release(PATHS)
    (args.records / 'native.gpt.json').write_text(json.dumps(steps.table(DISK), indent=2) + '\n')
    progress(args.records, partition={'mappedSectors': sectors})
    print('Partitioned. The old system still boots from its own entry. Next: stage')


def merge_groups(root, account):
    """Add the account to recorded groups the native image also has. Returns the ones it lacks."""
    etc, lib = root / 'etc/group', root / 'usr/lib/group'

    def names(path):
        return {line.split(':')[0]: line for line in path.read_text().splitlines() if line} if path.is_file() else {}
    present, shipped, missing = names(etc), names(lib), []
    for name, _ in account['groups']:
        if name not in present and name in shipped:
            # nss-altfiles groups need a local entry before they can take members.
            with etc.open('a') as stream:
                stream.write(shipped[name] + '\n')
            present[name] = shipped[name]
        if name in present:
            process('usermod', '--root', root, '--append', '--groups', name, account['name'])
        else:
            missing.append(name)
    return missing


def set_subordinate(root, account):
    for kind in ('subuid', 'subgid'):
        if account[kind]:
            path = root / 'etc' / kind
            kept = [line for line in path.read_text().splitlines()
                    if not line.startswith(account['name'] + ':')] if path.is_file() else []
            path.write_text('\n'.join([*kept, *account[kind]]) + '\n')


def retire_esp_entries(esp):
    for name in steps.esp_entries(esp)[0]:
        (esp / name).unlink()
    config = esp / 'loader/loader.conf'
    if config.is_file():
        config.write_text(''.join(line + '\n' for line in config.read_text().splitlines()
                                  if line.split()[:1] != ['default']))


def carry_over(args, identity):
    """Give the native root the same account, home, hostname and network identity."""
    root, account = PATHS.deployment, identity['account']
    steps.add_account(root, account['name'], account['uid'], account['gid'], group=account['group'],
                      comment=account['comment'], shell=account['shell'])
    missing = merge_groups(root, account)
    require('wheel' not in missing, 'The native image has no wheel group for the administrator account')
    if re.fullmatch(r'\$[0-9a-z]+\$.+', account['passwordHash']):
        process('chpasswd', '--root', root, '--encrypted', stdin=f'{account["name"]}:{account["passwordHash"]}\n'.encode())
    else:
        process('passwd', '--root', root, account['name'])
    set_subordinate(root, account)
    steps.add_home(root, identity['rootUuid'], identity['homeOptions'])
    process('tar', '--extract', '--acls', '--xattrs', '--numeric-owner', '--file', args.records / 'etc-apply.tar',
            '--directory', root / 'etc', timeout=300)
    (root / 'etc/hostname').write_text(identity['hostname'] + '\n')
    steps.restorecon(root, '/etc')
    return missing


def stage(args, identity):
    order = verify_disk(identity, args.records)
    require(gpt_state(DISK) == 'native'
            and run('blkid', '-s', 'TYPE', '-o', 'value', layout.partition(DISK, 9)) == 'vfat',
            'Run the partition phase first')
    installer, pins = verify_media(args.records, args.payload)
    secret = read_secret()
    esp = view_esp()
    try:
        archive = args.records / 'esp-before.tar'
        if not archive.exists():
            process('tar', '--create', '--file', archive, '--directory', esp, '.', timeout=600)
        entries, default = steps.esp_entries(esp)
    finally:
        process('umount', esp)
    require(args.retire_esp_entries or not (entries or default),
            f'The ESP holds loader entries {entries} and {default or "no default"}. The native systemd-boot\n'
            'would offer or prefer them. Pass --retire-esp-entries to remove them (saved in esp-before.tar).')
    confirm('stage', 'Create the root-native subvolume, install the native image into it, add EFI/finite\n'
                     'and make root-native the Btrfs default. The old root, /boot and EFI trees stay as they are.')
    _, sectors = shrunk_bytes()
    steps.open_checked(DISK, PATHS, secret, sectors)
    steps.mount(PATHS.device, PATHS.top, 'subvolid=5')
    default_before = run('btrfs', 'subvolume', 'get-default', PATHS.top)
    process('umount', PATHS.top)
    progress(args.records, btrfsDefaultBefore=default_before)
    protected, original = steps.stage(DISK, PATHS, pins, installer)
    live_esp = PATHS.target / 'efi'
    if args.retire_esp_entries:
        retire_esp_entries(live_esp)
    missing = carry_over(args, identity)
    steps.install_efi(PATHS)
    require(steps.efi_inventory(live_esp, protected) == original and (live_esp / 'EFI/finite/shimx64.efi').is_file(),
            'Original EFI files changed or the native shim is missing')
    require(steps.esp_entries(live_esp) == ([], []), 'The ESP still holds loader entries or a default selection')
    steps.set_default_root(PATHS)
    steps.release(PATHS)
    _, after = steps.boot_firmware()
    require(after == order, 'Staging changed BootOrder')
    progress(args.records, stage={'protectedEfi': protected, 'groupsNotInNativeImage': missing,
                                  'payload': pins['payloadDigest']})
    print('Staged. Review etc-review.tar by hand after the first boot.')
    if missing:
        print(f'Groups the native image lacks, not carried over: {missing}')
    print('Next: arm')


def arm(args, identity):
    order = verify_disk(identity, args.records)
    state = progress(args.records)
    require('stage' in state and gpt_state(DISK) == 'native', 'Run the stage phase first')
    esp = view_esp()
    try:
        require((esp / 'EFI/finite/shimx64.efi').is_file() and steps.esp_entries(esp) == ([], []),
                'The native shim is missing or the ESP holds other loader entries')
    finally:
        process('umount', esp)
    (args.records / 'firmware-before-arm.txt').write_text(run('efibootmgr', '-v') + '\n')
    confirm('arm', f'Create firmware entry "{LABEL}" outside BootOrder {order} and select it for the next boot only.')
    number = steps.create_entry(DISK, LABEL, 'shimx64.efi', order)
    steps.arm(number, order)
    (args.records / 'firmware-armed.txt').write_text(run('efibootmgr', '-v') + '\n')
    progress(args.records, arm={'entry': number, 'bootOrder': order})
    print(f'Armed Boot{number} once. Remove the rescue media, reboot, unlock with the first secret,\n'
          'then run this script with "accept" from the native desktop.')


def release(args, identity):
    for mountpoint in ('/var/tmp', ESP_VIEW):
        if Path(mountpoint).is_mount():
            process('umount', mountpoint)
    steps.release(PATHS)
    print('Released. Layout: ' + gpt_state(DISK))


def recover_efi(args, identity):
    verify_disk(identity, args.records)
    require(gpt_state(DISK) == 'native', 'No native layout to recover')
    secret = read_secret()
    _, sectors = shrunk_bytes()
    steps.open_checked(DISK, PATHS, secret, sectors)
    steps.mount(PATHS.device, PATHS.target, 'subvol=/' + steps.NATIVE_ROOT)
    steps.mount(layout.partition(DISK, 1), PATHS.target / 'efi')
    steps.mount(layout.partition(DISK, 9), PATHS.target / 'boot', 'ro')
    PATHS.deployment.mkdir(exist_ok=True)
    process('bootc', 'install', 'mount', '--sysroot', PATHS.target, '--latest', PATHS.deployment)
    state = PATHS.deployment / 'var/lib/finite/efi-updates'
    prepared = [path.parent.name for path in sorted(state.glob('*/journal.json'))
                if json.loads(path.read_text())['phase'] == 'prepared']
    require(len(prepared) <= 1, f'More than one prepared EFI journal: {prepared}')
    if prepared:
        process('python3', steps.UPDATER, '--esp', PATHS.target / 'efi', '--state', state, '--recover', prepared[0])
        require(json.loads((state / prepared[0] / 'journal.json').read_text())['phase'] == 'recovered',
                'The EFI journal was not resolved')
    steps.release(PATHS)
    print(f'Recovered journal {prepared[0]}.' if prepared else 'No prepared EFI journal; nothing to recover.')


def status(args, identity):
    print(json.dumps({'gpt': gpt_state(DISK), 'progress': progress(args.records)}, indent=2))


def accept(args, identity):
    """First native boot: the booted chain, root, shared data and firmware state."""
    preflight = runpy.run_path(str(Path(__file__).with_name('systemd-boot-preflight.py')))['inspect']()
    command_line = Path('/proc/cmdline').read_text().split()
    account, state = identity['account'], progress(args.records)
    deployment = json.loads(run('bootc', 'status', '--json'))['status']['booted']['composefs']
    firmware = run('efibootmgr', '-v').splitlines()
    current = next(row.split(': ', 1)[1] for row in firmware if row.startswith('BootCurrent: '))
    order = next(row.split(': ', 1)[1] for row in firmware if row.startswith('BootOrder: '))
    user = run('getent', 'passwd', account['name']).split(':')
    groups = set(run('id', '-nG', account['name']).split())
    missing = set(state.get('stage', {}).get('groupsNotInNativeImage', []))
    checks = {
        'systemd-boot from EFI/finite with no blockers':
            not preflight['blockers'] and preflight['loader_image'] == r'\EFI\finite\grubx64.efi',
        'sealed UKI, not an older loader entry':
            bool(preflight['stub']) and 'trial' not in (preflight['selected_entry'] or '')
            and not any(arg.startswith(('ostree=', 'root=', 'rootflags=', 'rd.luks.')) for arg in command_line),
        'kernel lockdown': any(level in preflight['kernel_lockdown'] for level in ('[integrity]', '[confidentiality]')),
        'composefs with enforced fs-verity':
            deployment['bootloader'] == 'systemd' and deployment['bootType'] == 'Uki'
            and deployment['missingVerityAllowed'] is False,
        'root is root-native': run('findmnt', '-no', 'FSROOT', '--mountpoint', '/sysroot') == '/root-native',
        '/boot is XBOOTLDR and /efi is the ESP':
            run('findmnt', '-no', 'FSTYPE', '--mountpoint', '/boot') == 'vfat'
            and run('findmnt', '-no', 'PARTUUID', '--mountpoint', '/efi') == ESP_PARTUUID,
        'shared home and /nix': run('findmnt', '-no', 'FSROOT', '--mountpoint', '/var/home') == '/home'
            and run('findmnt', '-no', 'FSROOT', '--mountpoint', '/nix') == '/home/nix',
        'Secure Boot and SELinux enforcing':
            run('mokutil', '--sb-state').splitlines()[0] == 'SecureBoot enabled' and run('getenforce') == 'Enforcing',
        'account IDs': user[2:4] == [str(account['uid']), str(account['gid'])],
        'account groups': {name for name, _ in account['groups']} - missing <= groups,
        'booted the native entry once': current == state.get('arm', {}).get('entry')
            and not any(row.startswith('BootNext: ') for row in firmware),
        'BootOrder unchanged': order == identity['bootOrder'],
    }
    if 'sample' in identity:
        sample = Path(identity['sample']['path'])
        owner = sample.stat()
        checks['sample document'] = (steps.sha256(sample) == identity['sample']['sha256']
                                     and f'{owner.st_uid}:{owner.st_gid}' == identity['sample']['owner'])
    for name, passed in checks.items():
        print(('ok    ' if passed else 'FAIL  ') + name)
    progress(args.records, accept={'checks': checks, 'cmdline': ' '.join(command_line), 'bootCurrent': current})
    require(all(checks.values()), 'The native boot did not pass acceptance; the old default is unchanged')
    print('\nPassed. Still to check by hand: login, network, graphics, suspend and resume, Home Manager.\n'
          'Reboot normally and confirm the old system still starts by default.')


PHASES = {'check': check, 'shrink': shrink, 'partition': partition, 'stage': stage, 'arm': arm,
          'release': release, 'recover-efi': recover_efi, 'status': status, 'accept': accept}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('phase', choices=PHASES)
    parser.add_argument('--records', type=Path, required=True,
                        help='private directory from capture-migration-identity.py, on the external volume')
    parser.add_argument('--payload', help='qualified production manifest digest (check and stage); '
                                          'defaults to payload-digest.txt in the records')
    parser.add_argument('--retire-esp-entries', action='store_true',
                        help='stage: remove older loader entries and the default selection from the ESP')
    args = parser.parse_args(argv)
    try:
        os.umask(0o077)
        args.records = args.records.resolve(strict=True)
        saved = args.records / 'payload-digest.txt'
        if args.payload is None and saved.is_file():
            args.payload = saved.read_text().strip()
        require(args.phase not in {'check', 'stage'} or re.fullmatch(r'sha256:[0-9a-f]{64}', args.payload or ''),
                'Save the qualified sha256: manifest digest as payload-digest.txt in the records, or pass --payload')
        identity = load_identity(args.records)
        if args.phase != 'accept':
            require(shutil.which('bootc') and shutil.which('cryptsetup'), 'Rescue tools are missing')
        PHASES[args.phase](args, identity)
        return 0
    except (KeyError, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        print(f'\nStopped: {error}', file=sys.stderr)
        if args.phase in {'shrink', 'partition', 'stage', 'recover-efi'}:
            print('Mounts or the mapping may still be open. Inspect, then run the release phase.\n'
                  'Recovery for each point of interruption is in the runbook.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
