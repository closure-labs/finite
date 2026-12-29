"""Offline tests for recovering the Foundation export and Nix kit from Dakota media."""
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import finite_foundation_media as media

ESP = UUID('c12a7328-f81f-11d2-ba4b-00a0c93ec93b')
ROOT = UUID('4f68bce3-e8cd-4db1-96e7-fbcaf984b709')
ARCHIVE = 'state/os/default/var/lib/finite-installer/foundation.export.gz'
KIT = 'state/os/default/var/lib/finite-installer/nix-provisioning.tar.gz'
CONTENT = b'qualified export' * 4096
PROVISIONING = b'qualified Nix provisioning kit' * 1024


def entry(kind, start, end, name):
    return struct.pack('<16s16xQQ8x72s', kind.bytes_le, start, end, name.encode('utf-16-le'))


class Media(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.iso = self.work / 'finite.iso'
        self.seed = self.work / 'seed'
        self.seed.write_bytes(b'b' * 4096)
        self.receipt = {'foundationArchiveSha256': hashlib.sha256(CONTENT).hexdigest(),
                        'nixPayloadSha256': hashlib.sha256(PROVISIONING).hexdigest()}
        self.image()

    def image(self, name='dakota-live', first=41, extra=b'', kind=ROOT):
        # Synthetic primary GPT with a small ESP, an unaligned seed and a trailer.
        last = 40 + self.seed.stat().st_size // 512
        table = (entry(ESP, 34, 40, 'DAKOTA') + entry(kind, first, last, name) + extra).ljust(16384, b'\0')
        header = bytearray(struct.pack('<8sIIIIQQQQ16xQIII', b'EFI PART', 65536, 92, 0, 0, 1, last + 33,
                                       34, last, 2, 128, 128, zlib.crc32(table)))
        struct.pack_into('<I', header, 16, zlib.crc32(header))
        with self.iso.open('wb') as output, self.seed.open('rb') as seed:
            output.seek(512)
            output.write(header)
            output.seek(1024)
            output.write(table)
            output.seek(41 * 512)
            shutil.copyfileobj(seed, output)
            output.write(b't' * (33 * 512))
        self.publication = {'isoSize': self.iso.stat().st_size, 'isoSha256': media.sha256(self.iso)}

    def extract(self):
        return media.extract(self.iso, self.publication, self.receipt, self.work)

    def restore(self, command, **kwargs):
        self.assertEqual(command[:3], ['btrfs', 'restore', '--path-regex'])
        self.assertEqual(len(command), 6)
        self.assertEqual(Path(command[4]).read_bytes(), self.seed.read_bytes())
        output = Path(command[5]) / ARCHIVE
        output.parent.mkdir(parents=True)
        output.write_bytes(CONTENT)
        (Path(command[5]) / KIT).write_bytes(PROVISIONING)

    @patch('os.geteuid', return_value=1000)
    def test_cross_chunk_copy_restores_both_payloads_once(self, _):
        with patch.object(media, 'CHUNK', 22 * 1024), patch.object(subprocess, 'run', side_effect=self.restore) as run:
            archive, kit = self.extract()
            run.assert_called_once()
            self.assertEqual(archive.read_bytes(), CONTENT)
            self.assertEqual(kit.read_bytes(), PROVISIONING)
        self.assertFalse(list(self.work.glob('*.btrfs')))

    @patch('os.geteuid', return_value=1000)
    def test_reject_missing_changed_or_linked_payloads(self, _):
        def tamper(command, **kwargs):
            self.restore(command, **kwargs)
            path = Path(command[5]) / name
            path.unlink()
            if change == 'modified':
                path.write_bytes(b'changed')
            if change == 'symlink':
                other = path.with_suffix('.other')
                other.write_bytes(CONTENT if name == ARCHIVE else PROVISIONING)
                path.symlink_to(other)

        for name in (ARCHIVE, KIT):
            for change in ('missing', 'modified', 'symlink'):
                with (self.subTest(name=name, change=change), patch.object(subprocess, 'run', tamper),
                      self.assertRaisesRegex(ValueError, 'Restored ' + Path(name).name)):
                    self.extract()
        with (patch.object(media, 'MAX_KIT', len(PROVISIONING) - 1), patch.object(subprocess, 'run', self.restore),
              self.assertRaisesRegex(ValueError, 'nix-provisioning')):
            self.extract()

    @patch('os.geteuid', return_value=1000)
    def test_reject_unsafe_media_before_restore(self, _):
        with patch.object(subprocess, 'run', side_effect=AssertionError('Unverified restore')):
            for key in ('foundationArchiveSha256', 'nixPayloadSha256'):
                with patch.dict(self.receipt, {key: 'invalid'}), self.assertRaisesRegex(ValueError, 'digest'):
                    self.extract()
            for options in (dict(first=33), dict(first=50), dict(name='other'), dict(kind=ESP),
                            dict(extra=entry(ROOT, 41, 48, 'dakota-live'))):
                self.image(**options)
                with self.subTest(options=options), self.assertRaises(ValueError):
                    self.extract()
            self.image()
            with self.iso.open('r+b') as image:
                image.seek(-1, os.SEEK_END)
                image.write(b'!')  # Outside the extracted partition.
            with self.assertRaisesRegex(ValueError, 'differs from attested'):
                self.extract()
            self.publication['isoSize'] += 512
            with self.assertRaisesRegex(ValueError, 'regular ISO'):
                self.extract()
            original = self.iso.rename(self.work / 'original')
            self.iso.symlink_to(original)
            with self.assertRaisesRegex(ValueError, 'regular Finite ISO'):
                self.extract()

    def test_refuse_root(self):
        with patch('os.geteuid', return_value=0), self.assertRaisesRegex(ValueError, 'ordinary user'):
            self.extract()

    @unittest.skipUnless(os.geteuid() and all(map(shutil.which, ('mkfs.btrfs', 'btrfstune', 'btrfs'))),
                         'Requires unprivileged btrfs-progs')
    def test_real_seed_restores_only_the_two_archives(self):
        tree = self.work / 'root'
        source = tree / ARCHIVE
        source.parent.mkdir(parents=True)
        source.write_bytes(CONTENT)
        source.with_suffix('.other').write_bytes(b'unrelated')
        (tree / KIT).write_bytes(PROVISIONING)
        (tree / (KIT + '.old')).write_bytes(b'unrelated')
        with self.seed.open('wb') as seed:
            seed.truncate(128 * 1024**2)
        subprocess.run(['mkfs.btrfs', '-q', '-f', '--rootdir', tree, self.seed], check=True)
        subprocess.run(['btrfstune', '-S', '1', self.seed], check=True)
        self.image()
        archive, kit = self.extract()
        self.assertEqual(archive.read_bytes(), CONTENT)
        self.assertEqual(kit.read_bytes(), PROVISIONING)
        self.assertCountEqual(archive.parent.iterdir(), [archive, kit])


if __name__ == '__main__':
    unittest.main()
