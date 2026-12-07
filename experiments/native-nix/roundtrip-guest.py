#!/usr/bin/env python3
"""Observe the two real daemons and persistent Nix state on a disposable guest."""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from serial_records import emit_record

HERE = Path(__file__).resolve().parent
USER = 'finite-nix-pilot'
UID = 2345
HOME = Path('/var/home') / USER
DEFAULT = Path('/nix/var/nix/profiles/default')
HOME_MANAGER = HOME / '.local/state/nix/profiles/home-manager'
GC_ROOT = Path('/nix/var/nix/gcroots/finite-roundtrip')
PROFILE = 'finite-native-fedora-nix-pilot'
PHASES = {'baseline': 'finite-native', 'pilot': PROFILE, 'restored': 'finite-native'}
POLICY = '/usr/lib/finite/fedora-nix-pilot'
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
STORE_PATH = re.compile(r'/nix/store/[a-z0-9]{32}-[^/]+')
MARKER = 'Finite native Nix provider round-trip fixture\n'


def capture(*command, timeout=120):
    return subprocess.check_output(command, text=True, timeout=timeout).strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def boot_status():
    return json.loads(capture('bootc', 'status', '--json'))['status']


def deployment_identity(deployment):
    return {'imageDigest': deployment['image']['imageDigest'], 'rootDigest': deployment['composefs']['verity']}


def running_uki_hash():
    guid = '4a67b082-0a4c-41cf-b6c7-440b29bb8c4f'
    variable = Path('/sys/firmware/efi/efivars') / ('StubImageIdentifier-' + guid)
    relative = variable.read_bytes()[4:].decode('utf-16-le').rstrip('\0').replace('\\', '/').lstrip('/')
    uki = (Path('/boot') / relative).resolve(strict=True)
    require(uki.is_relative_to('/boot/EFI/Linux') and uki.is_file(), 'Running UKI is outside XBOOTLDR')
    with uki.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def store_command(profile, binary, *arguments):
    path = Path('/usr/bin') if profile == PROFILE else DEFAULT / 'bin'
    environment = ['env', '-i', f'HOME={HOME}', 'PATH=/usr/bin:/usr/sbin', 'NIX_USER_CONF_FILES=']
    if profile == PROFILE:
        environment.append(f'NIX_CONF_DIR={POLICY}')
    return capture('runuser', '-u', USER, '--', *environment,
                   path / binary, '--store', 'daemon', *arguments)


def seed(profile):
    capture('useradd', '--create-home', '--home-dir', HOME, '--uid', str(UID), USER)
    HOME_MANAGER.parent.mkdir(parents=True)
    capture('chown', '-R', str(UID), HOME / '.local')
    # Exercise the real generation link and GC semantics with an inert profile.
    with tempfile.TemporaryDirectory(prefix='finite-home-manager-fixture-') as directory:
        generation = Path(directory) / 'home-manager-generation'
        generation.mkdir()
        (generation / 'marker').write_text(MARKER)
        os.chown(directory, UID, -1)
        path = store_command(profile, 'nix-store', '--add', generation)
        require(STORE_PATH.fullmatch(path), 'Fixture was not registered in the shared store')
    store_command(profile, 'nix-env', '--profile', HOME_MANAGER, '--set', path)
    GC_ROOT.symlink_to(path)


def provider(profile):
    if profile == PROFILE:
        capture('bash', HERE / 'probe.sh', USER)
        return 'fedora'
    store_command(profile, 'nix', '--extra-experimental-features', 'nix-command', 'store', 'ping')
    pid = capture('systemctl', 'show', '--value', '--property=MainPID', 'nix-daemon.service')
    require(re.fullmatch(r'[1-9][0-9]*', pid)
            and Path(f'/proc/{pid}/exe').resolve(strict=True) in {
                Path('/usr/bin/determinate-nixd').resolve(strict=True), (DEFAULT / 'bin/nix').resolve(strict=True)}
            and capture('systemctl', 'is-active', 'determinate-nixd.socket') == 'active',
            'The image did not activate the Determinate daemon')
    return 'determinate'


def persistence(profile):
    require(int(capture('id', '-u', USER)) == UID and Path('/nix/store').samefile('/var/home/nix/store'),
            'Fixture account or shared /nix changed')
    fixture = str(GC_ROOT.resolve(strict=True))
    require(STORE_PATH.fullmatch(fixture) and HOME_MANAGER.is_symlink()
            and str(HOME_MANAGER.resolve(strict=True)) == fixture and (Path(fixture) / 'marker').read_text() == MARKER,
            'The fixture GC root or Home Manager generation changed')
    schema = Path('/nix/var/nix/db/schema').read_text().strip()
    require(schema.isdecimal() and DEFAULT.is_symlink(), 'The shared database or default profile is missing')
    return {'databaseSchema': schema, 'defaultLink': os.readlink(DEFAULT),
            'defaultStorePath': str(DEFAULT.resolve(strict=True)), 'gcRoot': fixture,
            'homeManagerGeneration': os.readlink(HOME_MANAGER),
            'registeredNarHash': store_command(profile, 'nix-store', '--query', '--hash', fixture)}


def stage():
    media = Path('/dev/disk/by-id/virtio-FINITENIXROUNDTRIP').resolve(strict=True)
    require(stat.S_ISBLK(media.stat().st_mode) and capture('blockdev', '--getro', media) == '1',
            'Expected read-only VirtIO pilot input')
    with tempfile.TemporaryDirectory(prefix='finite-nix-roundtrip-', dir='/run') as directory:
        capture('mount', '-t', 'ext4', '-o', 'ro,noload,nodev,nosuid,noexec', media, directory)
        try:
            path = Path(directory)
            archive = path / 'pilot.oci.tar'
            expected = json.loads((path / 'pilot.json').read_bytes())
            with archive.open('rb') as stream:
                require(hashlib.file_digest(stream, 'sha256').hexdigest() == expected['archiveSha256'],
                        'Pilot archive differs from its verified bytes')
            capture('bootc', 'switch', '--transport', 'oci-archive', archive, timeout=1200)
            actual = deployment_identity(boot_status()['staged'])
            require(actual == {key: expected[key] for key in actual}, 'bootc staged a different pilot deployment')
            return actual
        finally:
            capture('umount', directory)


def signed_nar():
    # The downloaded-resume control can fail on an unpatched RPM. Collect
    # the exit status and still exercise the rollback before reporting failure.
    with tempfile.TemporaryDirectory(prefix='finite-nix-roundtrip-nar-') as isolated:
        os.chown(isolated, UID, -1)
        environment = ['env', '-i', f'HOME={isolated}', f'TMPDIR={isolated}', 'PATH=/usr/bin:/usr/sbin',
                       f'NIX_CONF_DIR={POLICY}', 'NIX_USER_CONF_FILES=']
        result = subprocess.run(['runuser', '-u', USER, '--', *environment,
                                 'timeout', '180', sys.executable, '-',
                                 '--runtime', '/usr', '--isolated-selftest', isolated],
                                input=(HERE / 'check-native-nix-nars.py').read_text(),
                                capture_output=True, text=True, timeout=190)
    if result.returncode:
        print(result.stderr[-4000:], file=sys.stderr, flush=True)
        return {'signedNarExit': result.returncode}
    return {'signedNarExit': 0, 'signedNar': json.loads(result.stdout)}


def first_login():
    # Start the real user unit in the headless guest. The injected initializer
    # exercises the service's Nix client and seeded profile without network.
    runtime = Path('/run/user') / str(UID)
    unit = 'finite-home-first-login.service'
    userctl = ['runuser', '-u', USER, '--', 'env', f'XDG_RUNTIME_DIR={runtime}',
               f'DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus', 'systemctl', '--user']
    try:
        capture('systemctl', 'start', f'user@{UID}.service', timeout=45)
        capture(*userctl, 'set-environment',
                f'FINITE_HOME_INIT_COMMAND={HERE / "first-login-fixture.sh"}',
                f'FINITE_PROVISIONED_PROFILE_PATH={HERE / "first-login-profile.json"}',
                'PATH=/nix/var/nix/profiles/default/bin:/usr/bin:/usr/sbin',
                'NIX_CONFIG=fixture-environment-must-be-removed')
        capture(*userctl, 'start', unit, timeout=150)
        result = json.loads((runtime / 'finite-first-login.json').read_bytes())
        return {'firstLoginExit': 0, 'firstLogin': result}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'Fedora first-login fixture failed: {error}', file=sys.stderr, flush=True)
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run([*userctl, '--no-pager', '--full', '--lines=15', 'status', unit], timeout=10, check=False)
        return {'firstLoginExit': 1}


def main():
    require(os.geteuid() == 0 and capture('systemd-detect-virt', '--vm') in {'kvm', 'qemu'},
            'The observer requires a disposable VM')
    serial = Path('/sys/class/dmi/id/product_serial').read_text().strip()
    phase = serial.removeprefix('finite-nix-roundtrip-')
    require(serial.startswith('finite-nix-roundtrip-') and phase in PHASES, 'Unexpected VM purpose')
    profile = Path('/usr/share/finite/build-profile').read_text().strip()
    require(profile == PHASES[phase], 'Unexpected Nix provider image')
    require(capture('mokutil', '--sb-state').splitlines()[0] == 'SecureBoot enabled'
            and capture('getenforce') == 'Enforcing', 'Secure Boot or enforcing SELinux is missing')
    target = Path('/dev/disk/by-id/virtio-FINITEQUALIFICATION').resolve(strict=True)
    actual = capture('findmnt', '-n', '-o', 'SOURCE', '--mountpoint', '/sysroot').split('[', 1)[0]
    parents = capture('lsblk', '-s', '-nrpo', 'NAME', actual).splitlines()
    require(target in map(Path, parents) and capture('blockdev', '--getsize64', target) == str(64 * 1024**3)
            and capture('lsblk', '-dnro', 'TYPE', actual) == 'crypt',
            'The running root is outside the encrypted fixture disk')
    status = boot_status()
    booted = status['booted']
    composefs = booted['composefs']
    identity = deployment_identity(booted)
    require(composefs['bootloader'] == 'systemd' and composefs['bootType'] == 'Uki'
            and composefs['missingVerityAllowed'] is False and DIGEST.fullmatch(identity['imageDigest'])
            and 'composefs.digest=v1-sha512-12:' + identity['rootDigest'] in Path('/proc/cmdline').read_text().split(),
            'Expected the exact UKI-sealed root with enforced composefs integrity')
    if phase == 'baseline':
        seed(profile)
    facts = {**identity, 'profile': profile, 'phase': phase, 'secureBoot': True, 'selinuxEnforcing': True,
             'encryptedRoot': True, 'strictVerity': True, 'provider': provider(profile),
             'store': persistence(profile), 'bootId': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
             'installedUkiSha256': running_uki_hash()}
    if phase == 'baseline':
        facts['transition'] = stage()
    elif phase == 'pilot':
        facts.update(signed_nar())
        facts.update(first_login())
        predecessor = deployment_identity(status['rollback'])
        capture('bootc', 'rollback')
        rollback = boot_status()
        require(rollback['rollbackQueued'] is True and deployment_identity(rollback['rollback']) == predecessor,
                'Rollback did not queue the exact preceding deployment')
        facts['transition'] = predecessor
    emit_record('FINITE_NIX_ROUNDTRIP', facts)
    capture('sync')
    capture('systemctl', '--no-block', 'poweroff')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'FINITE_NATIVE_FRESH_BOOT_FAILED pilot observer: {error}')
