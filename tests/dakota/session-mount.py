"""Guard the installed user-manager mount contract for the signed stock OS."""
from pathlib import Path
import shlex
import unittest


ROOT = Path(__file__).resolve().parents[2]
DROP_IN = ROOT / 'files/dakota/iso/50-finite-nix.conf'


class SessionMount(unittest.TestCase):
    def setUp(self):
        # Read all repeated BindPaths directives. An empty directive resets
        # previously inherited policy, so reject resets here as well.
        lines = [s.strip() for s in DROP_IN.read_text().splitlines()
                 if s.strip() and not s.lstrip().startswith('#')]
        self.assertEqual(lines.pop(0), '[Service]')
        self.settings = {}
        for line in lines:
            key, sep, value = line.partition('=')
            self.assertTrue(sep and value)
            self.settings.setdefault(key, []).extend(shlex.split(value))

    def test_login_keeps_the_vendor_manager_and_security_context(self):
        # No replacement executable, privilege changes, private PID/user
        # namespaces or changes to Dakota's PAM setup.
        self.assertEqual(self.settings.keys(),
                         {'TemporaryFileSystem', 'BindReadOnlyPaths', 'BindPaths', 'Environment'})
        self.assertEqual(self.settings['TemporaryFileSystem'], ['/:ro,mode=0755'])
        self.assertCountEqual(self.settings['Environment'],
                              ['NIX_REMOTE=daemon', 'NIX_CONF_DIR=/var/lib/finite-nix/control/config'])

    def test_store_and_host_paths_remain_distinct(self):
        # Match the top-level aliases in the pinned Dakota image. The real
        # store must be mounted at /nix, with the host /var still visible.
        self.assertCountEqual(self.settings['BindReadOnlyPaths'],
                              ['/usr', '/usr/bin:/bin', '/usr/bin:/sbin', '/usr/lib:/lib', '/usr/lib64:/lib64'])
        self.assertCountEqual(self.settings['BindPaths'], [
            '/dev', '/proc', '/sys', '/run', '/tmp', '/var', '/etc', '/home', '/root',
            '-/boot', '-/snap', '-/sysroot', '-/sysroot/ostree:/ostree',
            '-/var/mnt:/mnt', '-/var/opt:/opt', '-/var/srv:/srv', '-/var/home/nix:/nix',
        ])


if __name__ == '__main__':
    unittest.main()
