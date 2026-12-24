"""Offline identity, early splash, layer parsing and failure checks."""
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/dakota'))
import branding as b

PIN = json.loads((ROOT / 'sources/dakota.json').read_bytes())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixture(files):
    layer = io.BytesIO()
    with tarfile.open(fileobj=layer, mode='w') as archive:
        for name, data in files:
            entry = tarfile.TarInfo(name)
            if isinstance(data, bytes):
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
            else:
                entry.type = tarfile.SYMTYPE
                entry.linkname = data
                archive.addfile(entry)
    compressed = subprocess.check_output(['zstd', '-qc'], input=layer.getvalue())
    desc = {'digest': 'sha256:' + digest(compressed), 'size': len(compressed),
            'mediaType': 'application/vnd.oci.image.layer.v1.tar+zstd'}
    image = Mock(members={'blobs/sha256/' + digest(compressed): Mock(size=len(compressed))})
    image.archive.extractfile.return_value = io.BytesIO(compressed)
    return image, {'layers': [None] * b.INITRD_LAYER + [desc]}


class Branding(unittest.TestCase):
    def test_both_images_keep_upstream_versions_and_finite_identity(self):
        self.assertEqual(PIN['nativeImage'], 'ghcr.io/closure-labs/finite')
        self.assertNotEqual(PIN['nativeDigest'], PIN['update']['nativeDigest'])
        for pin in (PIN, PIN['update']):
            files = b.root_files(pin)
            text = files['usr/lib/os-release'].decode()
            fields = dict(line.split('=', 1) for line in text.splitlines())
            self.assertEqual(len(fields), len(text.splitlines()))
            for key, value in {'NAME': 'Finite', 'PRETTY_NAME': 'Finite', 'IMAGE_NAME': 'finite',
                               'ID': 'bluefin-dakota', 'IMAGE_ID': 'dakota', 'IMAGE_REF': PIN['nativeImage'],
                               'IMAGE_VERSION': pin['osVersion'], 'VERSION_ID': pin['osVersion']}.items():
                self.assertEqual(fields[key], f'"{value}"')
            self.assertNotEqual(pin['vendorInitrdSha256'], pin['nativeInitrdSha256'])
            self.assertEqual(files['usr/share/finite/branding/finite.png'], b.FIN.read_bytes())
            self.assertEqual(files['usr/share/pixmaps/finite.png'], b.FIN.read_bytes())
            svg = ElementTree.fromstring(files['usr/share/pixmaps/bluefin-gdm-wordmark.svg'])
            source = svg[0].attrib['{http://www.w3.org/1999/xlink}href']
            self.assertEqual(base64.b64decode(source.split(',')[1]), files[b.WATERMARK])
        verifier = json.loads((ROOT / 'sources/dakota-uki-verifier.json').read_bytes())
        self.assertEqual(b.initrd_path(PIN), f"usr/lib/modules/{verifier['kernelRelease']}/initramfs.img")
        self.assertEqual(PIN['vendorInitrdSha256'], verifier['bootFiles'][b.initrd_path(PIN)])

    def test_each_pin_selects_its_own_kernel_and_legacy_pins_remain_readable(self):
        data = b'vendor initramfs'
        expected = b.append_watermark(data)
        pin = {'osVersion': '20250102', 'release': 'stable-20250103',
               'vendorInitrdSha256': digest(data), 'nativeInitrdSha256': digest(expected)}
        for release, selected in [('7.3.8', pin), ('7.3.9', pin | {'kernelRelease': '7.3.9'})]:
            path = f'usr/lib/modules/{release}/initramfs.img'
            files = b.image_files(*fixture([(path, data)]), selected)
            self.assertEqual(files[path], expected)
            self.assertIn(b'VERSION_ID="20250102"', files['usr/lib/os-release'])
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            b.image_files(*fixture([('usr/lib/modules/7.3.8/initramfs.img', data)]), pin | {'kernelRelease': '7.3.9'})
        for invalid in ('../modules', '7.3.9/../../escape', '', None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'kernel release'):
                b.initrd_path({'kernelRelease': invalid})

    def test_only_a_root_owned_data_file_is_appended(self):
        for n in range(4):
            original = b'fixture' + bytes(n)
            actual = b.append_watermark(original)
            self.assertEqual(actual[:len(original)], original)
            pos = (len(original) + 3) & ~3
            for name, mode, body in ((b.WATERMARK, 0o100644, b.watermark()), ('TRAILER!!!', 0, b'')):
                self.assertEqual(actual[pos:pos + 6], b'070701')
                header = [int(actual[i:i + 8], 16) for i in range(pos + 6, pos + 110, 8)]
                self.assertEqual(header[1:7], [mode, 0, 0, 1, 0, len(body)])
                pos += 110
                self.assertEqual(actual[pos:pos + header[11]], name.encode() + b'\0')
                pos = (pos + header[11] + 3) & ~3
                self.assertEqual(actual[pos:pos + len(body)], body)
                pos = (pos + len(body) + 3) & ~3
            self.assertFalse(actual[pos:].strip(b'\0'))

    def test_layer_and_both_initrd_digests_are_required(self):
        data = b'vendor microcode and compressed filesystem'
        expected = b.append_watermark(data)
        pin = PIN | {'vendorInitrdSha256': digest(data), 'nativeInitrdSha256': digest(expected)}
        path = b.initrd_path(pin)
        good = [(path, data)]
        self.assertEqual(b.image_files(*fixture(good), pin)[path], expected)
        for field in ('vendorInitrdSha256', 'nativeInitrdSha256'):
            with self.assertRaises(ValueError):
                b.image_files(*fixture(good), pin | {field: '0' * 64})
        for invalid in (good * 2, [(path, '/etc/passwd')], [('wrong', data)]):
            with self.assertRaises(ValueError):
                b.image_files(*fixture(invalid), pin)
        image, manifest = fixture(good)
        image.archive.extractfile.return_value = io.BytesIO(b'wrong bytes')
        with self.assertRaisesRegex(ValueError, 'digest'):
            b.image_files(image, manifest, pin)

    def test_verify_identity_in_the_unpacked_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'tree'
            b.stage(root)
            b.check_root(root, PIN)
            logo = root / b.WATERMARK
            copy = logo.with_suffix('.copy')
            logo.rename(copy)
            logo.symlink_to(copy)
            with self.assertRaises(ValueError):
                b.check_root(root, PIN)
            logo.unlink()
            copy.rename(logo)
            (root / 'usr/lib/os-release').write_text('NAME="Bluefin"\n')
            with self.assertRaises(ValueError):
                b.check_root(root, PIN)


if __name__ == '__main__':
    unittest.main()
