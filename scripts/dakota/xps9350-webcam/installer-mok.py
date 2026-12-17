"""Extend Dakota's existing, opt-in MokManager request for the XPS camera."""
import hashlib
from pathlib import Path
import subprocess
import sys


# Use the same hardware and certificate tests in the graphical installer and
# privileged daemon. Neither process accepts a certificate path from D-Bus.
CAMERA = '''
def finite_camera():
    from hashlib import sha256
    from pathlib import Path

    acpi = Path('/sys/bus/acpi/devices')
    dmi = Path('/sys/class/dmi/id')
    cert = Path('/etc/finite-nix/finite-ipu7.der')
    try:
        if ((acpi / 'INTC10DE:00').is_dir() and (acpi / 'OVTI02C1:00').is_dir()
                and (dmi / 'sys_vendor').read_text().strip() == 'Dell Inc.'
                and (dmi / 'product_name').read_text().strip() == 'XPS 13 9350'
                and not Path('/sys/module/intel_cvs').exists()
                and not cert.is_symlink()
                and sha256(cert.read_bytes()).hexdigest() == '@DIGEST@'):
            return str(cert)
    except OSError:
        pass
    return None

'''

VENDOR_CHECK = """def key_enrolled():
    r = quiet('mokutil', '--ignore-keyring', '--test-key', CERT)
    return 'already enrolled' in r.stdout + r.stderr"""

CHECK = """def missing_keys():
    pending = []
    for cert in (CERT, finite_camera()):
        if cert:
            r = quiet('mokutil', '--ignore-keyring', '--test-key', cert)
            if 'already enrolled' not in r.stdout + r.stderr:
                pending.append(cert)
    return pending


def key_enrolled():
    return not missing_keys()"""

VENDOR_NOTE = """            row.set_subtitle(_("Needed by some anti-cheat games. You confirm Bluefin's key on the next restart with the password: dakota"))"""
NOTE = """            if finite_camera():
                row.set_subtitle(_("Enroll any missing Dakota boot and Finite IPU7 camera module keys. "
                                   "The camera key signs one driver build. Confirm in MokManager "
                                   "on restart with the password dakota."))
            else:
    """ + VENDOR_NOTE


def certificate_digest(path):
    """Reject extra bytes and certificates intended for general boot signing."""
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected the public camera certificate')
    data = path.read_bytes()
    command = ['openssl', 'x509', '-inform', 'DER']
    if subprocess.check_output([*command, '-outform', 'DER'], input=data) != data:
        raise ValueError('Expected a single public DER certificate')
    details = subprocess.check_output([*command, '-noout', '-subject', '-nameopt', 'RFC2253',
                                       '-ext', 'extendedKeyUsage'], input=data).decode()
    if (not details.startswith('subject=CN=Finite IPU7 camera ')
            or '1.3.6.1.4.1.2312.16.1.2' not in details.replace(',', ' ').split()):
        raise ValueError('Expected the Finite IPU7 module-only certificate')
    return hashlib.sha256(data).hexdigest()


def patch(installer, certificate):
    helper = CAMERA.replace('@DIGEST@', certificate_digest(certificate))
    daemon = installer / 'daemon.py'
    ui = installer / 'ui/installer.py'
    if installer.is_symlink() or ui.parent.is_symlink():
        raise ValueError('Unexpected Dakota source link')
    edits = {
        daemon: [
            (VENDOR_CHECK, helper + CHECK),
            ('if want_sb and not key_enrolled():', 'if want_sb and (pending := missing_keys()):'),
            ("'--import', CERT,", "'--import', *pending,"),
            ('''"Bluefin's Secure Boot key could not be "''', '''"Secure Boot enrollment could not be "'''),
        ],
        ui: [('def human_readable_size(size):', helper + '\ndef human_readable_size(size):'),
             (VENDOR_NOTE, NOTE)],
    }
    outputs = {}
    for path, changes in edits.items():
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'Expected regular installer source {path}')
        source = path.read_text()
        for original, replacement in changes:
            if source.count(original) != 1:
                raise ValueError(f'Review changed Dakota enrollment code in {path}')
            source = source.replace(original, replacement)
        compile(source, str(path), 'exec')
        outputs[path] = source
    for path, source in outputs.items():
        path.write_text(source)


if __name__ == '__main__':
    patch(Path(sys.argv[1]), Path(sys.argv[2]))
