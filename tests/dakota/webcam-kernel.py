"""Check the pinned Dakota non-versioned export decoder without a kernel tree."""
import contextlib
import hashlib
import io
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import Mock


DRIVER = Path(__file__).resolve().parents[2] / 'scripts/dakota/xps9350-webcam'
EXPORTS = runpy.run_path(str(DRIVER / 'ci-kernel-exports.py'))


class Section(dict):
    def __init__(self, address, contents):
        super().__init__(sh_addr=address, sh_size=len(contents))
        self.data = lambda: contents


class KernelExports(unittest.TestCase):
    def image(self, name_offset=96, flags=b'\0\1'):
        # Each PREL32 offset is relative to its own field, not the record.
        sections = {
            '__ksymtab': Section(400, struct.pack('<6i', 0, name_offset, 93, 0, 86, 84)),
            '__ksymtab_strings': Section(500, b'a\0b\0NS\0'),
            '__kflagstab': Section(424, flags),
        }
        image = Mock()
        image.get_section_by_name = sections.__getitem__
        return image

    def test_btf_matches_the_data_exposed_by_the_pinned_kernel(self):
        image = Mock()
        image.get_section_by_name.return_value = Section(0, b'qualified BTF')
        EXPORTS['verify_btf'](image, hashlib.sha256(b'qualified BTF').hexdigest())
        image.get_section_by_name.assert_called_once_with('.BTF')
        for section in (None, Section(0, b''), Section(0, b'different BTF')):
            image.get_section_by_name.return_value = section
            with self.assertRaisesRegex(ValueError, 'BTF'):
                EXPORTS['verify_btf'](image, hashlib.sha256(b'qualified BTF').hexdigest())

    def test_revised_release_builds_only_from_the_matching_prepared_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = root / 'include/config/kernel.release'
            release.parent.mkdir(parents=True)
            (root / 'Module.symvers').write_text('symbol')
            verifier = root / 'verifier.json'
            verifier.write_text('{"kernelRelease":"8.1.3"}')
            driver = root / 'drivers/media/i2c/cvs'
            driver.mkdir(parents=True)
            for name in ('Makefile', 'core.c', 'v4l2.c', 'icvs.h'):
                (driver / name).touch()
            (root / 'Makefile').write_text('modules:\n\t@touch "$(M)/intel_cvs.ko"\n')
            output = root / 'driver.ko'
            build = ['bash', DRIVER / 'source-build-intel-cvs.sh', root, root, output, verifier]
            release.write_text('8.1.2\n')
            failed = subprocess.run(build, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn('prepared Dakota 8.1.3', failed.stderr)
            self.assertFalse(output.exists())
            release.write_text('8.1.3\n')
            subprocess.run(build, check=True, capture_output=True)
            self.assertTrue(output.is_file())

    def test_relative_offsets_and_namespace(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            EXPORTS['kernel_exports'](self.image())
        self.assertEqual(output.getvalue().splitlines(), [
            '0x00000000\ta\tvmlinux\tEXPORT_SYMBOL\t',
            '0x00000000\tb\tvmlinux\tEXPORT_SYMBOL_GPL\tNS',
        ])

    def test_invalid_offset_or_short_flags(self):
        for malformed in (self.image(name_offset=95), self.image(flags=b'\0')):
            with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                EXPORTS['kernel_exports'](malformed)

    def test_missing_bridge_export(self):
        bridge = Mock()
        bridge.get_section_by_name.return_value.get_symbol_by_name.return_value = None
        with self.assertRaisesRegex(ValueError, 'ipu_bridge_init'):
            EXPORTS['bridge_exports'](bridge)


if __name__ == '__main__':
    unittest.main()
