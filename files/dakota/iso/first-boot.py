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


def foundation_input():
    receipt = json.loads(trusted(CONFIG / 'foundation.json').read_bytes())
    archive = trusted(SEED / 'foundation.export.gz')
    with archive.open('rb') as stream:
        if (not re.fullmatch(r'[0-9a-f]{40}', receipt['revision'])
                or not re.fullmatch(r'/nix/store/[0-9a-z]{32}-finite-dakota-home-tools', receipt['tools'])
                or hashlib.file_digest(stream, 'sha256').hexdigest() != receipt['archiveSha256']):
            raise ValueError('The Foundation tools differ from the ISO receipt')
    return receipt, archive


def same_link(path, target):
    if not path.is_symlink():
        path.symlink_to(target)
    elif os.readlink(path) != target:
        raise ValueError(f'Unexpected Nix root at {path}')


def session_directory(parent, name):
    path = parent / name
    if not os.path.lexists(path):
        path.mkdir()
        path.chmod(0o755)
    return trusted(path, directory=True)


def enable_sessions():
    # The live desktop must never see the installed profile, environment
    # or user services. Validate every destination
    # before enabling anything, accepting only our own links on a retry.
    etc = trusted(CONFIG.parent, directory=True)
    systemd = trusted(etc / 'systemd', directory=True)
    system = trusted(systemd / 'system', directory=True)
    if os.path.lexists(system / 'user@.service.d/50-finite-nix.conf'):
        raise ValueError('Unexpected user-manager override on a native installation')
    subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', 'nix.mount'], check=True)
    if not trusted(Path('/nix'), directory=True).samefile(trusted(Path('/var/home/nix'), directory=True)):
        raise ValueError('Native Nix mount differs from the provisioned store')
    users = session_directory(systemd, 'user')
    links = {}
    links[session_directory(etc, 'profile.d') / 'finite-nix.sh'] = '../finite-nix/finite-nix.sh'
    generators = session_directory(systemd, 'user-environment-generators')
    links[generators / '90-finite-nix'] = '../../finite-nix/90-finite-nix'
    for unit, target in (('finite-home-seed.service', 'default.target'),
                         ('finite-home-first-login.service', 'graphical-session.target')):
        links[users / unit] = '../../finite-nix/' + unit
        links[session_directory(users, target + '.wants') / unit] = '../' + unit
    # Stage the host service alongside the session links. Linking it only
    # after the verified import avoids an early socket dependency on a fresh
    # installation where the selected Nix provider has yet to create it.
    unit = 'nami-daemon.service'
    wants = session_directory(system, 'multi-user.target.wants')
    host_links = {system / unit: '../../finite-nix/' + unit, wants / unit: '../' + unit}
    for conflict in ('tmpfiles.d/nami.conf', 'tmpfiles.d/non-nixos-gpu.conf'):
        if os.path.lexists(etc / conflict):
            raise ValueError(f'Another graphics provider already owns the Nix driver links via {conflict}')
    for path, target in (links | host_links).items():
        trusted(CONFIG / path.name)
        if os.path.lexists(path) and (not path.is_symlink() or os.readlink(path) != target):
            raise ValueError(f'Unexpected desktop configuration at {path}')

    for path, target in host_links.items():
        same_link(path, target)
    subprocess.run(['/usr/bin/systemctl', 'daemon-reload'], check=True)
    subprocess.run(['/usr/bin/systemctl', 'start', unit], check=True)
    subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', unit], check=True)

    # The native store is already mounted. Do not change the root or
    # mount namespace of GDM, system services or the desktop manager.
    for path, target in links.items():
        same_link(path, target)


def install_foundation(control, receipt, archive, provider):
    # Only import the verified local ISO export. Retain daemon signature
    # checks and run all per-user configuration outside this root service.
    runtime = trusted(control / 'runtime').read_text().strip()
    package = {'determinate': 'determinate-nix', 'community': 'nix'}[provider]
    if not re.fullmatch(r'/nix/store/[0-9a-z]{32}-' + package + r'-[0-9]+\.[0-9]+\.[0-9]+', runtime):
        raise ValueError('Invalid installed Nix runtime')
    tools = receipt['tools']
    namespace = [STATE / 'bin/finite-nix', 'namespace']
    store = namespace + ['/usr/bin/env', 'NIX_REMOTE=local', runtime + '/bin/nix-store']
    with subprocess.Popen(['/usr/bin/gzip', '-dc', archive], stdout=subprocess.PIPE) as source:
        result = subprocess.run([*store, '--import'], stdin=source.stdout, stdout=subprocess.PIPE,
                                check=True, text=True)
        if source.wait() or tools not in result.stdout.splitlines():
            raise ValueError('Incomplete Foundation import')
    # Pin the entire closure in the shared store across daemon restarts and GC.
    roots = trusted(Path('/var/home/nix/var/nix/gcroots/finite-dakota-runtimes'), directory=True)
    same_link(roots / Path(tools).name, tools)
    paths = subprocess.check_output([*store, '--query', '--requisites', tools], text=True).splitlines()
    if tools not in paths:
        raise ValueError('Missing Foundation closure')
    subprocess.run([*store, '--verify-path', *paths], check=True)
    metadata = subprocess.check_output([*namespace, '/usr/bin/cat',
                                        tools + '/share/finite/foundation-source.json'])
    if json.loads(metadata)['rev'] != receipt['revision']:
        raise ValueError('Installed Foundation revision differs from the installer')
    same_link(STATE / 'home-tools', tools)
    same_link(STATE / 'runtime-bin', runtime + '/bin')
    for name in ('foundation', 'finite-configure', 'finite-home-update', 'nh'):
        same_link(STATE / 'bin' / name, '/etc/finite-nix/finite-home-command')

    enable_sessions()
    # Make the receipt readable even from the unmodified host root.
    with tempfile.TemporaryDirectory(dir=control) as staging:
        staged = Path(staging) / 'foundation.json'
        staged.write_bytes(metadata)
        staged.chmod(0o444)
        staged.replace(control / 'foundation.json')


def setup_webcam(kit, sysfs=Path('/sys')):
    # DMI alone also matches an unrelated Skylake laptop. Do not depend on
    # driver binding here, as the CVS bridge releases the RGB sensor.
    dmi = sysfs / 'class/dmi/id'
    acpi = sysfs / 'bus/acpi/devices'
    try:
        if (not (acpi / 'INTC10DE:00').is_dir() or not (acpi / 'OVTI02C1:00').is_dir()
                or (dmi / 'sys_vendor').read_text().strip() != 'Dell Inc.'
                or (dmi / 'product_name').read_text().strip() != 'XPS 13 9350'):
            return
        script = trusted(trusted(kit, directory=True) / 'install.sh')
        subprocess.run(['/usr/bin/bash', script, '--auto'], check=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Optional Finite webcam setup failed: {error}', flush=True)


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

    receipt, foundation = foundation_input()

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
        install_foundation(control, receipt, foundation, provider)
        setup_webcam(kit / 'xps9350-webcam')
    archive.unlink()
    foundation.unlink()
    print(f'Finite {provider} Nix is ready')


if __name__ == '__main__':
    provision()
