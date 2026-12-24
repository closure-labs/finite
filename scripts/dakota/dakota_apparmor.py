"""Restore the matching AppArmor policy package omitted with Dakota's Snap dependency."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys

SOURCE = Path(__file__).resolve().parents[2] / 'files/dakota/apparmor/profiles-4.1.8.json'
SHA256 = 'b277359bc33e7c19e56f1b9d81d976d78cefddda23df21124c67806001e71ead'
PREFIX = 'etc/apparmor.d/'
SNAP = ('usr/lib/snapd', 'usr/bin/snap', 'usr/lib/tmpfiles.d/snapd.conf',
        'etc/apparmor.d/usr.lib.snapd.snap-confine')


def needs_profiles(version):
    # The first cutover rolls back to a deployment that still ships Snap.
    if not re.fullmatch(r'[0-9]{8}', version):
        raise ValueError('Expected a reviewed Dakota OS version')
    return version >= '20261222'


def profiles():
    """Read only the reviewed text files, never extract a vendor tar on the host."""
    if SOURCE.parent.is_symlink() or SOURCE.is_symlink() or not SOURCE.is_file():
        raise ValueError('Expected a regular AppArmor package')
    raw = SOURCE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError('Unexpected AppArmor policy package')
    result = {}
    for name, text in json.loads(raw).items():
        if not all(re.fullmatch(r'[A-Za-z0-9_+][A-Za-z0-9_.+-]*', part) for part in name.split('/')):
            raise ValueError('Invalid AppArmor policy path')
        result[PREFIX + name] = text.encode()
    return result


def verifier(script):
    """Specialize the exact Foundation export for a deployment built without Snap."""
    # Keep all kernel, selector, service, mode and profile checks. A missing
    # runtime file must never turn a Snap-enabled build into a Snap-free one.
    expected = '\nprofiles=(ping /usr/lib/snapd/snap-confine)\n'
    if script.count(expected) != 1:
        raise ValueError('Review the changed Foundation AppArmor verifier')
    return script.replace(expected, '''
profiles=(ping)
for snap in /usr/lib/snapd /usr/bin/snap /usr/lib/tmpfiles.d/snapd.conf; do
  if [[ -e $root$snap || -L $root$snap ]]; then
    echo 'Unexpected Snap installation on a Snap-free deployment.' >&2
    exit 1
  fi
done
''')


def check_vendor(root):
    """Stop the updater if the vendor reintroduces Snap or supplies competing policy."""
    for name in (*SNAP, *profiles()):
        path = root / name
        if path.parent.resolve() != path.parent or os.path.lexists(path):
            raise ValueError('Review changed Dakota AppArmor inputs at ' + name)


def check_root(root):
    """Verify the merged deployment, including the original enabled loader."""
    unit = 'usr/lib/systemd/system/apparmor.service'
    link = root / 'etc/systemd/system/multi-user.target.wants/apparmor.service'
    if (link.parent.resolve() != link.parent or not link.is_symlink() or link.readlink() != Path('/' + unit)
            or (root / unit).resolve() != root / unit or not (root / unit).is_file()
            or any(os.path.lexists(root / name) for name in SNAP)):
        raise ValueError('Unexpected Dakota AppArmor loader or Snap installation')
    for name, data in profiles().items():
        path = root / name
        if (path.resolve() != path or not path.is_file() or path.stat().st_mode & 0o777 != 0o644
                or path.read_bytes() != data):
            raise ValueError('Changed Dakota AppArmor policy at ' + name)


def stage(destination):
    destination.mkdir(mode=0o755)
    for name, data in profiles().items():
        path = destination / name
        path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        with path.open('xb') as stream:
            stream.write(data)
        path.chmod(0o644)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Expected a new UKI policy staging directory')
    stage(Path(sys.argv[1]))
