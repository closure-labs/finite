"""Ensure the manager uses the image's native mount and a per-account environment."""
from configparser import ConfigParser
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[2]
ENVIRONMENT = runpy.run_path(str(ROOT / 'files/dakota/iso/90-finite-nix'))['environment']
MOUNT_UNIT = ROOT / 'experiments/dakota-foundation/native/nix.mount'


def user(uid=1000, name='ada', home='/var/home/ada', shell='/bin/bash'):
    return SimpleNamespace(pw_uid=uid, pw_name=name, pw_dir=home, pw_shell=shell)


class SessionMount(unittest.TestCase):
    def test_system_mount_is_a_bind_of_the_existing_store(self):
        config = ConfigParser(strict=False)
        config.read(MOUNT_UNIT)
        self.assertEqual(dict(config['Mount']), dict(what='/var/home/nix', where='/nix',
                                                     type='none', options='bind,nosuid,nodev'))
        self.assertIn('ConditionPathIsSymbolicLink=!/var/home/nix', MOUNT_UNIT.read_text())
        for marker in ('/var/lib/finite-nix/control/runtime.json', '/var/home/nix/.finite-provider'):
            self.assertIn('ConditionPathExists=' + marker, MOUNT_UNIT.read_text())

    def test_login_manager_and_service_users_get_no_nix_environment(self):
        for account in (user(0), user(900), user(61126), user(name='gdm'), user(name='live'),
                        user(name='gdm-greeter'), user(name='gnome-initial-setup'),
                        user(name='gdm-greeter1'), user(name='gdm-greeter-2'), user(home='/srv/svc'),
                        user(30001, 'nixbld-1'), user(shell='/usr/bin/false'),
                        user(shell='/usr/sbin/nologin'), user(home='/run/gdm')):
            with self.subTest(account=account):
                self.assertEqual(ENVIRONMENT(account, '/usr/bin'), {})

    def test_desktop_paths_use_the_real_home_and_preserve_vendor_path(self):
        for home in ('/var/home/ada', '/home/ada'):
            env = ENVIRONMENT(user(home=home), '/usr/local/bin:/usr/bin')
            self.assertEqual(env['NIX_REMOTE'], 'daemon')
            self.assertEqual(env['NIX_CONF_DIR'], '/var/lib/finite-nix/control/config')
            self.assertEqual(env['PATH'].split(':'), ['/usr/local/bin', '/usr/bin',
                                                      '/var/lib/finite-nix/runtime-bin', home + '/.nix-profile/bin',
                                                      '/var/lib/finite-nix/home-tools/bin', '/var/lib/finite-nix/bin'])
        self.assertEqual(ENVIRONMENT(user(), '/usr/bin\nEXTRA=1'), {})
        self.assertEqual(ENVIRONMENT(user(home='/home/ada\nEXTRA=1'), '/bin'), {})


if __name__ == '__main__':
    unittest.main()
