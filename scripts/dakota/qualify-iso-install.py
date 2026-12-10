#!/usr/bin/python3
"""Drive the stock Dakota installer in the disposable ISO qualification guest."""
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
BUS = 'org.gnome.Installer1'
OBJECT = '/org/gnome/Installer'
RECOVERY_KEY = re.compile(r'[cbdefghijklnrtuv]{8}(?:-[cbdefghijklnrtuv]{8}){7}')


class QualificationError(Exception):
    """Fixed diagnostics safe for the guest console."""


def require(condition, message):
    if not condition:
        raise QualificationError(message)


def ready_daemon(dbus):
    bus = dbus.SystemBus()
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            proxy = bus.get_object(BUS, OBJECT, introspect=False)
            daemon = dbus.Interface(proxy, dbus_interface=BUS)
            require(daemon.GetStatus(timeout=5)[0] == 'idle', 'Installer was not idle')
            return daemon
        except dbus.DBusException:
            time.sleep(1)
    raise QualificationError('Installer service did not become ready')


def target_disk(daemon):
    disks = daemon.GetDisks(timeout=15)
    require(len(disks) == 1, 'Expected one disk advertised by the installer')
    name, identity, _, _, _, has_data, problem = disks[0]
    require(bool(re.fullmatch(r'[a-z][a-z0-9]*', name)) and bool(identity),
            'Advertised disk has an invalid identity')
    require(not has_data and not problem, 'Advertised disk is not blank and installable')
    disk = subprocess.run(['lsblk', '--nodeps', '--noheadings', '--output', 'SERIAL', '--', f'/dev/{name}'],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
    require(disk.returncode == 0 and disk.stdout.strip() == TARGET_SERIAL,
            'Advertised disk lacks the expected disposable target serial')
    return str(name), str(identity)


def recovery_key(daemon):
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        state, _, _, key, queued, _ = daemon.GetStatus(timeout=10)
        if state == 'finished':
            require(bool(queued), 'Installer did not queue the Dakota MOK')
            require(bool(RECOVERY_KEY.fullmatch(key)), 'Installer did not return a valid recovery key')
            return str(key)
        require(state in ('preparing', 'installing'), 'Installer stopped before finishing')
        time.sleep(2)
    raise QualificationError('Installer did not finish in 30 minutes')


def emit_receipt(key):
    receipt = {'marker': 'FINITE_DAKOTA_ISO_INSTALLED', 'value': {'recoveryKey': key}}
    with os.fdopen(os.open(PORT, os.O_WRONLY | os.O_NOCTTY), 'wb') as port:
        port.write((json.dumps(receipt, separators=(',', ':')) + '\n').encode('ascii'))


def install():
    import dbus

    require(stat.S_ISCHR(PORT.stat().st_mode), 'Private qualification port is unavailable')
    certificate = CERTIFICATE.read_bytes()
    require(bool(certificate), 'Live image has no Dakota Secure Boot certificate')
    require(not MOK_NEW.exists(), 'Firmware already has a pending MOK enrollment')
    daemon = ready_daemon(dbus)
    require(not daemon.GetEncryptionBlocker(timeout=5), 'Live installer cannot encrypt this disk')
    _, enrolled = daemon.GetSecureBootState(timeout=15)
    require(not enrolled, 'Dakota certificate was already enrolled')
    name, identity = target_disk(daemon)
    daemon.Install(name, identity, dbus.Dictionary(
        {'encrypt': dbus.Boolean(True), 'secure-boot': dbus.Boolean(True)}, signature='sv'), timeout=15)
    key = recovery_key(daemon)
    require(MOK_NEW.is_file() and certificate in MOK_NEW.read_bytes(),
            'Firmware did not queue the exact Dakota certificate')
    daemon.Acknowledge(timeout=10)
    emit_receipt(key)


def main():
    try:
        guest = (os.geteuid() == 0 and PRODUCT.read_text().strip() == 'Finite Dakota ISO Installer'
                 and 'dakota.live' in CMDLINE.read_text().split())
    except OSError:
        guest = False
    if not guest:
        print('Dakota ISO installer requires the disposable live guest', file=sys.stderr)
        return 1

    result = 1
    try:
        install()
        result = 0
    except QualificationError as error:
        print(f'Dakota ISO installer failed: {error}', file=sys.stderr)
    except Exception:
        # Never print a D-Bus exception, status tuple, recovery key, or traceback.
        print('Dakota ISO installer failed while driving the stock installer', file=sys.stderr)
    finally:
        os.sync()
        try:
            shutdown = subprocess.run(['systemctl', '--no-block', 'poweroff'], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if shutdown.returncode:
                result = 1
        except (OSError, subprocess.TimeoutExpired):
            result = 1
    return result


if __name__ == '__main__':
    sys.exit(main())
