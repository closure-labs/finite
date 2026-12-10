#!/usr/bin/python3
"""Prove Kiri and Docker can run together in the disposable Dakota guest."""

from functools import partial
import grp
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import time


KIRI_UNIT = 'kiri.service'
DOCKER_UNIT = 'docker.service'
KIRI_SOCKET = Path('/run/kiri/docker.sock')
DOCKER_SOCKET = Path('/run/docker.sock')
HOST_PATH = '/usr/sbin:/usr/bin:/sbin:/bin'
VERSION = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][\w.+-]+)?')
CONTAINER_ID = re.compile(r'[0-9a-f]{64}')


def run(*command, timeout=45, env=None, check=True):
    return subprocess.run(command, text=True, capture_output=True, timeout=timeout, env=env, check=check)


def capture(*command, timeout=45, env=None):
    return run(*command, timeout=timeout, env=env).stdout.strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def property_value(unit, name):
    return capture('systemctl', 'show', '--property', name, '--value', unit)


def require_dormant():
    require(property_value(KIRI_UNIT, 'UnitFileState') == 'disabled'
            and property_value(KIRI_UNIT, 'ActiveState') == 'inactive'
            and not os.path.lexists(KIRI_SOCKET), 'Kiri service or its socket is enabled by default or after cleanup')


def socket_identity(path, gid):
    info = path.lstat()
    require((info.st_mode, info.st_uid, info.st_gid) == (stat.S_IFSOCK | 0o660, 0, gid),
            f'Unexpected socket type, permissions or ownership: {path}')
    return info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid


def curl(socket, path, *options):
    return ('curl', '--disable', '--silent', '--show-error', '--max-time', '3', '--noproxy', '*',
            '--unix-socket', str(socket), *options, f'http://localhost{path}')


def wait_version(socket):
    command = curl(socket, '/version', '--fail')
    deadline = time.monotonic() + 35
    stderr = ''
    while time.monotonic() < deadline:
        result = run(*command, timeout=5, check=False)
        if result.returncode == 0:
            return json.loads(result.stdout)
        stderr = result.stderr.strip()
        time.sleep(1)
    raise ValueError(f'{socket} did not answer the engine version API: {stderr}')


def check_kiri(gid):
    api = wait_version(KIRI_SOCKET)
    socket_identity(KIRI_SOCKET, gid)
    require(api.get('Platform', {}).get('Name') == 'Kiri', 'The Kiri socket is bound to the wrong engine')
    version = api.get('KiriVersion', '')
    require(VERSION.fullmatch(version) and capture('/usr/bin/kiri', '--version') == f'kiri {version}',
            'The named Kiri socket did not report the installed Kiri version')
    return version


def check_docker(bin_dir, data_root):
    api = wait_version(DOCKER_SOCKET)
    version = api.get('Version', '')
    reported = capture(str(bin_dir / 'dockerd'), '--version')
    require(api.get('Platform', {}).get('Name', '').startswith('Docker Engine') and 'KiriVersion' not in api
            and VERSION.fullmatch(version) and reported.startswith(f'Docker version {version},'),
            'The standard Docker socket did not report the pinned Docker engine')
    info = json.loads(capture(*curl(DOCKER_SOCKET, '/info', '--fail')))
    require(info.get('DockerRootDir') == str(data_root), 'The standard Docker socket points to unexpected state')
    process = property_value(DOCKER_UNIT, 'MainPID')
    require(re.fullmatch(r'[1-9][0-9]*', process), 'Docker system unit has no daemon PID')
    process_path = Path('/proc') / process
    uid = next(line for line in (process_path / 'status').read_text().splitlines() if line.startswith('Uid:'))
    require(uid.split()[1:] == ['0'] * 4 and (process_path / 'exe').resolve() == bin_dir / 'dockerd',
            'Docker engine process was not the pinned rootful dockerd')
    return version


def fixture_container(client, rootfs, name):
    image = client('import', '--platform', 'linux/amd64', str(rootfs), f'localhost/{name}:fixture')
    require(re.fullmatch(r'sha256:[0-9a-f]{64}', image), f'Unexpected imported fixture identity from {name}')
    container = client('run', '--detach', '--pull=never', '--network=bridge', '--name', name, '--read-only',
                       '--user=65534:65534', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                       image, '/bin/busybox', 'sleep', '180')
    require(CONTAINER_ID.fullmatch(container), f'Unexpected container identity from {name}')
    return container


def check_container(client, socket, other_socket, container, marker):
    info = json.loads(capture(*curl(socket, f'/containers/{container}/json', '--fail')))
    address = info.get('NetworkSettings', {}).get('Networks', {}).get('bridge', {}).get('IPAddress')
    require(info.get('Id') == container and info.get('State', {}).get('Running') is True and address,
            f'{socket} did not report a running container on its default bridge')
    require(capture(*curl(other_socket, f'/containers/{container}/json', '--output', '/dev/null',
                          '--write-out', '%{http_code}')) == '404',
            f'{other_socket} unexpectedly owns {socket} container {container}')
    require(client('exec', container, '/bin/busybox', 'sh', '-c',
                   'printf "%s:%s\n" "$1" "$(/bin/busybox id -u)"', 'proof', marker) == f'{marker}:65534',
            f'Did not execute as the fixture user on {socket}')
    return ipaddress.ip_address(address)


def check_bridge(client, address):
    config = json.loads(client('network', 'inspect', '--format', '{{json .IPAM.Config}}', 'bridge'))
    networks = [ipaddress.ip_network(row['Subnet']) for row in config if row.get('Subnet')]
    matches = [network for network in networks if address in network]
    require(len(matches) == 1, f'Container address {address} does not match a unique default bridge subnet')
    return matches[0]


def cleanup_fixtures(client, engines):
    failed = sys.exc_info()[0] is not None
    failures = []
    for name, socket, _ in reversed(engines):
        fixture = f'finite-kiri-qa-{name}'
        for args in (('container', 'rm', '--force', fixture), ('image', 'rm', f'localhost/{fixture}:fixture')):
            try:
                client(socket, *args)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                failures.append(f'{socket}: {error.stderr or error}')
    if failures:
        message = 'Fixture cleanup failed: ' + '\n'.join(failures)
        if not failed:
            raise ValueError(message)
        print(message, file=sys.stderr)


def exercise_engines(bin_dir, rootfs, work, docker_version, kiri_version):
    config = work / 'client'
    config.mkdir()
    env = {'HOME': str(work), 'PATH': HOST_PATH, 'LANG': 'C'}

    def client(socket, *args):
        return capture(str(bin_dir / 'docker'), '--config', str(config), '--host', f'unix://{socket}',
                       *args, timeout=55, env=env)

    engines = [('docker', DOCKER_SOCKET, KIRI_SOCKET), ('kiri', KIRI_SOCKET, DOCKER_SOCKET)]
    containers = {}
    networks = {}
    attempted = []
    try:
        for engine in engines:
            name, socket, _ = engine
            attempted.append(engine)
            containers[name] = fixture_container(partial(client, socket), rootfs, f'finite-kiri-qa-{name}')
        require(containers['docker'] != containers['kiri'], 'Both sockets reported the same container identity')
        for name, socket, other in engines:
            current_client = partial(client, socket)
            address = check_container(current_client, socket, other, containers[name], f'finite-{name}')
            networks[name] = check_bridge(current_client, address)
        require(not networks['docker'].overlaps(networks['kiri']), 'Kiri and Docker default bridge subnets overlap')
    finally:
        cleanup_fixtures(client, attempted)
    versions = {'docker': docker_version, 'kiri': kiri_version}
    return {name: {'socket': str(socket), 'version': versions[name], 'containerId': containers[name],
                   'bridgeSubnet': str(networks[name])} for name, socket, _ in engines}


def stop(unit):
    # Preserve an earlier exception while still attempting both daemon stops.
    failed = sys.exc_info()[0] is not None
    try:
        capture('systemctl', 'stop', unit)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        if not failed:
            raise
        print(f'Failed to stop {unit}: {error.stderr or error}', file=sys.stderr)


def probe(bin_dir, rootfs):
    require(os.geteuid() == 0 and capture('systemd-detect-virt', '--vm') in {'kvm', 'qemu'}
            and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'Finite Dakota Qualification'
            and Path('/sys/class/dmi/id/product_serial').read_text().strip() == 'finite-dakota-baseline'
            and 'finite.dakota.qualify=1' in Path('/proc/cmdline').read_text().split(),
            'Kiri coexistence requires the disposable baseline Dakota VM')
    require(Path('/sys/fs/cgroup/cgroup.controllers').is_file(), 'The Dakota guest has no cgroup v2 controllers')
    binaries = ('docker', 'dockerd', 'runc', 'containerd', 'containerd-shim-runc-v2')
    require(rootfs.is_file() and all(os.access(bin_dir / tool, os.X_OK) for tool in binaries),
            'The staged Docker binaries or rootfs tar are missing')
    group = grp.getgrnam('kiri')
    require(not group.gr_mem and all(user.pw_gid != group.gr_gid for user in pwd.getpwall()),
            'An account already has root-equivalent Kiri group access')
    require(not property_value(KIRI_UNIT, 'ExecStartPost') and not property_value(KIRI_UNIT, 'ExecStopPost'),
            'Kiri has a global Docker socket hook')
    require_dormant()
    require(property_value(DOCKER_UNIT, 'LoadState') == 'not-found' and not os.path.lexists(DOCKER_SOCKET),
            'A Docker unit or global Docker socket already exists before the test')
    try:
        capture('systemctl', 'start', KIRI_UNIT)
        kiri_version = check_kiri(group.gr_gid)
        require(not os.path.lexists(DOCKER_SOCKET), 'Starting Kiri alone claimed the standard Docker socket')
    finally:
        stop(KIRI_UNIT)
    require_dormant()
    require(not os.path.lexists(DOCKER_SOCKET), 'Stopping Kiri alone touched the standard Docker socket')

    with tempfile.TemporaryDirectory(prefix='kq.', dir='/run') as temporary, \
            tempfile.TemporaryDirectory(prefix='finite-dakota-docker.', dir='/var/tmp') as data:
        work = Path(temporary)
        data_root = Path(data)
        daemon_config = work / 'daemon.json'
        daemon_config.write_text('{}\n', encoding='utf-8')
        # Chairlift enables forwarding before starting Docker's nftables backend.
        forwarding = 'net.ipv4.ip_forward'
        previous_forwarding = capture('sysctl', '-n', forwarding)
        require(previous_forwarding in {'0', '1'}, 'Unexpected initial IPv4 forwarding state')
        capture('sysctl', '-w', f'{forwarding}=1')
        try:
            capture('systemd-run', '--quiet', '--unit', DOCKER_UNIT, '--property=Type=exec',
                    '--property=Delegate=yes', '--property=RuntimeMaxSec=360s', '--property=TimeoutStopSec=30s', '--collect',
                    f'--setenv=PATH={bin_dir}:{HOST_PATH}', '--', str(bin_dir / 'dockerd'),
                    '--config-file', str(daemon_config), '--host', f'unix://{DOCKER_SOCKET}', '--group', 'root',
                    '--data-root', str(data_root), '--exec-root', str(work / 'exec'),
                    '--pidfile', str(work / 'dockerd.pid'), '--firewall-backend=nftables')
            docker_version = check_docker(bin_dir, data_root)
            docker_socket = socket_identity(DOCKER_SOCKET, 0)
            try:
                capture('systemctl', 'start', KIRI_UNIT)
                require(check_kiri(group.gr_gid) == kiri_version, 'Kiri version changed on the second start')
                require(socket_identity(DOCKER_SOCKET, 0) == docker_socket
                        and check_docker(bin_dir, data_root) == docker_version
                        and socket_identity(KIRI_SOCKET, group.gr_gid) != docker_socket,
                        'Starting Kiri replaced or changed the existing Docker socket')
                evidence = exercise_engines(bin_dir, rootfs, work, docker_version, kiri_version)
            finally:
                stop(KIRI_UNIT)
            require_dormant()
            require(socket_identity(DOCKER_SOCKET, 0) == docker_socket
                    and check_docker(bin_dir, data_root) == docker_version,
                    'Stopping Kiri replaced or changed the existing Docker socket')
        finally:
            try:
                stop(DOCKER_UNIT)
            finally:
                capture('sysctl', '-w', f'{forwarding}={previous_forwarding}')
    require(not os.path.lexists(DOCKER_SOCKET), 'Qualification Docker left the global socket behind')
    return {'schema': 1, 'disabledByDefault': True, 'kiriOnlyLeavesDockerSocketAbsent': True,
            'separateSockets': True, 'defaultBridgeNetworks': True, 'serviceStopped': True, **evidence}


def main():
    if len(sys.argv) != 3:
        raise SystemExit('Usage: qualify-kiri.py DOCKER_BIN_DIR ROOTFS_TAR')
    try:
        bin_dir, rootfs = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
        print(json.dumps(probe(bin_dir, rootfs)))
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError) as error:
        print(f'Dakota Kiri qualification failed: {error}', file=sys.stderr)
        if getattr(error, 'stderr', None):
            print(error.stderr, file=sys.stderr)
        try:
            lsm = Path('/sys/kernel/security/lsm').read_text().strip()
            print(f'Active Linux security modules: {lsm}', file=sys.stderr)
        except OSError as diagnostic_error:
            print(f'Could not read the active Linux security modules: {diagnostic_error}', file=sys.stderr)
        try:
            subprocess.run(['journalctl', '-b', '--no-pager', '-n', '120', '-u', KIRI_UNIT, '-u', DOCKER_UNIT],
                           stdout=sys.stderr, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired) as diagnostic_error:
            print(f'Could not collect Kiri and Docker journals: {diagnostic_error}', file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
