"""Exercise provider handoff without invoking systemd or touching a host store."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import finite_nix_kit as kits


def write(path, data=''):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)


class Kit(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.kit = root / 'nix-provisioning'
        self.enterContext(patch.multiple(kits, STATE=root / 'state', CONTROL=root / 'state/control',
                                         STORE=root / 'store', UNITS=root / 'units', LOCAL=root / 'local/command',
                                         PREPARE=root / 'usr/libexec/finite-nix-prepare-executables'))
        self.command = self.enterContext(patch.object(kits, '_run', side_effect=self.run_fake))
        self.states = {'MainPID': '119', 'NeedDaemonReload': 'no', 'ActiveState': 'inactive'}
        self.override = None

    def run_fake(self, *args):
        if args[0] == kits.STATE / 'runtime-bin/nix':
            self.states['MainPID'] = '119'
        if args[:3] == ('systemctl', 'show', '-P'):
            prop, unit = args[3:]
            if prop == 'FragmentPath':
                return str(kits.UNITS / unit)
            if prop == 'DropInPaths':
                return str(self.override) if unit == kits.SERVICE and self.override else ''
            return self.states[prop]
        return ''

    def provision(self, provider='determinate', target='3.25.1', same=False):
        self.provider = provider
        determinate = provider == 'determinate'
        package = 'determinate-nix' if determinate else 'nix'
        self.payload = kits._payload(self.kit, provider)
        self.old = '/nix/store/' + 'a' * 32 + '-' + package + '-3.25.0'
        self.new = self.old if same else '/nix/store/' + 'b' * 32 + '-' + package + '-' + target
        for directory, runtime, companion in (
                (kits.CONTROL, self.old, kits.CONTROL / 'determinate-nixd'),
                (self.payload, self.new, self.kit / 'usr/bin/determinate-nixd')):
            version = runtime.rsplit('-', 1)[-1]
            receipt = dict(schema=1, provider=provider, version=version, runtime=runtime,
                           library=f'/nix/store/{"c" * 32}-{package}-store-{version}/lib/libnixstore.so',
                           binarySha256='d' * 64, librarySha256='e' * 64)
            if determinate:
                write(companion, runtime)
                receipt['companionSha256'] = hashlib.sha256(companion.read_bytes()).hexdigest()
            write(directory / 'runtime', runtime + '\n')
            write(directory / 'runtime.json', json.dumps(receipt))
        (kits.STATE / 'runtime-bin').symlink_to(self.old + '/bin')
        write(kits.STORE / '.finite-provider', provider + '\n')
        write(self.payload / 'provider', provider + '\n')
        write(kits.CONTROL / 'ready')
        write(kits.CONTROL / 'config/finite-host.conf', 'sandbox = true')
        write(self.kit / 'host.conf', 'sandbox = true')
        write(self.kit / 'nix-seed.sh')
        write(self.kit / 'provision-nix-namespace.sh')
        write(self.kit / 'xps9350-webcam/install.sh')
        write(self.kit / 'xps9350-webcam/finite-ipu7.der')
        write(self.kit / 'xps9350-webcam/intel_cvs.ko')
        upgrade = self.kit / 'upgrader/scripts/dakota/determinate_upgrade.py'
        write(upgrade)
        upgrade.chmod(0o755)
        script = (ROOT / 'scripts/dakota/provision-nix.sh').read_text()
        write(self.kit / 'provision-nix.sh', script)
        sockets = 'finite-nix-daemon.socket' + (' finite-nix-companion.socket' if determinate else '')
        daemon = (f'/.finite-nix/determinate-nixd --nix-bin {self.old}/bin daemon'
                  if determinate else self.old + '/bin/nix-daemon')
        # Render the reviewed installer fixtures without executing the installer.
        for unit in [*sockets.split(), kits.SERVICE]:
            text = script.split(f'cat > "$units/{unit}" <<UNIT\n')[1].split('\nUNIT\n')[0]
            write(kits.UNITS / unit, text.replace('$provider', provider).replace('$data', '/var/home/nix')
                  .replace('$rootfs', '/var/lib/finite-nix/rootfs').replace('$control', '/var/lib/finite-nix/control')
                  .replace('${sockets[*]}', sockets).replace('${resolver_bind}', '').replace('$daemon', daemon) + '\n')

    def prepare(self):
        return kits.prepare(self.kit, self.provider)

    def test_determinate_kit_is_prepared_without_writes_to_live_paths(self):
        self.provision()
        files = self.prepare()
        self.assertTrue(kits.restart_needed(files))
        self.assertEqual(files[kits.STATE / 'runtime-bin'], self.new + '/bin')
        self.assertEqual(files[kits.LOCAL], str(kits.STATE / 'bin/determinate-nixd'))
        self.assertEqual(files[kits.CONTROL / 'determinate-nixd'], (self.kit / 'usr/bin/determinate-nixd', 0o555))
        self.assertEqual(files[kits.STATE / 'upgrader/scripts/dakota/determinate_upgrade.py'][1], 0o755)
        self.assertIn(kits.STATE / 'xps9350-webcam/install.sh', files)
        self.assertNotIn(kits.STATE / 'xps9350-webcam/finite-ipu7.der', files)
        self.assertNotIn(kits.STATE / 'xps9350-webcam/intel_cvs.ko', files)
        unit = kits.UNITS / kits.SERVICE
        self.assertIn(self.new, files[unit][0].read_text())
        self.assertIn(self.old, unit.read_text())
        self.assertEqual(os.readlink(kits.STATE / 'runtime-bin'), self.old + '/bin')
        self.assertTrue(any('check_provider_runtime' in call.args for call in self.command.call_args_list))

    def test_community_same_version_rebuild_does_not_install_determinate(self):
        self.provision('community', target='3.25.0')
        files = self.prepare()
        self.assertTrue(kits.restart_needed(files))
        self.assertNotIn(kits.LOCAL, files)
        self.assertFalse(any('determinate' in str(path) for path in files))
        self.assertIn('ExecStart=' + self.new + '/bin/nix-daemon', files[kits.UNITS / kits.SERVICE][0].read_text())

    def test_unchanged_runtime_and_modified_host_config(self):
        self.provision(same=True)
        write(kits.CONTROL / 'config/nix.custom.conf', 'personal configuration')
        write(kits.CONTROL / 'provision-nix.sh', 'old installer helper')
        files = self.prepare()
        self.assertNotIn(kits.CONTROL / 'runtime.json', files)
        self.assertFalse(kits.restart_needed(files))
        self.assertNotIn(kits.CONTROL / 'config/nix.custom.conf', files)
        self.assertEqual(files[kits.CONTROL / 'provision-nix.sh'], (self.kit / 'provision-nix.sh', 0o400))
        write(kits.CONTROL / 'config/finite-host.conf', 'local host policy')
        with self.assertRaisesRegex(ValueError, 'finite-host.conf'):
            self.prepare()

    def test_socket_activation_only_for_idle_daemon(self):
        self.provision(same=True)
        ping = (kits.STATE / 'runtime-bin/nix', 'store', 'info', '--store', 'daemon')
        self.prepare()
        self.assertNotIn(ping, [call.args for call in self.command.call_args_list])
        self.states['MainPID'] = '0'
        self.prepare()
        self.assertEqual([call.args for call in self.command.call_args_list].count(ping), 1)

    def test_reject_uki_before_talking_to_daemon(self):
        self.provision()
        write(kits.PREPARE)
        with self.assertRaises(ValueError):
            self.prepare()
        self.command.assert_not_called()

    def test_preserve_installed_upgrader_override_and_unrelated_local_command(self):
        self.provision()
        self.override = kits.UNITS / (kits.SERVICE + '.d/50-finite-runtime.conf')
        write(self.override, kits.OVERRIDE)
        write(kits.LOCAL, 'another command')
        files = self.prepare()
        self.assertNotIn(kits.LOCAL, files)
        self.assertNotIn(kits.UNITS / kits.SERVICE, files)
        self.assertIn(kits.STATE / 'runtime-bin', files)
        write(self.override, 'unexpected')
        with self.assertRaisesRegex(ValueError, 'override'):
            self.prepare()

    def test_independent_runtime_upgrade_is_never_downgraded(self):
        self.provision(target='3.24.9')
        with self.assertRaisesRegex(ValueError, 'downgrade'):
            self.prepare()

    def test_provider_companion_and_unit_conflicts(self):
        self.provision()
        for path in (self.payload / 'provider', kits.CONTROL / 'determinate-nixd',
                     self.kit / 'usr/bin/determinate-nixd', kits.UNITS / kits.SERVICE):
            with self.subTest(path=path):
                previous = path.read_bytes()
                write(path, 'unexpected')
                with self.assertRaises(ValueError):
                    self.prepare()
                path.write_bytes(previous)
        self.override = '/run/systemd/system/unexpected.conf'
        with self.assertRaisesRegex(ValueError, 'unexpected loaded'):
            self.prepare()

    def test_seed_only_while_stopped_then_verify_running_daemon(self):
        self.provision()
        kits.stop(self.provider)
        self.assertEqual(self.command.call_args.args, ('systemctl', 'stop', 'finite-nix-daemon.socket',
                                                       kits.COMPANION, kits.SERVICE))
        self.states['ActiveState'] = 'active'
        with self.assertRaisesRegex(ValueError, 'still active'):
            kits.seed(self.kit, self.provider)
        self.states['ActiveState'] = 'inactive'
        kits.seed(self.kit, self.provider)
        kits.start(self.provider)
        calls = [entry.args for entry in self.command.call_args_list]
        self.assertEqual(calls.count((kits.CONTROL / 'provision-nix-namespace.sh', 'seed', self.payload)), 1)
        self.assertIn((kits.STATE / 'runtime-bin/nix', 'store', 'info', '--store', 'daemon'), calls)
        self.assertEqual(calls[-1][-3:], ('check_provider_runtime', '119', kits.CONTROL / 'runtime.json'))


if __name__ == '__main__':
    unittest.main()
