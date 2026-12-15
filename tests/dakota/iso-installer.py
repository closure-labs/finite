"""Exercise the real Dakota installer extension and first boot offline."""
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
INSTALL = runpy.run_path(str(ROOT / 'scripts/dakota/iso-installer.py'))
ASSETS = ROOT / 'files/dakota/iso'


class Installer(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vendor = self.root / 'vendor'
        self.work = self.root / 'build'
        self.work.mkdir()
        shutil.copytree(ASSETS, self.work / 'finite-assets')
        self.cleanup = self.vendor / 'var/opt/dakota-installer/cleanup-paths'
        self.cleanup.parent.mkdir(parents=True)
        self.cleanup.write_text('/var/home/live\n/var/opt/dakota-installer\n')
        self.units = self.vendor / 'etc/systemd/system'
        self.wants = self.units / 'multi-user.target.wants'
        self.wants.mkdir(parents=True)
        (self.wants / 'dakota-live-cleanup.service').symlink_to('../dakota-live-cleanup.service')
        kit = self.root / 'nix-provisioning'
        (kit / 'xps9350-webcam').mkdir(parents=True)
        (kit / 'xps9350-webcam/README.md').write_text('hardware')
        # A tiny stand-in for the independently tested Nix provisioner. Use
        # the real tar, verify the restored link and return a provider receipt.
        (kit / 'provision-nix.sh').write_text(r"""set -eu
[[ $# == 3 && $2 == --provider && $1/bin -ef $1/linked ]]
[[ ! -f "$1/../../fail" ]] || exit 19
control=$1/../../../finite-nix/control
mkdir -p "$control"
printf '{"provider":"%s"}' "$3" > "$control/runtime.json"
touch "$control/ready"
""")
        (kit / 'bin').write_text('cli')
        (kit / 'linked').hardlink_to(kit / 'bin')
        self.archive = self.work / INSTALL['PAYLOAD']
        with tarfile.open(self.archive, 'w:gz') as tar:
            tar.add(kit, 'nix-provisioning')
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()

    def assemble(self):
        tree = INSTALL['installer_tree'](self.vendor, self.work, self.digest)
        self.seed = tree / 'var/lib/finite-installer'
        self.config = tree / 'etc/finite-nix'
        self.state = tree / 'var/lib/finite-nix'
        self.embedded = self.seed / INSTALL['PAYLOAD']
        return tree

    def first_boot(self):
        boot = runpy.run_path(str(self.config / 'first-boot.py'))['provision']
        # Keep production paths and root-only semantics in the installed
        # code. Emulate root ownership only for this test's temporary tree.
        original = Path.lstat

        def stat(path):
            info = list(original(path))
            if path.is_relative_to(self.root):
                info[4:6] = [0, 0]
            return os.stat_result(info)

        self.addCleanup(os.umask, os.umask(0o077))
        with patch.dict(boot.__globals__, SEED=self.seed, CONFIG=self.config, STATE=self.state), \
                patch.object(Path, 'lstat', stat), patch.object(os, 'geteuid', return_value=0), \
                patch.object(os, 'getegid', return_value=0):
            boot()

    def test_vendor_cleanup_and_live_boot(self):
        tree = self.assemble()
        self.assertEqual((tree / self.cleanup.relative_to(self.vendor)).read_bytes(),
                         self.cleanup.read_bytes() + b'/etc/sudoers.d/zz-finite-nix\n')
        grant = tree / 'etc/sudoers.d/zz-finite-nix'
        self.assertEqual(grant.stat().st_mode & 0o777, 0o440)
        self.assertEqual([s for s in grant.read_text().splitlines() if s and not s.startswith('#')],
                         ['live ALL=(root) NOPASSWD: /etc/finite-nix/select-provider community, '
                          '/etc/finite-nix/select-provider determinate'])
        self.assertEqual((self.config / 'select-provider').stat().st_mode & 0o777, 0o755)
        units = tree / 'etc/systemd/system'
        wants = units / 'multi-user.target.wants'
        self.assertTrue((wants / 'dakota-live-cleanup.service').is_symlink())
        unit = units / INSTALL['UNIT']
        self.assertTrue((wants / unit.name).samefile(unit))
        self.assertFalse((self.units / unit.name).exists())
        self.assertIn('ConditionKernelCommandLine=!dakota.live', unit.read_text())
        self.assertIn('ConditionPathExists=/' + str(self.embedded.relative_to(tree)), unit.read_text())
        self.assertIn('After=dakota-live-cleanup.service', unit.read_text())
        self.assertIn('Before=display-manager.service', unit.read_text())
        self.assertEqual(self.seed.stat().st_mode & 0o777, 0o700)
        with patch.object(Path, 'read_text', return_value='ro dakota.live quiet'), self.assertRaises(PermissionError):
            self.first_boot()
        self.assertTrue(self.embedded.exists())

    def test_build_rejects_substitution(self):
        self.archive.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'embedded'):
            self.assemble()

    def test_build_requires_a_regular_vendor_cleanup_list(self):
        self.cleanup.unlink()
        self.cleanup.symlink_to(self.archive)
        with self.assertRaisesRegex(ValueError, 'cleanup list'):
            self.assemble()
        self.assertEqual(hashlib.sha256(self.archive.read_bytes()).hexdigest(), self.digest)

    def test_build_rejects_links_and_collisions(self):
        (self.vendor / 'var/lib').symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, 'link'):
            self.assemble()
        self.assertFalse((self.root / 'finite-installer').exists())
        shutil.rmtree(self.work / 'finite-installer')
        (self.vendor / 'var/lib').unlink()
        (self.units / INSTALL['UNIT']).write_text('vendor')
        with self.assertRaises(FileExistsError):
            self.assemble()

    def test_default_and_retry(self):
        self.assemble()
        fail = self.seed / 'fail'
        fail.touch()
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.first_boot()
        self.assertEqual(error.exception.returncode, 19)
        fail.unlink()
        self.assertEqual(set(self.seed.iterdir()), {self.seed / 'provider', self.embedded})
        self.first_boot()
        self.assertFalse(self.embedded.exists())
        self.assertEqual((self.state / 'control/runtime.json').read_text(), '{"provider":"determinate"}')
        self.assertEqual((self.state / 'control/payload.sha256').read_text(), self.digest + '\n')
        self.assertTrue((self.state / 'control/provision-nix.sh').is_file())
        self.assertEqual((self.state / 'xps9350-webcam/README.md').read_text(), 'hardware')

    def test_community_and_malformed_selection(self):
        self.assemble()
        for value in ('', 'other\n', 'community\ndeterminate\n', 'community'):
            (self.seed / 'provider').write_text(value)
            with self.assertRaisesRegex(ValueError, 'selection'):
                self.first_boot()
            self.assertFalse(self.state.exists())
        (self.seed / 'provider').write_text('community\n')
        self.first_boot()
        self.assertEqual((self.state / 'control/runtime.json').read_text(), '{"provider":"community"}')
        self.assertFalse(self.embedded.exists())

    def test_refuses_tampered_linked_or_writable_payload_before_extraction(self):
        self.assemble()
        self.embedded.chmod(0o666)
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            self.first_boot()
        self.embedded.unlink()
        self.embedded.symlink_to(self.archive)
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            self.first_boot()
        self.embedded.unlink()
        self.embedded.write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.first_boot()
        self.assertFalse(self.state.exists())


if __name__ == '__main__':
    unittest.main()
