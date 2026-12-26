#!/usr/bin/python3 -I
"""Manage the client, daemon, library and companion as one Finite GNOME runtime."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import determinate_activate as transaction
import determinate_stable as stable

STATE = Path('/var/lib/finite-nix')
CONTROL = STATE / 'control'
STORE = Path('/nix')


def version(value):
    if not isinstance(value, str) or not stable.TAG.fullmatch('v' + value):
        raise ValueError('Invalid Determinate version')
    return tuple(map(int, value.split('.')))


def installed():
    info = transaction.parse_receipt((CONTROL / 'runtime.json').read_bytes())
    version(info['version'])
    runtime = info['runtime']
    if ((CONTROL / 'runtime').read_text().strip() != runtime
            or os.readlink(STATE / 'runtime-bin') != runtime + '/bin'):
        raise ValueError('The Finite installation does not match its active runtime receipt')
    return info


def verify_current(info):
    for name in ('runtime', 'runtime.json', 'determinate-nixd'):
        transaction._trusted(CONTROL / name)
    with (CONTROL / 'determinate-nixd').open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != info['companionSha256']:
            raise ValueError('The active Determinate companion differs from its receipt')
    subprocess.run(['/usr/bin/bash', '-euc', 'source "$1"; verify_runtime_files /nix/store "$2"',
                    'verify', HERE / 'provision-nix.sh', CONTROL / 'runtime.json'], check=True)


def build(work, release, current):
    # Use the provisioned daemon, configured signed caches and normal sandbox.
    # Keep the output rooted until the transaction installs its own GC root.
    output = work / 'result'
    cli = Path(current['runtime']) / 'bin/nix'
    subprocess.run([cli, 'build', '--impure', '--no-update-lock-file', '--no-write-lock-file',
                    '--out-link', output, '--file', HERE / 'determinate-runtime.nix', 'upgrade'],
                   env={**os.environ, 'FINITE_DETERMINATE_RELEASE': str(work / 'stable.json')}, check=True)
    manifest = output / 'determinate-nix.json'
    receipt = output / 'runtime.json'
    resolved = json.loads(manifest.read_bytes())
    candidate = json.loads(receipt.read_bytes())
    if (any(resolved[key] != release[key] for key in ('schema', 'architecture', 'version', 'determinateNixd'))
            or any(resolved['nativeBackport'][key] != value for key, value in release['nativeBackport'].items())
            or candidate['version'] != release['version']):
        raise ValueError('Built runtime differs from the selected stable release')
    subprocess.run(['/usr/bin/bash', '-euc',
                    'source "$1"; verify_runtime_receipt determinate "$2" "$3" "$4"; '
                    'verify_runtime_files /nix/store "$4"', 'verify', HERE / 'provision-nix.sh',
                    candidate['runtime'], manifest, receipt], check=True)
    # Check the actual executable before interrupting the running daemon.
    reported = subprocess.check_output([candidate['runtime'] + '/bin/nix', '--version'], text=True)
    if f"(Determinate Nix {release['version']})" not in reported:
        raise ValueError('Candidate CLI reports the wrong Determinate release')
    return receipt


def upgrade(current, check):
    active = current['version']
    target = stable.latest()
    if version(target) < version(active):
        raise ValueError(f'Stable {target} is older than installed {active}. Refusing a downgrade.')
    if target == active:
        print(f'Determinate Nix {active} is already the latest stable release.')
        return
    if check:
        print(f'Determinate Nix {active} installed. Stable {target} available.')
        return
    print(f'Preparing Determinate Nix {target} while {active} remains active.', flush=True)
    with tempfile.TemporaryDirectory(dir=STATE) as directory:
        work = Path(directory)
        release = stable.resolve(work)
        if release['version'] != target:
            raise ValueError('Stable changed while resolving the update. Retry the upgrade.')
        receipt = build(work, release, current)
        transaction.activate(receipt, work / 'determinate-nixd')
    print(f'Activated Determinate Nix {target}. Roll back with sudo determinate-nixd rollback.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='command', required=True)
    actions.add_parser('version', help='show the locally installed version')
    actions.add_parser('rollback', help='restore the previous Finite runtime')
    actions.add_parser('upgrade', help='install the latest stable runtime').add_argument(
        '--check', action='store_true', help='compare versions without installing')
    args = parser.parse_args()
    if args.command == 'version':
        print('Determinate Nix', installed()['version'])
        return
    if os.geteuid() != 0 or os.getegid() != 0:
        parser.error('use sudo for upgrade or rollback')
    os.umask(0o022)
    os.chdir('/')
    # Use the system CA bundle and only the HTTPS proxy settings allowed by sudo.
    proxy = {key: os.environ[key] for key in ('https_proxy', 'HTTPS_PROXY', 'no_proxy', 'NO_PROXY')
             if key in os.environ}
    os.environ.clear()
    os.environ.update(proxy)
    os.environ.update(HOME='/root', PATH='/usr/bin:/bin', LANG='C.UTF-8', NIX_REMOTE='daemon',
                      NIX_CONF_DIR=str(CONTROL / 'config'), NIX_USER_CONF_FILES='/dev/null')
    if (STORE.is_symlink() or Path('/var/home/nix').is_symlink() or not STORE.samefile('/var/home/nix')
            or (STORE / '.finite-provider').read_text().strip() != 'determinate'):
        raise ValueError('Requires the native Finite GNOME Determinate store')
    lock = transaction._trusted(STATE / '.provision.lock')
    fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == 'rollback':
            transaction.rollback()
            print('Restored Determinate Nix', installed()['version'])
        elif args.check:
            upgrade(installed(), True)
        elif transaction.recover():
            print('Restored the previous runtime after an interrupted upgrade. Re-run upgrade when ready.')
        else:
            current = installed()
            verify_current(current)
            upgrade(current, False)
    finally:
        os.close(fd)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit(f'Finite Determinate Nix: {error}')
