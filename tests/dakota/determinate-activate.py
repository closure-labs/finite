"""Exercise the installed generation transaction with an isolated store and fake systemd."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/dakota'))
import determinate_activate as transaction


class Activation(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.control = self.root / 'state/control'
        self.state = self.control.parent
        self.history = self.state / 'determinate-upgrades'
        self.store = self.root / 'nix'
        self.roots = self.store / 'var/nix/gcroots/finite-dakota-runtimes'
        self.units = self.root / 'units'
        self.override = self.units / 'finite-nix-daemon.service.d/50-finite-runtime.conf'
        self.helper = self.root / 'provision-nix.sh'
        for path in (self.control, self.roots, self.units):
            path.mkdir(parents=True)
        self.helper.touch()
        (self.control / 'ready').touch()
        (self.store / '.finite-provider').write_text('determinate\n')
        (self.units / transaction.SERVICE).write_text('original service\n')
        (self.roots / 'foundation').symlink_to('/nix/store/home')
        (self.store / 'user-data').write_text('user profile')
        self.enterContext(patch.multiple(transaction, STATE=self.state, STORE=self.store,
                                         UNITS=self.units, VERIFY=self.helper, PREPARE=self.root / 'uki'))
        self.foreign = set()
        lstat = Path.lstat

        def owned(path):
            # Emulate a root-owned hierarchy without changing the runner or
            # relaxing permissions on the files exercised by this fixture.
            fields = list(lstat(path))
            fields[4] = 1000 if path in self.foreign else 0
            if path in self.root.parents:
                fields[0] &= ~0o022
            return os.stat_result(fields)

        self.enterContext(patch.object(Path, 'lstat', owned))
        self.calls = []
        self.fail = set()
        self.enterContext(patch.object(subprocess, 'run', side_effect=self.command))
        self.pid = self.enterContext(patch.object(subprocess, 'check_output', return_value='184\n'))
        self.generation(self.control, '3.25.0')
        (self.control / 'runtime').write_text(self.runtime('3.25.0') + '\n')
        (self.state / 'runtime-bin').symlink_to(self.runtime('3.25.0') + '/bin')
        self.release = self.generation(self.root / 'release', '3.26.0')

    def runtime(self, version):
        return '/nix/store/' + 'a' * 32 + '-determinate-nix-' + version

    def generation(self, directory, version):
        directory.mkdir(exist_ok=True)
        companion = directory / 'determinate-nixd'
        companion.write_bytes(version.encode())
        receipt = directory / 'runtime.json'
        receipt.write_text(json.dumps({
            'schema': 1, 'runtime': self.runtime(version), 'version': version, 'provider': 'determinate',
            'binarySha256': 'c' * 64, 'librarySha256': 'd' * 64,
            'library': '/nix/store/' + 'b' * 32 + '-determinate-nix-store-' + version + '/lib/libnixstore.so',
            'companionSha256': hashlib.sha256(companion.read_bytes()).hexdigest(),
        }))
        return receipt, companion

    def command(self, args, **kwargs):
        self.assertTrue(kwargs['check'])
        self.assertEqual(kwargs['env']['PATH'], '/usr/bin:/bin')
        self.assertNotIn('BASH_ENV', kwargs['env'])
        if args[0] == 'systemctl':
            step = args[1]
            if step == 'stop':
                self.assertTrue((self.history / 'pending').exists())
                self.assertEqual(args[2:], [*transaction.SOCKETS, transaction.SERVICE])
            if step == 'start':
                self.assertEqual(args[2:], list(transaction.SOCKETS))
        elif args[0] == '/usr/bin/bash':
            self.assertEqual(args[4], self.helper)
            if 'check_provider_runtime' in args[2]:
                self.assertEqual(args[5:], ['184', self.control / 'runtime.json'])
                step = 'worker'
            else:
                self.assertIn('verify_runtime_files', args[2])
                step = 'verify'
        else:
            self.assertEqual(args, [self.state / 'runtime-bin/nix', 'store', 'info', '--store', 'daemon'])
            self.assertEqual(kwargs['env']['NIX_CONF_DIR'], str(self.control / 'config'))
            step = 'health'
        self.calls.append(step)
        if step in self.fail:
            self.fail.remove(step)
            raise subprocess.CalledProcessError(1, args)

    def installed(self, version):
        self.assertEqual((self.control / 'runtime').read_text(), self.runtime(version) + '\n')
        self.assertEqual(json.loads((self.control / 'runtime.json').read_bytes())['version'], version)
        self.assertEqual((self.control / 'determinate-nixd').read_text(), version)
        self.assertEqual((self.control / 'determinate-nixd').stat().st_mode & 0o777, 0o555)
        self.assertEqual(os.readlink(self.state / 'runtime-bin'), self.runtime(version) + '/bin')
        self.assertEqual(os.readlink(self.roots / 'finite-determinate-active'), self.runtime(version))
        self.assertEqual(os.readlink(self.roots / 'foundation'), '/nix/store/home')
        self.assertEqual((self.store / 'user-data').read_text(), 'user profile')
        self.assertEqual((self.units / transaction.SERVICE).read_text(), 'original service\n')
        self.assertFalse((self.history / 'pending').exists())

    def test_switch_checks_live_service_and_rollback_swaps_only_the_last_two(self):
        transaction.activate(*self.release)
        self.installed('3.26.0')
        self.assertEqual(self.calls, ['verify', 'verify', 'stop', 'daemon-reload', 'start', 'health', 'worker'])
        self.assertIn('ExecStart=\nExecStart=/.finite-nix/determinate-nixd --nix-bin '
                      '/var/lib/finite-nix/runtime-bin daemon', self.override.read_text())
        self.assertEqual(os.readlink(self.roots / 'finite-determinate-a'), self.runtime('3.25.0'))
        transaction.activate(*self.generation(self.root / 'later', '3.27.0'))
        self.installed('3.27.0')
        self.assertEqual(os.readlink(self.roots / 'finite-determinate-b'), self.runtime('3.26.0'))
        self.assertFalse(os.path.lexists(self.roots / 'finite-determinate-a'))
        transaction.rollback()
        self.installed('3.26.0')
        self.assertEqual(os.readlink(self.roots / 'finite-determinate-a'), self.runtime('3.27.0'))

    def test_failed_live_check_restores_files_original_unit_and_sockets(self):
        self.fail.add('worker')
        with self.assertRaises(subprocess.CalledProcessError):
            transaction.activate(*self.release)
        self.installed('3.25.0')
        self.assertFalse(self.override.exists())
        self.assertEqual(self.calls[-5:], ['stop', 'daemon-reload', 'start', 'health', 'worker'])
        with self.assertRaisesRegex(ValueError, 'No prior'):
            transaction.rollback()

    def test_interruption_leaves_a_retryable_snapshot_and_preserves_prior_rollback(self):
        transaction.activate(*self.release)
        self.fail.add('start')
        with patch.object(transaction, 'recover', side_effect=SystemExit), self.assertRaises(SystemExit):
            transaction.activate(*self.generation(self.root / 'later', '3.27.0'))
        (self.control / 'runtime').unlink()
        self.assertTrue(transaction.recover())
        self.installed('3.26.0')
        self.assertFalse(transaction.recover())
        transaction.rollback()
        self.installed('3.25.0')

    def test_declines_untrusted_or_incompatible_inputs_before_stopping_service(self):
        for path in (self.helper, self.control, self.units, self.roots, self.release[1]):
            self.foreign.add(path)
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'Unsafe'):
                transaction.activate(*self.release)
            self.foreign.clear()
        transaction.PREPARE.touch()
        with self.assertRaisesRegex(ValueError, 'Foundation UKI'):
            transaction.activate(*self.release)
        transaction.PREPARE.unlink()
        (self.store / '.finite-provider').write_text('community')
        with self.assertRaisesRegex(ValueError, 'Determinate installation'):
            transaction.activate(*self.release)
        (self.store / '.finite-provider').write_text('determinate')
        self.fail.add('verify')
        with self.assertRaises(subprocess.CalledProcessError):
            transaction.activate(*self.release)
        self.release[1].write_bytes(b'other')
        with self.assertRaisesRegex(ValueError, 'companion'):
            transaction.activate(*self.release)
        self.assertNotIn('stop', self.calls)

    def test_tampered_previous_receipt_cannot_change_active_generation(self):
        transaction.activate(*self.release)
        self.calls.clear()
        receipt = self.history / 'a/runtime.json'
        data = json.loads(receipt.read_bytes())
        data['library'] = '/nix/store/../other'
        receipt.chmod(0o644)
        receipt.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'runtime receipt'):
            transaction.rollback()
        self.assertNotIn('stop', self.calls)
        self.installed('3.26.0')

    def test_unrelated_drop_in_and_invalid_journal_are_never_replaced(self):
        self.override.parent.mkdir()
        self.override.write_text('custom')
        with self.assertRaisesRegex(ValueError, 'override'):
            transaction.activate(*self.release)
        self.assertEqual(self.override.read_text(), 'custom')
        (self.history / 'pending').write_text('../other')
        with self.assertRaisesRegex(ValueError, 'journal'):
            transaction.rollback()
        self.assertNotIn('stop', self.calls)


if __name__ == '__main__':
    unittest.main()
