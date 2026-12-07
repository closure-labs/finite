"""Exercise rootless Podman and the dormant Kiri package in the Finite Dev VM."""

import grp
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import tarfile
import tempfile


SERIAL = 'finite-legacy-dev-qualification'
PROFILE = Path('/usr/share/finite/build-profile')
DMI_SERIAL = Path('/sys/class/dmi/id/product_serial')
KIRI = Path('/usr/bin/kiri')
KIRI_SOCKET = Path('/run/kiri/docker.sock')
DOCKER_SOCKET = Path('/run/docker.sock')
HOST_ACCESS_POLICY = Path('/usr/share/polkit-1/actions/dev.kiri.host-access.policy')
PODMAN = ('/usr/bin/podman', '--remote=false')
RPM_FORMAT = '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}'


def capture(*command, stdin=None):
    return subprocess.check_output(command, stdin=stdin, text=True, timeout=40).strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_dormant_kiri():
    properties = capture('systemctl', 'show', '--property=UnitFileState', '--property=ActiveState', 'kiri.service')
    require(set(properties.splitlines()) == {'UnitFileState=disabled', 'ActiveState=inactive'}
            and not os.path.lexists(KIRI_SOCKET) and DOCKER_SOCKET.resolve() != KIRI_SOCKET,
            'Kiri must remain disabled and leave the Docker socket untouched')


def check_offline_container():
    with tempfile.TemporaryFile() as layer:
        # The static binary comes from the installed RPM. No registry or build
        # context is needed to exercise the local rootless OCI runtime.
        with tarfile.open(fileobj=layer, mode='w') as archive:
            archive.add(KIRI, arcname='kiri', recursive=False)
        layer.seek(0)
        image = capture(*PODMAN, 'import', '--quiet', '--arch=amd64', '--os=linux', '-', stdin=layer)
    # Podman 6 prefixes the full image ID. Use the same bare local ID for run and cleanup.
    image = image.removeprefix('sha256:')
    require(re.fullmatch(r'[0-9a-f]{64}', image), 'Unexpected fixture image identity')
    try:
        version = capture(*PODMAN, 'run', '--rm', '--pull=never', '--network=none', '--read-only',
                          '--user=65534:65534', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                          image, '/kiri', '--version')
        require(version and version == capture(KIRI, '--version'), 'Offline fixture did not run the packaged CLI')
    finally:
        capture(*PODMAN, 'image', 'rm', image)


def probe():
    # DMI serial is root-readable on Fedora, but the Podman commands below
    # must run as the SSH desktop user, never through sudo.
    require(os.geteuid() == 1000 and pwd.getpwuid(1000).pw_name == 'finite-test'
            and capture('systemd-detect-virt', '--vm') in {'kvm', 'qemu'}
            and capture('sudo', '-n', 'cat', DMI_SERIAL) == SERIAL
            and PROFILE.read_text().strip() == 'finite-dev' and capture('getenforce') == 'Enforcing',
            'Developer runtime smoke requires the enforcing disposable Finite Dev VM')
    package = capture('rpm', '-q', '--qf', RPM_FORMAT, 'kiri-lite')
    require(re.fullmatch(r'kiri-lite-[0-9][\w.+~^-]*\.x86_64', package)
            and all(capture('rpm', '-qf', '--qf', RPM_FORMAT, path) == package for path in
                    (KIRI, '/usr/lib/systemd/system/kiri.service')),
            'Kiri binary or unit does not belong to the installed Kiri Lite RPM')
    require(capture('rpm', '-qf', '--qf', '%{NAME}', PODMAN[0]) == 'podman'
            and not os.path.lexists(HOST_ACCESS_POLICY), 'Podman ownership or Kiri access policy differs')
    group = grp.getgrnam('kiri')
    require(not group.gr_mem and all(user.pw_gid != group.gr_gid for user in pwd.getpwall()),
            'An account already has root-equivalent Kiri group access')
    check_dormant_kiri()
    require(capture(*PODMAN, 'info', '--format', '{{.Host.Security.Rootless}}') == 'true',
            'Podman did not start in rootless mode')
    check_offline_container()
    check_dormant_kiri()
    return {'schema': 1, 'kiriPackage': package, 'kiriDisabled': True, 'rootlessPodman': True,
            'offlineContainer': True}


if __name__ == '__main__':
    print(json.dumps(probe()))
