#!/usr/bin/python3
"""Observe the real GTK installer in the disposable ISO guest, without driving it over D-Bus."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

PRODUCT = Path('/sys/class/dmi/id/product_name')
CMDLINE = Path('/proc/cmdline')
TARGET_SERIAL = 'finite-dakota-target'
PORT = Path('/dev/virtio-ports/org.finite.qualification')
CERTIFICATE = Path('/usr/lib/dakota/secure-boot/dakota-secure-boot.der')
MOK_NEW = Path('/sys/firmware/efi/efivars/MokNew-605dab50-e046-4300-abb6-3dd810dd8b23')
NIX_PAYLOAD = Path('/var/lib/finite-installer/nix-provisioning.tar.gz')
BUS = 'org.gnome.Installer1'
OBJECT = '/org/gnome/Installer'
RECOVERY_KEY = re.compile(r'[cbdefghijklnrtuv]{8}(?:-[cbdefghijklnrtuv]{8}){7}')

INSTALL_PHASES = ('live-guest-verified', 'nix-payload-verified', 'daemon-ready', 'target-verified', 'install-requested')
INSTALL_FAILURES = {
    'guest-guard': 'not the disposable Dakota live guest',
    'private-port': 'private qualification port unavailable',
    'certificate': 'Dakota Secure Boot certificate unavailable',
    'pending-mok': 'firmware already has a pending MOK enrollment',
    'foundation-payload': 'the live image differs from the expected Foundation export',
    'nix-payload': 'the live image does not contain the expected Nix payload',
    'nix-provider': 'could not select the requested Nix provider',
    'daemon-start': 'installer service did not become ready',
    'daemon-state': 'installer was not idle',
    'disk-count': 'installer did not advertise exactly one disk',
    'disk-identity': 'advertised disk has an invalid identity',
    'disk-not-blank': 'advertised disk is not blank and installable',
    'disk-devno': 'advertised block device does not match the kernel device number',
    'disk-serial': 'advertised disk lacks the disposable target serial',
    'tpm-unavailable': 'live installer reported an encryption blocker',
    'already-enrolled': 'Dakota certificate already enrolled',
    'mok-status': 'installer did not queue the Dakota MOK',
    'recovery-key': 'installer did not return a valid recovery key',
    'install-stopped': 'installer stopped before finishing',
    'install-timeout': 'installer did not finish in 30 minutes',
    'mok-variable': 'firmware did not queue the exact Dakota certificate',
    'driver-error': 'failed while observing the stock installer',
    'unexpected-live-config': 'installed user configuration leaked into the live desktop',
    'ui-timeout': 'no graphical install request received',
    'ui-target': 'unexpected installer UI target',
}
SIGNAL_PREFIX = 'FINITE_DAKOTA_INSTALL'


def signal(kind, code):
    print(f'{SIGNAL_PREFIX}_{kind} {code}', file=sys.stderr, flush=True)


class QualificationError(Exception):
    """Fixed diagnostics safe for the guest console."""

    def __init__(self, code):
        self.code = code if code in INSTALL_FAILURES else 'driver-error'
        super().__init__(self.code)


def require(condition, code):
    if not condition:
        raise QualificationError(code)


def verify_archive(path, expected, failure):
    require(re.fullmatch(r'[0-9a-f]{64}', expected), failure)
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as payload:
            info = os.fstat(payload.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_size > 0 and info.st_uid == os.geteuid()
                    and not info.st_mode & 0o022, failure)
            require(hashlib.file_digest(payload, 'sha256').hexdigest() == expected, failure)
    except OSError:
        raise QualificationError(failure) from None


def verify_embedded_nix(provider, expected, foundation):
    require(provider in ('determinate', 'community'), 'nix-provider')
    verify_archive(NIX_PAYLOAD, expected, 'nix-payload')
    verify_archive(NIX_PAYLOAD.with_name('foundation.export.gz'), foundation, 'foundation-payload')

    # Leave the default untouched in the Determinate lane. Exercise the
    # documented, passwordless selector from an ordinary live session.
    if provider == 'community':
        try:
            subprocess.run(['/usr/bin/setpriv', '--reuid=live', '--regid=live', '--init-groups', '--reset-env',
                            '/usr/bin/sudo', '-n', '/etc/finite-nix/select-provider', 'community'],
                           check=True, timeout=60, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            raise QualificationError('nix-provider') from None


def ready_daemon(dbus):
    bus = dbus.SystemBus()
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            proxy = bus.get_object(BUS, OBJECT, introspect=False)
            daemon = dbus.Interface(proxy, dbus_interface=BUS)
            require(daemon.GetStatus(timeout=5)[0] == 'idle', 'daemon-state')
            return daemon
        except dbus.DBusException:
            time.sleep(1)
    raise QualificationError('daemon-start')


def target_disk(daemon, *, devices=Path('/dev'), sysfs=Path('/sys/class/block')):
    disks = daemon.GetDisks(timeout=15)
    require(len(disks) == 1, 'disk-count')
    name, identity, _, _, _, has_data, problem = disks[0]
    require(bool(re.fullmatch(r'[a-z][a-z0-9]*', name)) and bool(identity),
            'disk-identity')
    require(not has_data and not problem, 'disk-not-blank')
    entry = sysfs / name
    try:
        node = (devices / name).stat(follow_symlinks=False)
        devno = (entry / 'dev').read_text(encoding='ascii').removesuffix('\n')
    except (OSError, UnicodeError):
        raise QualificationError('disk-devno') from None
    require(stat.S_ISBLK(node.st_mode)
            and devno == f'{os.major(node.st_rdev)}:{os.minor(node.st_rdev)}', 'disk-devno')
    # The virtio block driver exposes its serial directly. The lsblk SERIAL
    # column can depend on how userspace populated its device database.
    try:
        serial = (entry / 'serial').read_text(encoding='ascii').removesuffix('\n')
    except (OSError, UnicodeError):
        raise QualificationError('disk-serial') from None
    require(serial == TARGET_SERIAL, 'disk-serial')
    return str(name), str(identity)


def wait_for_request(daemon):
    deadline = time.monotonic() + 480
    while time.monotonic() < deadline:
        state = daemon.GetStatus(timeout=5)[0]
        if state in ('preparing', 'installing'):
            signal('PHASE', 'install-requested')
            return
        require(state == 'idle', 'install-stopped')
        time.sleep(0.5)
    raise QualificationError('ui-timeout')


def recovery_key(daemon):
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        state, _, _, key, queued, _ = daemon.GetStatus(timeout=10)
        if state == 'finished':
            require(bool(queued), 'mok-status')
            require(bool(RECOVERY_KEY.fullmatch(key)), 'recovery-key')
            return str(key)
        require(state in ('preparing', 'installing'), 'install-stopped')
        time.sleep(2)
    raise QualificationError('install-timeout')


def emit_receipt(marker, value):
    receipt = {'marker': marker, 'value': value}
    with os.fdopen(os.open(PORT, os.O_WRONLY | os.O_NOCTTY), 'wb') as port:
        port.write((json.dumps(receipt, separators=(',', ':')) + '\n').encode('ascii'))


def install():
    import dbus

    try:
        private_port = stat.S_ISCHR(PORT.stat().st_mode)
    except OSError:
        private_port = False
    require(private_port, 'private-port')
    try:
        certificate = CERTIFICATE.read_bytes()
    except OSError:
        certificate = b''
    require(bool(certificate), 'certificate')
    require(not MOK_NEW.exists(), 'pending-mok')
    require(len(sys.argv) == 4, 'nix-provider')
    verify_embedded_nix(*sys.argv[1:])
    signal('PHASE', 'nix-payload-verified')
    daemon = ready_daemon(dbus)
    signal('PHASE', 'daemon-ready')
    require(not daemon.GetEncryptionBlocker(timeout=5), 'tpm-unavailable')
    _, enrolled = daemon.GetSecureBootState(timeout=15)
    require(not enrolled, 'already-enrolled')
    # Host input stays locked until the only installable device is the
    # blank virtio disk identified by both sysfs and the installer.
    name, _ = target_disk(daemon)
    require(name in ('vda', 'vdb'), 'ui-target')
    for path in ('/etc/profile.d/finite-nix.sh', '/etc/environment.d/90-finite-nix.conf',
                 '/etc/systemd/user/finite-home-seed.service',
                 '/etc/systemd/user/finite-home-first-login.service',
                 '/etc/systemd/system/user@.service.d/50-finite-nix.conf'):
        require(not os.path.lexists(path), 'unexpected-live-config')
    signal('PHASE', 'target-verified')
    emit_receipt('FINITE_DAKOTA_GRAPHICAL_READY', {'disk': name, 'serial': TARGET_SERIAL})
    wait_for_request(daemon)
    key = recovery_key(daemon)
    require(MOK_NEW.is_file() and certificate in MOK_NEW.read_bytes(),
            'mok-variable')
    # Only the real GTK restart action may end the live session. The host
    # independently observes the rendered completion page and clicks it.
    emit_receipt('FINITE_DAKOTA_ISO_INSTALLED', {'recoveryKey': key})


def main():
    try:
        guest = (os.geteuid() == 0 and PRODUCT.read_text().strip() == 'Finite Dakota ISO Installer'
                 and 'dakota.live' in CMDLINE.read_text().split())
    except OSError:
        guest = False
    if not guest:
        signal('FAILURE', 'guest-guard')
        return 1

    signal('PHASE', 'live-guest-verified')
    result = 1
    try:
        install()
        result = 0
    except QualificationError as error:
        signal('FAILURE', error.code)
    except Exception:
        # Never print a D-Bus exception, status tuple, recovery key, or traceback.
        signal('FAILURE', 'driver-error')
    return result


if __name__ == '__main__':
    sys.exit(main())
