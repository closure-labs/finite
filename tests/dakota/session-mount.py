"""Ensure the manager uses the image's native mount and a per-account environment."""
from configparser import ConfigParser
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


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
                self.assertEqual(ENVIRONMENT(account, '/usr/bin', '/usr/share'), {})

    def test_desktop_paths_use_the_real_home_and_preserve_vendor_path(self):
        for home in ('/var/home/ada', '/home/ada'):
            env = ENVIRONMENT(user(home=home), '/usr/local/bin:/usr/bin')
            self.assertEqual(env['NIX_REMOTE'], 'daemon')
            self.assertEqual(env['NIX_CONF_DIR'], '/var/lib/finite-nix/control/config')
            self.assertEqual(env['XDG_DATA_DIRS'].split(':'), [home + '/.local/state/nami/profile/share',
                                                               home + '/.nix-profile/share',
                                                               '/usr/local/share', '/usr/share'])
            self.assertEqual(env['PATH'].split(':'), ['/usr/local/bin', '/usr/bin',
                                                      '/var/lib/finite-nix/runtime-bin', home + '/.nix-profile/bin',
                                                      home + '/.local/state/nami/profile/bin',
                                                      '/var/lib/finite-nix/home-tools/bin', '/var/lib/finite-nix/bin'])
        self.assertEqual(ENVIRONMENT(user(), '/usr/bin\nEXTRA=1'), {})
        self.assertEqual(ENVIRONMENT(user(), '/usr/bin', '/usr/share\nEXTRA=1'), {})
        self.assertEqual(ENVIRONMENT(user(home='/home/ada\nEXTRA=1'), '/bin'), {})

    def test_generator_preserves_flatpak_and_repairs_a_partial_environment_once(self):
        original = '/var/home/ada/.local/share/flatpak/exports/share:/var/lib/flatpak/exports/share:/usr/share'
        env = ENVIRONMENT(user(), '/usr/bin:/var/lib/finite-nix/runtime-bin', original)
        self.assertEqual(env['XDG_DATA_DIRS'], '/var/home/ada/.local/state/nami/profile/share:'
                         '/var/home/ada/.nix-profile/share:' + original)
        self.assertEqual(env['PATH'].split(':').count('/var/lib/finite-nix/runtime-bin'), 1)
        self.assertIn('/var/home/ada/.nix-profile/bin', env['PATH'].split(':'))
        self.assertEqual(ENVIRONMENT(user(), env['PATH'], env['XDG_DATA_DIRS']), env)

    def test_first_login_uses_selected_runtime_and_nami_paths_for_both_providers(self):
        environment = runpy.run_path(str(ROOT / 'files/dakota/iso/home-first-login'))['environment']
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'control').mkdir()
            (base / 'control/ready').touch()
            for provider, name in [('community', 'nix'), ('determinate', 'determinate-nix')]:
                runtime = f'/nix/store/{"a" * 32}-{name}-1.2.3'
                (base / '.finite-provider').write_text(provider)
                (base / 'control/runtime').write_text(runtime)
                with (self.subTest(provider=provider), patch.object(Path, 'samefile', return_value=True),
                      patch.dict(environment.__globals__, STATE=base, STORE=base),
                      patch.dict(os.environ, {'XDG_DATA_DIRS': '/vendor/share'}, clear=True)):
                    environment(user())
                    expected = ENVIRONMENT(user(), f'{runtime}/bin:/var/lib/finite-nix/home-tools/bin:/usr/bin:/bin',
                                           '/vendor/share')
                    self.assertEqual(dict(os.environ), expected)
                    self.assertIn('/var/home/ada/.local/state/nami/profile/bin', os.environ['PATH'].split(':'))
                    self.assertIn('/var/home/ada/.local/state/nami/profile/share', os.environ['XDG_DATA_DIRS'].split(':'))

    def test_shell_and_generator_agree_before_a_profile_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = '/home/ada'
            (root / 'control').mkdir()
            (root / 'control/foundation.json').write_text('{}')
            for bindir in ('bin', 'runtime-bin'):
                (root / bindir).mkdir()
                binary = root / bindir / 'nix'
                binary.touch(mode=0o755)
            # Relocate the installed-state checks. Source the real profile
            # fragment twice, as a login followed by an interactive shell.
            fragment = (ROOT / 'files/dakota/iso/finite-nix.sh').read_text()
            fragment = fragment.replace('/var/lib/finite-nix', directory)
            fragment = fragment.replace('/nix -ef /var/home/nix', f'{root} -ef {root}')
            partial = f'/usr/bin:{root}/runtime-bin'
            for enabled in (True, False):
                script = root / 'finite-nix.sh'
                script.write_text(fragment.replace('/etc/finite-nix/90-finite-nix --check-user',
                                                    'true' if enabled else 'false'))
                for data in ('', '/var/lib/flatpak/exports/share:/usr/share'):
                    with self.subTest(enabled=enabled, data=data):
                        result = subprocess.check_output(
                            ['/usr/bin/bash', '--noprofile', '--norc', '-euc',
                             'source "$1"; source "$1"; printenv PATH XDG_DATA_DIRS', 'test', str(script)],
                            env=dict(PATH=partial, HOME=home, XDG_DATA_DIRS=data), text=True)
                        expected = ENVIRONMENT(user(home=home), '/usr/bin:/var/lib/finite-nix/runtime-bin', data)
                        self.assertEqual(result.splitlines(), [
                            expected['PATH'].replace('/var/lib/finite-nix', directory) if enabled else partial,
                            expected['XDG_DATA_DIRS'] if enabled else data,
                        ])


if __name__ == '__main__':
    unittest.main()
