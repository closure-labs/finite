"""Exercise Finite's camera predicate using PCI sysfs fixtures."""

from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


IMAGE = Path(__file__).resolve().parents[2] / 'files/system'
DETECTOR = IMAGE / 'usr/libexec/finite/has-ipu-camera'


class IpuCamera(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.sysfs = Path(temp.name)
        self.pci = self.sysfs / 'bus/pci/devices'
        self.pci.mkdir(parents=True)

    def device(self, slot, vendor, product):
        path = self.pci / slot
        path.mkdir(exist_ok=True)
        (path / 'vendor').write_text(vendor + '\n')
        (path / 'device').write_text(product + '\n')

    def result(self):
        return subprocess.run(['sh', DETECTOR, self.sysfs], check=False).returncode

    def test_image_browser_services_share_the_detector(self):
        for name in ('system/finite-ipu-camera', 'user/finite-ipu-chromium'):
            lines = (IMAGE / f'usr/lib/systemd/{name}.service').read_text().splitlines()
            condition, = [shlex.split(line.split('=', 1)[1]) for line in lines if line.startswith('ExecCondition=')]
            self.assertEqual(IMAGE / condition[-1].lstrip('/'), DETECTOR)
            starts = [shlex.split(line.split('=', 1)[1]) for line in lines if line.startswith('ExecStart=')]
            if name.startswith('system/'):
                install, tmpfiles = starts
                rule = (IMAGE / tmpfiles[-1].lstrip('/')).read_text().split()
                self.assertEqual(rule[:2], ['L', '/etc/firefox/defaults/pref/finite-ipu-camera.js'])
                self.assertEqual(rule[-1], install[-1])
                self.assertIn('pref("media.webrtc.camera.allow-pipewire", true, locked);',
                              (IMAGE / install[-2].lstrip('/')).read_text())
            else:
                start, = starts
                self.assertTrue((IMAGE / start[-1].lstrip('/')).is_file())
                self.assertIn('WantedBy=basic.target', lines)
                self.assertIn('basic.target', next(line.split('=', 1)[1] for line in lines
                                                   if line.startswith('Before=')).split())

    def test_ipu6_ipu7_and_ipu7p5_before_driver_binding(self):
        for product in ('0x9a19', '0x4e19', '0x465d', '0x462e', '0xa75d', '0x7d19',
                        '0x645d', '0xb05d'):
            with self.subTest(product=product):
                self.device('0000:03:00.0', '0x8086', product)
                self.assertEqual(self.result(), 0)

    def test_filter_vendor_and_generation_per_device(self):
        self.device('0000:01:00.0', '0x1002', '0x645d')
        self.device('0000:02:00.0', '0x8086', '0xd719')  # IPU8
        self.assertEqual(self.result(), 1)
        self.device('0000:03:00.0', '0x8086', '0xb05d')
        self.assertEqual(self.result(), 0)

    def test_empty_bus_or_loaded_module_without_hardware(self):
        self.assertEqual(self.result(), 1)
        (self.sysfs / 'bus/pci/drivers/intel-ipu7').mkdir(parents=True)
        self.assertEqual(self.result(), 1)


if __name__ == '__main__':
    unittest.main()
