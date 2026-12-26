"""Exercise the upstream gates and transformations with no network, Nix or VM."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '.github/upstream'))
import prepare
import hardware
import nix_retirement as nix

OPEN = dict(state='open', merged=False)
CLOSED = dict(state='closed', merged=False)
MERGED = dict(state='closed', merged=True)


class Gates(unittest.TestCase):
    def test_observation_preserves_two_cadences(self):
        for weekly in ('0', '1'):
            with (patch.dict(os.environ, WATCH_WEEKLY=weekly, GITHUB_STEP_SUMMARY=''),
                  patch.object(prepare.subprocess, 'run') as run,
                  patch.object(prepare.runpy, 'run_path') as watcher,
                  patch('builtins.print')):
                watcher.return_value = {'watch': lambda *args, **kwargs: {'summary': 'weekly'}}
                prepare.observe()
                run.assert_called_once_with([sys.executable, 'scripts/ci/dakota-uki-watch.py'])
                self.assertEqual(watcher.call_count, int(weekly))

    def test_community_waits_for_either_merge_and_ignores_rcs(self):
        for pulls in ([OPEN, CLOSED], [MERGED, OPEN], [CLOSED, MERGED]):
            results = [*pulls, [{'name': name} for name in ('2.36.9', '2.37.0', '2.40.0-rc1')]]
            with patch.object(nix, 'read', side_effect=results) as read:
                merged = MERGED in pulls
                self.assertEqual(nix.upstream_release(True), '2.37.0' if merged else None)
                self.assertEqual(read.call_count, 3 if merged else 2)

    def test_determinate_requires_a_later_stable_release(self):
        issue = dict(state='closed', closed_at='2026-01-01T01:00:00Z')
        old = dict(tag_name='v3.25.0', published_at=issue['closed_at'], draft=False, prerelease=False)
        new = dict(old, tag_name='v3.26.0', published_at='2026-01-02T00:00:00Z')
        for releases, expected in (([old], None), ([dict(new, prerelease=True)], None), ([old, new], '3.26.0')):
            with patch.object(nix, 'read', side_effect=[OPEN, MERGED, issue, releases]):
                self.assertEqual(nix.upstream_release(False), expected)

    def test_no_build_on_unchanged_release(self):
        for community, path in ((True, nix.COMMUNITY), (False, nix.DETERMINATE)):
            with (patch.object(nix, 'upstream_release', return_value=prepare.load(path)['version']),
                  patch.object(nix, 'run') as run):
                self.assertIsNone(nix.provider_candidate(community))
                run.assert_not_called()

    def test_no_legacy_update_on_failed_proof(self):
        report = dict(status='not-released', conditions={'behaviourProof': {'ran': True, 'met': False}})
        with (patch.dict(nix.WATCH, watch=lambda *args, **kwargs: report),
              patch.object(nix, 'run') as run, patch('builtins.print')):
            with self.assertRaises(RuntimeError):
                nix.legacy_candidate()
            run.assert_not_called()

    def test_stock_version_and_signed_rejection(self):
        for version in ('2.36.1', '2.36.10'):
            fixture = dict(status='pass', version='nix-prefetch-url (Nix) ' + version)
            with patch.object(nix, 'run', side_effect=[json.dumps(fixture), '{}']) as run, patch('builtins.print'):
                with self.assertRaises(ValueError) if version.endswith('0') else contextlib.nullcontext():
                    nix.stock_proof(Path('/stock'), '2.36.1', community=True)
                self.assertEqual(run.call_count, 1 if version.endswith('0') else 2)
        fixture = dict(status='pass', version='nix-prefetch-url (Determinate Nix 3.25.0) 2.36.1')
        with patch.object(nix, 'run', side_effect=[json.dumps(fixture), '{}']) as run, patch('builtins.print'):
            nix.stock_proof(Path('/stock'), '3.25.0', legacy=True)
            self.assertIn('--check-rejection', run.call_args.args)

    def test_hardware_evidence_is_bound_to_the_recipe(self):
        for ref, status in (('patchwork:29065', 'CLOSED'), ('patchwork:1', 'MERGED')):
            record = dict(id='finite-camera', eligible=True, evidence=[dict(ref=ref, status=status)])
            with patch.dict(os.environ, WATCH_RECORD=json.dumps(record)), self.assertRaises(ValueError):
                hardware.candidate('finite-camera')
        record = dict(id='finite-tpm', eligible=True, evidence=[dict(ref='gitlab:qemu-project/qemu#4581', status='CLOSED')])
        with patch.dict(os.environ, WATCH_RECORD=json.dumps(record)), patch.object(hardware, 'tpm_candidate') as probe:
            hardware.candidate('finite-tpm')
            probe.assert_called_once_with()

    def test_no_partial_results_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'pin').write_text('before')

            def fail(_):
                Path('pin').write_text('unverified')
                raise RuntimeError('qualification failed')

            with (patch.object(prepare, 'ROOT', root), patch.object(prepare, 'run', return_value=''),
                  self.assertRaises(RuntimeError)):
                prepare.prepare('test', fail)
            self.assertEqual((root / 'pin').read_text(), 'before')


class Transformations(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(directory))

    def copy(self, *paths):
        for path in paths:
            Path(path).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / path, path)

    def test_dakota_transfer_preserves_other_guards(self):
        for community, file in ((True, nix.COMMUNITY), (False, nix.DETERMINATE)):
            pin = prepare.load(ROOT / file)
            if not pin['nativeBackport'] or pin['nativeBackport'].get('transfer') == 'upstream':
                continue
            provider = 'community' if community else 'determinate'
            self.copy('lib/community-nix-backport.nix', 'lib/native-nix-backport.nix',
                      f'patches/nix/{provider}-required-userns.patch', 'tests/dakota/community-payload.sh',
                      'scripts/dakota/runtime-payload.sh', 'scripts/dakota/provisioning-payload.nix')
            module, _ = nix.switch_transfer(community, pin, '9.0.0', 'b' * 40, 'nar', 'a' * 64)
            self.assertEqual(pin['nativeBackport']['transfer'], 'upstream')
            text = Path(module).read_text()
            for guard in ('importLockPatch', 'importPathPatch', 'userNamespacePatch', 'FINITE_DAKOTA_NO_KVM'):
                self.assertIn(guard, text)
            if community:
                self.assertNotIn('completed-resume-416.patch', text)
            else:
                self.assertIn('if fromRelease then "" else "patch', text)
                self.assertIn('completed-resume-416.patch', text)  # Still needed by legacy.
                self.assertIn('backport.revision', Path('scripts/dakota/provisioning-payload.nix').read_text())

    def test_camera_removes_only_the_library_override(self):
        self.copy(*(hardware.CAMERA + file for file in ('ci-libcamera.sh', 'ci-libcamera-check.sh', 'install.sh',
                                                       'prepare-webcam', 'README.md')),
                  'scripts/dakota/qualify-iso-phase.sh')
        if hardware.OLD_VERSION not in Path(hardware.CAMERA + 'ci-libcamera-check.sh').read_text():
            self.assertIsNone(hardware.camera_candidate())
            return
        for path in hardware.use_stock_camera('a' * 64, 'b' * 64, 'v0.8.1'):
            if not path.endswith('.md'):
                subprocess.run(['bash', '-n', path], check=True)
        build = Path(hardware.CAMERA + 'ci-libcamera.sh').read_text()
        self.assertNotIn('ci-libcamera.nix', build)
        self.assertIn('--rootfs', build)
        self.assertIn('oci-archive:', build)
        self.assertEqual(build.count('"${target[@]}"'), 2)
        boot = Path(hardware.CAMERA + 'prepare-webcam').read_text()
        self.assertNotIn('printf \'LD_LIBRARY_PATH=', boot)
        self.assertIn('modprobe intel_cvs', boot)
        self.assertIn('completePendingRequests', Path(hardware.CAMERA + 'ci-libcamera-check.sh').read_text())

    def test_tpm_keeps_the_signed_boot_contract(self):
        self.copy(hardware.LAUNCHER, 'tests/dakota/tpm-qemu.py', 'tests/dakota/uki-providers.py',
                  'docs/dakota-physical-pilot.md')
        if 'io_uring_setup' not in Path(hardware.LAUNCHER).read_text():
            self.assertIsNone(hardware.tpm_candidate())
            return
        for path in hardware.unfilter_tpm():
            if path.endswith('.py'):
                compile(Path(path).read_bytes(), path, 'exec')
        self.assertNotIn('seccomp', Path(hardware.LAUNCHER).read_text())
        self.assertIn('still_requires_pcr11', Path('tests/dakota/uki-providers.py').read_text())


if __name__ == '__main__':
    unittest.main()
