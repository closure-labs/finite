"""Check stable selection, installer handoff and failure boundaries without a live daemon."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/dakota'))
import determinate_upgrade as updater


class Upgrade(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(updater, 'STATE', self.work))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.current = dict(version='4.8.9', provider='determinate', schema=1,
                            binarySha256='b' * 64, librarySha256='c' * 64, companionSha256='d' * 64,
                            library='/nix/store/' + 'b' * 32 + '-determinate-nix-store-4.8.9/lib/libnixstore.so',
                            runtime='/nix/store/' + 'a' * 32 + '-determinate-nix-4.8.9')
        self.latest = self.enterContext(patch.object(updater.stable, 'latest', return_value='4.8.10'))
        self.resolve = self.enterContext(patch.object(updater.stable, 'resolve', return_value={'version': '4.8.10'}))
        self.activate = self.enterContext(patch.object(updater.transaction, 'activate'))

    def test_check_and_already_current_do_not_build_or_stop_the_service(self):
        updater.upgrade(self.current, True)
        self.latest.return_value = self.current['version']
        updater.upgrade(self.current, False)
        self.resolve.assert_not_called()
        self.activate.assert_not_called()

    def test_prerelease_downgrade_and_disagreement_are_never_activated(self):
        for target in ('4.8.9-rc1', '4.8.8', '4.9.0'):
            self.latest.return_value = target
            with self.subTest(target=target), self.assertRaises(ValueError):
                updater.upgrade(self.current, False)
        self.activate.assert_not_called()

    def test_failed_build_preserves_running_generation(self):
        with patch.object(updater, 'build', side_effect=subprocess.CalledProcessError(1, 'nix')):
            with self.assertRaises(subprocess.CalledProcessError):
                updater.upgrade(self.current, False)
        self.activate.assert_not_called()
        self.assertEqual(list(self.work.iterdir()), [])

    def test_one_release_and_gc_root_survive_until_the_switch(self):
        def build(work, release, current):
            self.assertEqual(release, self.resolve.return_value)
            self.assertEqual(current, self.current)
            (work / 'result').mkdir()
            return work / 'result/runtime.json'

        def activate(receipt, companion):
            self.assertTrue(receipt.parent.is_dir())
            self.assertEqual(receipt.parents[1] / 'determinate-nixd', companion)

        self.activate.side_effect = activate
        with patch.object(updater, 'build', side_effect=build):
            updater.upgrade(self.current, False)
        self.activate.assert_called_once()
        self.assertEqual(list(self.work.iterdir()), [])

    def test_different_source_cannot_be_activated(self):
        out = self.work / 'result'
        out.mkdir()
        release = dict(schema=1, architecture='x86_64-linux', version='4.8.10',
                       nativeBackport={'revision': 'a' * 40}, determinateNixd={})
        forged = dict(release, nativeBackport={'revision': 'b' * 40})
        (out / 'determinate-nix.json').write_text(json.dumps(forged))
        (out / 'runtime.json').write_text(json.dumps(dict(version=release['version'])))
        with patch.object(subprocess, 'run') as run, self.assertRaisesRegex(ValueError, 'differs'):
            updater.build(self.work, release, self.current)
        self.assertIn('--out-link', run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs['env']['FINITE_DETERMINATE_RELEASE'], str(self.work / 'stable.json'))
        self.activate.assert_not_called()

    def test_version_uses_receipt_and_rejects_mixed_client(self):
        control = self.work / 'control'
        control.mkdir()
        (control / 'runtime.json').write_text(json.dumps(self.current))
        (control / 'runtime').write_text(self.current['runtime'] + '\n')
        link = self.work / 'runtime-bin'
        link.symlink_to(self.current['runtime'] + '/bin')
        with patch.object(updater, 'CONTROL', control):
            self.assertEqual(updater.installed(), self.current)
            bad = dict(self.current, library='/nix/store/../../untrusted')
            (control / 'runtime.json').write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                updater.installed()
            (control / 'runtime.json').write_text(json.dumps(self.current))
            link.unlink()
            link.symlink_to('/usr/bin')
            with self.assertRaises(ValueError):
                updater.installed()
        self.latest.assert_not_called()

    def test_authenticated_offline_kit_includes_standalone_upgrade_sources(self):
        kit = self.work / 'kit'
        subprocess.run(['bash', ROOT / 'scripts/dakota/install-determinate-upgrader.sh', '--stage', kit],
                       check=True)
        entry = kit / 'scripts/dakota/determinate_upgrade.py'
        self.assertTrue(os.access(entry, os.X_OK))
        subprocess.run([sys.executable, '-I', entry, 'upgrade', '--help'], check=True, capture_output=True)
        for name in ('scripts/dakota/determinate-runtime.nix', 'scripts/dakota/provision-nix.sh',
                     'patches/nix/determinate-required-userns-split.patch', 'lib/native-nix-backport.nix'):
            self.assertEqual((kit / name).read_bytes(), (ROOT / name).read_bytes())
        self.assertFalse((kit / 'flake.lock').exists())


if __name__ == '__main__':
    unittest.main()
