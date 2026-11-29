#!/usr/bin/env python3
"""Record what the native migration must carry over. Read-only on this system.

Run as root on the legacy OSTree installation, booted through its normal
GRUB path. Writes a new private directory holding `identity.json` and two
archives of `/etc`. The directory contains the password hash, network secrets
and SSH host keys: keep it on the encrypted external recovery volume.
"""
import argparse
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys

DISK = '/dev/nvme0n1'
# Applied to the native root by `migrate-native.py stage`.
APPLY = ('hostname', 'localtime', 'NetworkManager/system-connections', 'wireguard')
APPLY_GLOBS = ('ssh/ssh_host_*',)
# Saved for manual review; a new image may already cover or conflict with these.
REVIEW = ('fstab', 'crypttab', 'sudoers.d', 'udev/rules.d', 'modprobe.d', 'sysctl.d', 'cups/printers.conf',
          'nix', 'containers', 'libvirt', 'subuid', 'subgid', 'vconsole.conf', 'locale.conf')
ROOTFLAGS = {'rootflags=subvol=root', 'rootflags=subvol=/root'}


def run(*args):
    return subprocess.check_output(args, text=True, timeout=120).strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def legacy_root(command_line):
    """The root arguments of the legacy boot, which rollback depends on."""
    require(any(arg.startswith('ostree=') for arg in command_line) and 'finite.boot-trial=1' not in command_line,
            'Boot the legacy installation through its normal GRUB entry, not the systemd-boot trial')
    roots = [arg.removeprefix('root=UUID=') for arg in command_line if arg.startswith('root=UUID=')]
    flags = [arg for arg in command_line if arg.startswith('rootflags=')]
    require(len(roots) == 1, 'Expected one root=UUID= argument')
    require(len(flags) == 1 and flags[0] in ROOTFLAGS,
            'The legacy entry must select the old root explicitly with rootflags=subvol=root; '
            'add it with rpm-ostree kargs and reboot before migrating')
    return roots[0], flags[0]


def firmware(lines):
    order = [line.split(': ', 1)[1] for line in lines if line.startswith('BootOrder: ')]
    current = [line.split(': ', 1)[1] for line in lines if line.startswith('BootCurrent: ')]
    require(len(order) == 1 and len(current) == 1, 'Could not read BootOrder and BootCurrent')
    require(not any(line.startswith('BootNext: ') for line in lines), 'A BootNext selection is pending')
    return order[0], current[0]


def subordinate(path, name):
    return [line for line in Path(path).read_text().splitlines() if line.startswith(name + ':')] \
        if Path(path).is_file() else []


def home_options(fstab, uuid):
    """Mount options to keep for the shared home, without its subvolume or timeouts."""
    for line in fstab.splitlines():
        fields = line.split()
        if len(fields) > 3 and fields[0] == 'UUID=' + uuid and fields[1] in {'/home', '/var/home'}:
            return ','.join(option for option in fields[3].split(',')
                            if not option.startswith(('subvol', 'x-systemd.')) and option != 'defaults')
    raise ValueError('The legacy fstab has no home entry on the root filesystem')


def top_level_subvolumes(listing):
    return sorted(line.rsplit(' path ', 1)[1] for line in listing.splitlines() if ' top level 5 ' in line)


def disk_by_id(directory=Path('/dev/disk/by-id')):
    names = sorted(link.name for link in directory.glob('nvme-*')
                   if not re.search(r'-part\d+$', link.name) and not link.name.startswith('nvme-eui.')
                   and str(link.resolve()) == DISK)
    require(names, 'No stable NVMe by-id name for ' + DISK)
    return str(directory / names[0])


def account(name, shadow_text):
    user = pwd.getpwnam(name)
    hashes = [line.split(':')[1] for line in shadow_text.splitlines() if line.startswith(name + ':')]
    require(len(hashes) == 1 and user.pw_uid >= 1000, 'Expected one regular account with a shadow entry')
    return {
        'name': name, 'uid': user.pw_uid, 'gid': user.pw_gid, 'group': grp.getgrgid(user.pw_gid).gr_name,
        'comment': user.pw_gecos, 'shell': user.pw_shell, 'home': user.pw_dir, 'passwordHash': hashes[0],
        'groups': sorted([group.gr_name, group.gr_gid] for group in grp.getgrall() if name in group.gr_mem),
        'subuid': subordinate('/etc/subuid', name), 'subgid': subordinate('/etc/subgid', name),
    }


def archive(output, names):
    present = [name for name in names if (Path('/etc') / name).exists() or (Path('/etc') / name).is_symlink()]
    subprocess.run(['tar', '--create', '--acls', '--xattrs', '--numeric-owner', '--file', output,
                    '--directory', '/etc', '--files-from', '/dev/null', '--', *present], check=True, timeout=300)
    return present


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', type=Path, required=True, help='new private directory on the external volume')
    parser.add_argument('--user', default=os.environ.get('SUDO_USER'), help='account to carry over')
    parser.add_argument('--sample', type=Path, help='a document whose hash and owner the native boot must match')
    args = parser.parse_args()
    try:
        require(os.geteuid() == 0 and args.user, 'Run with sudo from the account to carry over')
        require(Path('/run/ostree-booted').exists(), 'This is not the legacy OSTree installation')
        root_uuid, rootflags = legacy_root(Path('/proc/cmdline').read_text().split())
        tokens = sorted({token['type'] for token in json.loads(run(
            'cryptsetup', 'luksDump', '--dump-json-metadata', DISK + 'p8')).get('tokens', {}).values()})
        require(set(tokens) <= {'systemd-recovery'},
                f'The LUKS header holds {tokens} tokens; wipe the FIDO2 slot and reboot before capturing')
        order, current = firmware(run('efibootmgr', '-v').splitlines())
        require(run('findmnt', '-no', 'FSROOT', '--mountpoint', '/sysroot') == '/root'
                and run('findmnt', '-no', 'FSROOT', '--mountpoint', '/var/home') == '/home'
                and run('findmnt', '-no', 'FSROOT', '--mountpoint', '/nix') == '/home/nix',
                'Expected Btrfs /root at /sysroot, /home at /var/home and /nix inside the home subvolume')
        identity = {
            'schema': 1,
            'account': account(args.user, Path('/etc/shadow').read_text()),
            'hostname': Path('/etc/hostname').read_text().strip(),
            'bootOrder': order, 'bootCurrent': current,
            'rootUuid': root_uuid, 'rootflags': rootflags,
            'homeOptions': home_options(Path('/etc/fstab').read_text(), root_uuid),
            'diskById': disk_by_id(),
            # Everything outside root and home stays with the old system.
            'subvolumes': top_level_subvolumes(run('btrfs', 'subvolume', 'list', '/sysroot')),
            'luksTokens': tokens,
            'sbat': run('mokutil', '--list-sbat-revocations').splitlines(),
        }
        if args.sample:
            status = args.sample.stat()
            with args.sample.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            identity['sample'] = {'path': str(args.sample.resolve()), 'sha256': digest,
                                  'owner': f'{status.st_uid}:{status.st_gid}'}
        os.umask(0o077)
        args.output.mkdir(mode=0o700)
        etc = Path('/etc')
        apply = [*APPLY, *(str(path.relative_to(etc)) for pattern in APPLY_GLOBS for path in sorted(etc.glob(pattern)))]
        identity['etcApplied'] = archive(args.output / 'etc-apply.tar', apply)
        identity['etcForReview'] = archive(args.output / 'etc-review.tar', REVIEW)
        (args.output / 'identity.json').write_text(json.dumps(identity, indent=2) + '\n')
        shown = dict(identity, account=dict(identity['account'], passwordHash='<recorded>'))
        print(json.dumps(shown, indent=2))
        extra = [name for name in identity['subvolumes'] if name not in {'root', 'home'}]
        if extra:
            print(f'\nSubvolumes {extra} stay with the old system. State in them (system Flatpaks, containers,\n'
                  'VPN and device pairings under /var) is not carried into the native root.', file=sys.stderr)
        return 0
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'Capture stopped: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
