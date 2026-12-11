"""Exercise Chromium's browser-wide IPU setting without opening a user's profile."""

import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import socket
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / 'files/system/usr/libexec/finite/configure-ipu-chromium'
helper = runpy.run_path(str(SCRIPT))
enabled = helper['ENABLED']


class IpuChromium(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home)}, clear=True))
        self.stock = self.home / '.config/chromium'
        self.ungoogled = self.stock.with_name('ungoogled-chromium')

    def run_helper(self, uid=1000):
        with patch('os.geteuid', return_value=uid):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return helper['main']()

    def write_state(self, root, state):
        root.mkdir(parents=True, exist_ok=True)
        path = root / 'Local State'
        path.write_text(json.dumps(state))
        return path

    def test_new_roots_and_named_profiles(self):
        self.assertEqual(self.run_helper(), 0)
        for root in (self.stock, self.ungoogled):
            path = root / 'Local State'
            self.assertEqual(json.loads(path.read_text()), {'browser': {'enabled_labs_experiments': [enabled]}})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            # The browser-wide flag also applies to profiles Chromium creates later.
            self.assertEqual(list(root.iterdir()), [path])

    def test_updates_only_camera_and_leaves_running_enabled_root_untouched(self):
        state = {'profile': {'info_cache': {'Default': {}, 'Profile 1': {}}},
                 'browser': {'enabled_labs_experiments': ['first', enabled[:-1] + '2', 'second'],
                             'unrelated': True}, 'other': [42]}
        path = self.write_state(self.stock, state)
        path.chmod(0o640)
        profile = self.stock / 'Profile 1'
        profile.mkdir()
        prefs = profile / 'Preferences'
        prefs.write_text('{"unrelated":true}')
        self.assertEqual(self.run_helper(), 0)
        state['browser']['enabled_labs_experiments'] = ['first', 'second', enabled]
        self.assertEqual(json.loads(path.read_text()), state)
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(prefs.read_text(), '{"unrelated":true}')
        old_stat = path.stat()
        (self.stock / 'SingletonLock').symlink_to(f'{socket.gethostname()}-{os.getpid()}')
        self.assertEqual(helper['configure'](self.stock), 'already enabled')
        self.assertEqual(path.stat().st_ctime_ns, old_stat.st_ctime_ns)

    def test_active_and_remote_locks_then_dead_local_lock(self):
        path = self.write_state(self.stock, {'other': 42})
        lock = self.stock / 'SingletonLock'
        for target in (f'{socket.gethostname()}-{os.getpid()}', 'other-host-123', 'unknown'):
            lock.symlink_to(target)
            self.assertIn('deferred', helper['configure'](self.stock))
            self.assertEqual(json.loads(path.read_text()), {'other': 42})
            lock.unlink()
        lock.symlink_to(f'{socket.gethostname()}-999999999')
        self.assertEqual(helper['configure'](self.stock), 'enabled')
        self.assertTrue(lock.is_symlink())

    def test_directory_overrides(self):
        xdg = self.home / 'xdg'
        chrome = self.home / 'chrome'
        alternate = self.home / 'alternate'
        with patch.dict(os.environ, {'XDG_CONFIG_HOME': str(xdg), 'CHROME_CONFIG_HOME': str(chrome)}):
            self.assertEqual(list(helper['data_roots']()), [chrome / 'chromium', xdg / 'ungoogled-chromium'])
            with patch.dict(os.environ, {'CHROME_USER_DATA_DIR': str(alternate)}):
                self.assertEqual(self.run_helper(), 0)
                self.assertTrue((alternate / 'Local State').is_file())
                self.assertTrue((xdg / 'ungoogled-chromium/Local State').is_file())
                self.assertFalse(chrome.exists())

    def test_invalid_state_left_intact_and_other_variant_still_configured(self):
        for state in ([], {'browser': []}, {'browser': {'enabled_labs_experiments': 'unexpected'}},
                      {'browser': {'enabled_labs_experiments': [7]}}):
            with self.subTest(state=state):
                path = self.write_state(self.stock, state)
                original = path.read_bytes()
                self.assertEqual(self.run_helper(), 1)
                self.assertEqual(path.read_bytes(), original)
        path.write_bytes(b'{invalid')
        self.assertEqual(self.run_helper(), 1)
        self.assertEqual(path.read_bytes(), b'{invalid')
        self.assertTrue((self.ungoogled / 'Local State').is_file())

    def test_symlinked_root_and_local_state(self):
        outside = self.home / 'elsewhere'
        outside.mkdir()
        self.stock.parent.mkdir()
        self.stock.symlink_to(outside)
        self.ungoogled.mkdir()
        (self.ungoogled / 'Local State').symlink_to(outside / 'target')
        self.assertEqual(self.run_helper(), 1)
        self.assertEqual(json.loads((outside / 'Local State').read_text())['browser']['enabled_labs_experiments'], [enabled])
        self.assertFalse((outside / 'target').exists())
        self.assertTrue((self.ungoogled / 'Local State').is_symlink())

    def test_refuses_root_without_creating_either_directory(self):
        self.assertEqual(self.run_helper(uid=0), 1)
        self.assertFalse(self.stock.parent.exists())


if __name__ == '__main__':
    unittest.main()
