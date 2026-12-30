#!/usr/bin/env python3
"""Exercise the standalone handoff entirely under a fake filesystem root."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import finite_system_manager as manager


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def link(path, target):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    path.symlink_to(target)


class Handoff(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.profile = self.root / 'nix/store/reviewed-system-manager'
        self.pin = str(self.profile)
        self.state = self.root / manager._STATE
        self.nami = self.root / manager._NAMI
        self.enterContext(patch.multiple(manager, _ROOT=self.root, _OWNER=os.getuid(), STANDALONE=self.pin))
        self.enterContext(patch.object(manager.shutil, 'which', return_value=None))
        self.run_command = self.enterContext(patch.object(manager.subprocess, 'run', side_effect=self.command))
        self.stopped_status = 3

    def provision(self):
        link(self.root / manager._CURRENT, self.profile)
        registered = self.root / manager._PROFILE
        link(registered, 'system-manager-1-link')
        link(registered.parent / registered.readlink(), self.profile)
        static = self.profile / 'static'
        config = self.profile / 'userborn.json'
        write(config, '{}')
        link(self.root / manager._USERBORN, config)
        self.units = {}
        for unit in ('nami-daemon.service', 'userborn.service'):
            source = self.profile / unit
            write(source, f'ExecStart=/bin/userborn {config} /etc\n' if unit == 'userborn.service' else '')
            self.units[unit] = {'storePath': str(source), 'masked': False}
            link(static / 'systemd/system' / unit, source)
        link(static / 'systemd/system/system-manager.target.wants/nami-daemon.service',
             '../nami-daemon.service')
        rules = ''
        for name in ('opengl-driver', 'opengl-driver-32'):
            rules += f'L+ /run/{name} - - - - {self.profile / name}\n'
            link(self.root / 'run' / name, self.profile / name)
        write(static / 'tmpfiles.d/00-system-manager.conf', rules)
        write(self.profile / 'services/services.json', json.dumps(self.units))
        write(self.profile / 'etcFiles/etcFiles.json', json.dumps({'staticEnv': str(static)}))
        self.links = {'/etc/' + str(path.relative_to(static)): path.resolve()
                      for path in static.rglob('*') if path.is_file()}
        self.activate()

    def activate(self):
        for path, target in self.links.items():
            link(self.root / path[1:], target)
        write(self.root / 'etc/passwd', 'root:x:0:0::/root:/run/system-manager/sw/bin/bash\n')
        write(self.state, json.dumps({'version': 1, 'services': self.units,
                                      'fileTree': {'files': list(self.links), 'backedUpFiles': []}}))

    def command(self, argv, *, check, env, stdin, stdout, stderr):
        self.assertEqual((stdin, stdout, stderr), (subprocess.DEVNULL,) * 3)
        if argv == ['/usr/bin/systemctl', 'is-active', '--quiet', *sorted(self.units)]:
            self.assertFalse(check)
            return subprocess.CompletedProcess(argv, self.stopped_status)
        self.assertTrue(check)
        if argv[0].endswith('/system-manager-engine'):
            self.assertEqual(argv, [self.pin + '/bin/system-manager-engine', 'deactivate',
                                    '--store-path', self.pin])
            self.assertEqual(env['PATH'], '/usr/bin:/bin')
            for path in self.links:
                (self.root / path[1:]).unlink()
            write(self.root / 'etc/passwd', 'root:x:0:0::/root:/bin/bash\n')
            write(self.state, json.dumps({'version': 0, 'services': {},
                                          'fileTree': {'files': [], 'backedUpFiles': []}}))
        elif argv == [self.pin + '/bin/activate']:
            self.activate()
        else:
            self.assertIn(argv, ([self.pin + '/bin/register-profile'],
                                 ['/usr/bin/systemctl', 'is-active', '--quiet', 'nami-daemon.service']))

    def test_no_standalone_or_already_native(self):
        self.assertFalse(manager.detect(self.pin))
        link(self.nami, '../../finite-nix/nami-daemon.service')
        self.assertFalse(manager.detect(self.pin))
        link(self.nami, '/foreign/nami')
        with self.assertRaises(ValueError):
            manager.deactivate(self.pin)
        self.run_command.assert_not_called()

    def test_handoff_and_restore_preserve_historical_generation(self):
        self.provision()
        self.assertTrue(manager.detect(self.pin))
        manager.deactivate(self.pin)
        manager.deactivate(self.pin)
        self.assertEqual(self.run_command.call_count, 2)
        self.assertTrue((self.root / manager._PROFILE).samefile(self.profile))
        link(self.nami, '../../finite-nix/nami-daemon.service')
        self.assertFalse(manager.detect(self.pin))
        with self.assertRaises(ValueError):
            manager.restore(self.pin)
        self.nami.unlink()
        manager.restore(self.pin)
        self.assertTrue(manager.detect(self.pin))
        self.assertEqual(self.run_command.call_args_list[2].args[0], [self.pin + '/bin/register-profile'])

    def test_empty_state_alone_cannot_confirm_stopped_services(self):
        self.provision()
        for self.stopped_status in (0, 1):
            with self.assertRaisesRegex(ValueError, 'cannot confirm'):
                manager.deactivate(self.pin)
            manager.restore(self.pin)

    def test_fail_closed_on_foreign_paths(self):
        self.provision()
        with self.assertRaises(ValueError):
            manager.deactivate('/nix/store/other-system-manager')
        for name in (manager._CURRENT, manager._PROFILE, manager._USERBORN, manager._NAMI,
                     manager._GRAPHICS, 'run/opengl-driver-32'):
            with self.subTest(name=name):
                path = self.root / name
                target = path.readlink()
                link(path, '/foreign')
                with self.assertRaises(ValueError):
                    manager.deactivate(self.pin)
                link(path, target)
        self.state.chmod(0o666)
        with self.assertRaises(ValueError):
            manager.deactivate(self.pin)
        self.run_command.assert_not_called()

    def test_extra_enablement_or_override_survives(self):
        self.provision()
        for name in ('etc/systemd/system/multi-user.target.wants/nami-daemon.service',
                     'etc/systemd/system/nami-daemon.service.d', 'etc/tmpfiles.d/nami.conf'):
            with self.subTest(name=name):
                path = self.root / name
                link(path, '/foreign')
                with self.assertRaises(ValueError):
                    manager.deactivate(self.pin)
                self.assertEqual(os.readlink(path), '/foreign')
                path.unlink()
        self.run_command.assert_not_called()

    def test_refuse_unrelated_manager_state_even_during_recovery(self):
        self.provision()
        for field in ('files', 'backedUpFiles', 'services'):
            with self.subTest(field=field):
                self.activate()
                state = json.loads(self.state.read_text())
                if field == 'services':
                    state['services']['local.service'] = {'masked': False}
                else:
                    state['fileTree'][field].append('/etc/unrelated')
                write(self.state, json.dumps(state))
                for action in (manager.deactivate, manager.restore):
                    with self.assertRaises(ValueError):
                        action(self.pin)
        self.run_command.assert_not_called()

    def test_preserve_local_accounts_and_shells(self):
        self.provision()
        with patch.object(manager.shutil, 'which', return_value='/usr/bin/userborn'):
            with self.assertRaisesRegex(ValueError, 'Userborn'):
                manager.deactivate(self.pin)
        write(self.root / 'etc/passwd', 'person:x:1000:1000::/home/person:/run/system-manager/sw/bin/zsh\n')
        with self.assertRaisesRegex(ValueError, 'custom login shell'):
            manager.deactivate(self.pin)
        self.run_command.assert_not_called()

    def test_partial_deactivation_with_stale_or_partial_state(self):
        self.provision()
        for updated_state in (False, True):
            self.nami.unlink()
            if updated_state:
                state = json.loads(self.state.read_text())
                state['fileTree']['files'].remove('/' + manager._NAMI)
                state['version'] = 0
                write(self.state, json.dumps(state))
            with self.assertRaises(ValueError):
                manager.detect(self.pin)
            manager.restore(self.pin)
            self.assertTrue(manager.detect(self.pin))

    def test_failed_deactivation_leaving_profile_active(self):
        self.provision()
        for failure in (None, subprocess.CalledProcessError(1, 'deactivate')):
            self.run_command.side_effect = failure
            with self.assertRaises(subprocess.CalledProcessError if failure else ValueError):
                manager.deactivate(self.pin)
            self.run_command.side_effect = self.command
            manager.restore(self.pin)
            self.assertTrue(manager.detect(self.pin))


if __name__ == '__main__':
    unittest.main()
