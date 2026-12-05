"""Check the opt-in Kiri engine inside the disposable native DX guest."""
import grp
import hashlib
import json
from pathlib import Path
import pwd
import re
import stat
import subprocess
import tarfile
import tempfile
import time

PROFILE = 'finite-native-dev'
SERIAL = 'finite-native-kiri-smoke'
SERVICE = 'kiri.service'
ENGINE = Path('/usr/bin/kiri')
SOCKET = Path('/run/kiri/docker.sock')
GLOBAL_SOCKET = Path('/run/docker.sock')
IMAGE_ID = re.compile(r'sha256:[0-9a-f]{64}')
PACKAGE = re.compile(r'kiri-lite-[0-9][a-zA-Z0-9._+~^-]*\.x86_64')


def capture(*args, stdin=None):
    return subprocess.check_output(args, text=True, stdin=stdin, timeout=90).strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def service_property(name):
    return capture('systemctl', 'show', '--property', name, '--value', SERVICE)


def verify_dormant():
    require(service_property('UnitFileState') == 'disabled' and service_property('ActiveState') == 'inactive'
            and not SOCKET.exists() and not SOCKET.is_symlink(), 'Kiri started or was enabled by default')


def named_api():
    deadline = time.monotonic() + 30
    curl = ('curl', '--fail', '--silent', '--max-time', '2', '--noproxy', '*',
            '--unix-socket', SOCKET, 'http://localhost/version')
    while time.monotonic() < deadline:
        result = subprocess.run(curl, text=True, capture_output=True, timeout=5)
        if result.returncode == 0:
            return json.loads(result.stdout)
        time.sleep(1)
    raise ValueError('Kiri did not answer on its named socket')


def offline_container():
    # The only rootfs input is the static CLI from the image's signed RPM.
    # Import it by stdin and run the returned immutable image ID.
    with tempfile.TemporaryDirectory(prefix='finite-kiri-smoke.', dir='/run') as temporary:
        root = Path(temporary)
        archive = root / 'rootfs.tar'
        config = root / 'docker'
        config.mkdir()
        with tarfile.open(archive, 'w') as layer:
            layer.add(ENGINE, arcname='kiri', recursive=False)
        docker = ('/usr/bin/docker', '--config', config, '--host', 'unix://' + str(SOCKET))
        with archive.open('rb') as stream:
            image = capture(*docker, 'import', '--platform', 'linux/amd64', '-',
                            'localhost/finite-kiri-smoke:fixture', stdin=stream)
        require(IMAGE_ID.fullmatch(image), 'Unexpected offline Kiri image identity')
        version = capture(*docker, 'run', '--rm', '--pull=never', '--network=none', '--read-only',
                          '--user=65534:65534', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                          image, '/kiri', '--version')
        require(version == capture(ENGINE, '--version'), 'Offline container CLI differs from the installed Kiri CLI')
        with ENGINE.open('rb') as stream:
            return image, hashlib.file_digest(stream, 'sha256').hexdigest()


def probe():
    require(capture('systemd-detect-virt', '--vm') in {'kvm', 'qemu'}
            and Path('/sys/class/dmi/id/product_serial').read_text().strip() == SERIAL
            and Path('/usr/share/finite/build-profile').read_text().strip() == PROFILE
            and capture('getenforce') == 'Enforcing', 'Kiri smoke requires the enforcing disposable native DX guest')
    package_format = '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}'
    package = capture('rpm', '-q', '--qf', package_format, 'kiri-lite')
    require(PACKAGE.fullmatch(package)
            and all(capture('rpm', '-qf', '--qf', package_format, path) == package for path in
                    (ENGINE, '/usr/lib/systemd/system/kiri.service')),
            'The installed Kiri engine or service does not belong to Kiri Lite')
    require(capture('rpm', '-qf', '--qf', '%{NAME}', '/usr/bin/podman') == 'podman'
            and not Path('/usr/share/polkit-1/actions/dev.kiri.host-access.policy').exists(),
            'Podman ownership or the opt-in Kiri access policy differs')
    podman = capture('/usr/bin/podman', '--version')
    group = grp.getgrnam('kiri')
    require(not group.gr_mem and all(user.pw_gid != group.gr_gid for user in pwd.getpwall()),
            'An account already has root-equivalent Kiri group access')
    verify_dormant()
    require(not service_property('ExecStartPost') and not service_property('ExecStopPost'),
            'Kiri has a global Docker socket hook')
    try:
        capture('systemctl', 'start', SERVICE)
        api = named_api()
        metadata = SOCKET.lstat()
        require((metadata.st_uid, metadata.st_gid, metadata.st_mode) == (0, group.gr_gid, stat.S_IFSOCK | 0o660)
                and GLOBAL_SOCKET.resolve() != SOCKET and service_property('ActiveState') == 'active',
                'Kiri does not use the private root:kiri socket or took over the global Docker socket')
        version = capture('rpm', '-q', '--qf', '%{VERSION}', 'kiri-lite')
        require(api['Platform']['Name'] == 'Kiri' and api['KiriVersion'] == version,
                'Named socket does not report the packaged Kiri engine')
        unprivileged = subprocess.run(['setpriv', '--reuid=65534', '--regid=65534', '--clear-groups',
                                      'curl', '--fail', '--silent', '--max-time', '2', '--noproxy', '*',
                                      '--unix-socket', SOCKET, 'http://localhost/_ping'], capture_output=True, timeout=5)
        require(unprivileged.returncode == 7, 'A user without Kiri access was not denied the socket')
        image, binary_hash = offline_container()
    finally:
        capture('systemctl', 'stop', SERVICE)
    verify_dormant()
    require(GLOBAL_SOCKET.resolve() != SOCKET and capture('/usr/bin/podman', '--version') == podman
            and capture('getenforce') == 'Enforcing', 'Kiri cleanup changed the remaining engine or SELinux state')
    return {'package': package, 'podman': podman, 'socket': str(SOCKET), 'offlineImage': image,
            'smokeBinarySha256': binary_hash, 'disabledByDefault': True, 'unauthorizedDenied': True,
            'globalSocketUnclaimed': True, 'serviceStopped': True}


def validate_receipt(receipt):
    elements = ('package', 'podman', 'offlineImage', 'smokeBinarySha256')
    require(isinstance(receipt, dict) and all(isinstance(receipt.get(key), str) for key in elements)
            and PACKAGE.fullmatch(receipt['package'])
            and re.fullmatch(r'podman version [\w.+-]+', receipt['podman'])
            and receipt.get('socket') == str(SOCKET) and IMAGE_ID.fullmatch(receipt['offlineImage'])
            and re.fullmatch(r'[0-9a-f]{64}', receipt['smokeBinarySha256'])
            and all(receipt.get(key) is True for key in (
                'disabledByDefault', 'unauthorizedDenied', 'globalSocketUnclaimed', 'serviceStopped')),
            'Native DX guest did not produce the required Kiri smoke evidence')
