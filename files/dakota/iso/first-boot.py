"""Provision once from the root-owned ISO payload, before the first login."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile


SEED = Path('/var/lib/finite-installer')
CONFIG = Path('/etc/finite-nix')
STATE = Path('/var/lib/finite-nix')


def trusted(path, *, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid or info.st_gid or info.st_mode & 0o022
            or (not directory and info.st_nlink != 1)):
        raise ValueError(f'Unsafe Finite Nix input {path}')
    return path


def provision():
    if os.geteuid() or os.getegid() or 'dakota.live' in Path('/proc/cmdline').read_text().split():
        raise PermissionError('Nix setup requires the installed system and root privileges')
    os.umask(0o077)
    for directory in (CONFIG, SEED.parent, SEED):
        trusted(directory, directory=True)
    archive = trusted(SEED / 'nix-provisioning.tar.gz')
    selection = trusted(SEED / 'provider').read_bytes()
    if selection not in (b'determinate\n', b'community\n'):
        raise ValueError('Invalid Nix provider selection')
    provider = selection.decode().rstrip()
    expected = trusted(CONFIG / 'payload.sha256').read_bytes()
    with archive.open('rb') as payload:
        if (not re.fullmatch(rb'[0-9a-f]{64}\n', expected)
                or hashlib.file_digest(payload, 'sha256').hexdigest().encode() + b'\n' != expected):
            raise ValueError('The Nix payload differs from the installer digest')

    # Extract only authenticated bytes, in a fresh private directory. Store
    # hardlinks and modes must survive, but the CI builder's uid must not.
    with tempfile.TemporaryDirectory(dir=SEED) as scratch:
        kit = Path(scratch) / 'nix-provisioning'
        subprocess.run(['/usr/bin/tar', '--extract', '--gzip', '--same-permissions', '--no-same-owner',
                        '--file', archive, '--directory', scratch], check=True)
        script = trusted(kit / 'provision-nix.sh')
        subprocess.run(['/usr/bin/bash', script, kit, '--provider', provider], check=True)
        control = trusted(STATE / 'control', directory=True)
        trusted(control / 'ready')
        if json.loads(trusted(control / 'runtime.json').read_bytes())['provider'] != provider:
            raise ValueError('The running Nix provider differs from the selection')
        # Keep the verifier and optional hardware helpers, not a second copy
        # of the store. Never replace the payload on a failed first boot.
        shutil.copytree(kit / 'xps9350-webcam', STATE / 'xps9350-webcam', dirs_exist_ok=True)
        for name, data in [('provision-nix.sh', script.read_bytes()), ('payload.sha256', expected)]:
            staged = Path(scratch) / name
            staged.write_bytes(data)
            staged.chmod(0o400)
            staged.replace(control / name)
    archive.unlink()
    print(f'Finite {provider} Nix is ready')


if __name__ == '__main__':
    provision()
