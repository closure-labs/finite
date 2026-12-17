"""Check the pinned Dakota non-versioned export decoder without a kernel tree."""
import contextlib
import io
from pathlib import Path
import runpy
import struct
import unittest
from unittest.mock import Mock


DRIVER = Path(__file__).resolve().parents[2] / 'scripts/dakota/xps9350-webcam'
EXPORTS = runpy.run_path(str(DRIVER / 'ci-kernel-exports.py'))


class Section(dict):
    def __init__(self, address, contents):
        super().__init__(sh_addr=address)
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
