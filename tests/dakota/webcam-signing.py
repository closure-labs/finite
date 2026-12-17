"""Check the real, signed Nix outputs without enrolling a key or loading a module."""
import io
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
CAMERA = runpy.run_path(str(ROOT / 'scripts/dakota/xps9350-webcam/camera-signing.py'))
KIT = Path(sys.argv.pop(1))


class SignedKit(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = {name: (KIT / name).read_bytes() for name in
                     ('intel_cvs.ko', 'libcamera.so.0.8', 'finite-ipu7.der')}

    def extract(self):
        archive = self.work / 'kit.tar.gz'
        with tarfile.open(archive, 'w:gz') as tar:
            for name, data in self.data.items():
                info = tarfile.TarInfo(CAMERA['KIT'] + name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        output = self.work / 'cert.der'
        CAMERA['extract_certificate'](archive, output)
        return output.read_bytes()

    def test_actual_signer(self):
        self.assertEqual(self.extract(), self.data['finite-ipu7.der'])

    def test_incomplete_bundle(self):
        del self.data['libcamera.so.0.8']
        with self.assertRaisesRegex(ValueError, 'Missing'):
            self.extract()

    def test_truncated_module(self):
        self.data['intel_cvs.ko'] = self.data['intel_cvs.ko'][:-1]
        with self.assertRaisesRegex(ValueError, 'trailer'):
            self.extract()

    def test_wrong_certificate(self):
        self.data['finite-ipu7.der'] = subprocess.check_output([
            'openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes',
            '-subj', '/CN=Wrong signer', '-outform', 'DER', '-keyout', '/dev/null',
        ], stderr=subprocess.DEVNULL)
        with self.assertRaises(subprocess.CalledProcessError):
            self.extract()

    def test_changed_driver(self):
        data = self.data['intel_cvs.ko']
        self.data['intel_cvs.ko'] = bytes([data[0] ^ 1]) + data[1:]
        with self.assertRaises(subprocess.CalledProcessError):
            self.extract()


if __name__ == '__main__':
    unittest.main()
