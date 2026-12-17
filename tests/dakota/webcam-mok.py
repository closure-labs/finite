"""Check camera enrollment with disposable certificates and a mocked MokManager."""
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[2]
MOK = runpy.run_path(str(ROOT / 'scripts/dakota/xps9350-webcam/installer-mok.py'))
CAMERA = '/etc/finite-nix/finite-ipu7.der'
DAKOTA = '/usr/lib/dakota/secure-boot/dakota-secure-boot.der'


class Enrollment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.request = ['openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes',
                       '-keyout', '/dev/null', '-days', '1', '-subj', '/CN=Finite IPU7 camera aabbcc',
                       '-outform', 'DER']
        cls.der = subprocess.check_output(
            [*cls.request, '-addext', 'extendedKeyUsage=codeSigning,1.3.6.1.4.1.2312.16.1.2'],
            stderr=subprocess.DEVNULL)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cert = self.path(CAMERA)
        self.cert.parent.mkdir(parents=True)
        self.cert.write_bytes(self.der)
        self.dmi = self.path('/sys/class/dmi/id')
        self.dmi.mkdir(parents=True)
        (self.dmi / 'product_name').write_text('XPS 13 9350\n')
        (self.dmi / 'sys_vendor').write_text('Dell Inc.\n')
        self.acpi = self.path('/sys/bus/acpi/devices')
        for sensor in ['OVTI02C1:00', 'INTC10DE:00']:
            (self.acpi / sensor).mkdir(parents=True)

        self.daemon = self.root / 'daemon.py'
        self.ui = self.root / 'ui/installer.py'
        self.ui.parent.mkdir()
        self.daemon.write_text(MOK['VENDOR_CHECK'] + """
def queue(want_sb):
    if want_sb and not key_enrolled():
        quiet('mokutil', '--ignore-keyring', '--import', CERT, input='offer')
        return "Bluefin's Secure Boot key could not be "
""")
        self.ui.write_text("""def human_readable_size(size):
    pass

def show(row):
    if True:
        if True:
""" + MOK['VENDOR_NOTE'] + '\n')

    def path(self, path):
        return self.root / path.lstrip('/')

    def apply(self):
        MOK['patch'](self.root, self.cert)
        daemon = runpy.run_path(str(self.daemon), init_globals={'quiet': self.quiet, 'CERT': DAKOTA})
        ui = runpy.run_path(str(self.ui), init_globals={'_': str})
        self.enterContext(patch('pathlib.Path', self.path))
        self.queue = daemon['queue']
        self.enrolled = set()
        self.imports = []
        self.show = ui['show']

    def quiet(self, tool, flag, operation, *keys, **kwargs):
        self.assertEqual((tool, flag), ('mokutil', '--ignore-keyring'))
        if operation == '--import':
            self.imports.append(keys)
            return
        self.assertEqual(operation, '--test-key')
        return Mock(stdout='already enrolled' if keys[0] in self.enrolled else '', stderr='')

    def test_confirmation_is_optional_and_only_missing_keys_are_queued(self):
        self.apply()
        row = Mock()
        self.show(row)
        self.assertIn('Finite IPU7 camera', row.set_subtitle.call_args.args[0])
        self.queue(False)
        self.assertFalse(self.imports)
        self.queue(True)
        self.enrolled = {DAKOTA}
        self.queue(True)
        self.enrolled = {str(self.cert)}
        self.queue(True)
        self.enrolled = {DAKOTA, str(self.cert)}
        self.queue(True)
        self.assertEqual(self.imports, [(DAKOTA, str(self.cert)), (str(self.cert),), (DAKOTA,)])

    def test_changed_certificate_and_other_hardware_retain_dakota_behavior(self):
        self.apply()
        self.cert.write_bytes(b'changed')
        self.queue(True)
        self.cert.write_bytes(self.der)
        (self.dmi / 'product_name').write_text('Other')
        self.queue(True)
        (self.dmi / 'product_name').write_text('XPS 13 9350')
        native = self.path('/sys/module/intel_cvs')
        native.mkdir(parents=True)
        self.queue(True)
        native.rmdir()
        (self.acpi / 'INTC10DE:00').rmdir()
        self.queue(True)
        row = Mock()
        self.show(row)
        self.assertNotIn('Finite IPU7 camera', row.set_subtitle.call_args.args[0])
        self.assertEqual(self.imports, [(DAKOTA,)] * 4)

    def test_refuse_unrestricted_certificate_and_trailing_data(self):
        self.cert.write_bytes(subprocess.check_output(
            [*self.request, '-addext', 'extendedKeyUsage=codeSigning'], stderr=subprocess.DEVNULL))
        with self.assertRaisesRegex(ValueError, 'module-only'):
            MOK['certificate_digest'](self.cert)
        self.cert.write_bytes(self.der + b'extra')
        with self.assertRaisesRegex(ValueError, 'single public'):
            MOK['certificate_digest'](self.cert)

    def test_changed_installer_aborts_before_patching(self):
        original = self.daemon.read_bytes()
        self.ui.write_text('changed')
        with self.assertRaisesRegex(ValueError, 'Review changed Dakota'):
            MOK['patch'](self.root, self.cert)
        self.assertEqual(self.daemon.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
