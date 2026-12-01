#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
spec = importlib.util.spec_from_file_location('recovery', ROOT / 'scripts/ci/native-recovery-sign.py')
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


class RecoverySigning(unittest.TestCase):
    def test_archive_must_belong_to_the_approved_main_run_and_attempt(self):
        run = {'id': 1, 'path': recovery.WORKFLOW, 'event': 'workflow_dispatch', 'head_branch': 'main',
               'repository': {'full_name': recovery.REPO}, 'head_repository': {'full_name': recovery.REPO},
               'status': 'completed', 'conclusion': 'success', 'head_sha': recovery.REVISION, 'run_attempt': 2}
        evidence = {'name': 'native-recovery-scan-1-2', 'workflow_run': {'id': 1, 'head_sha': recovery.REVISION},
                    'expired': False, 'id': 10, 'digest': 'sha256:' + '1' * 64}
        with (patch.object(recovery, 'api', return_value=run),
              patch.object(recovery, 'collection', return_value=[evidence]),
              patch.object(recovery, 'git') as git):
            self.assertEqual(recovery.artifact(1, recovery.WORKFLOW, 'native-recovery-scan',
                                               10, evidence['digest']), (run, evidence))
            git.assert_called_with('merge-base', '--is-ancestor', recovery.REVISION, 'HEAD')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                recovery.artifact(1, recovery.WORKFLOW, 'native-recovery-scan',
                                  10, 'sha256:' + '2' * 64)
            run['run_attempt'] = 3
            with self.assertRaisesRegex(ValueError, 'exact recovery evidence archive'):
                recovery.artifact(1, recovery.WORKFLOW, 'native-recovery-scan', 10, evidence['digest'])

    def test_native_findings_cannot_authorize_another_digest(self):
        result = {'image': 'ghcr.io/closure-labs/finite@sha256:' + '0' * 64,
                  'approvedBaseline': {'sourceRevision': recovery.REVISION}}
        with patch.object(recovery, 'native_result', return_value=result):
            with self.assertRaisesRegex(ValueError, 'exact qualified native image'):
                recovery.findings(Path('scan'))

    def test_graphical_receipt_requires_both_paths_with_the_same_uki(self):
        facts = {'installedUkiSha256': recovery.UKI, 'bootableRootDigest': '1' * 128,
                 'kernelRelease': recovery.KERNEL_RELEASE, 'secureBoot': True, 'encryptedRoot': True,
                 'selinuxEnforcing': True, 'displayManagerActive': True}
        graphical = dict(facts, bootId='graphical')
        details = dict(facts, bootId='details')
        result = dict(facts, bootId='baseline', graphicalUnlockBoots={'graphical': graphical, 'details': details})
        recovery.require_graphical_boots(result)
        for bad in ({'graphical': graphical},
                    {'graphical': graphical, 'details': dict(details, installedUkiSha256='0' * 64)},
                    {'graphical': graphical, 'details': dict(details, bootId='baseline')}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                recovery.require_graphical_boots(dict(result, graphicalUnlockBoots=bad))

    def test_signing_requires_a_reviewed_request_before_reading_the_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / 'missing.json'
            with patch.object(recovery, 'REQUEST', str(request)), patch.object(recovery, 'artifact') as artifact:
                with self.assertRaisesRegex(ValueError, 'Missing governed'):
                    recovery.authorize()
                artifact.assert_not_called()


if __name__ == '__main__':
    unittest.main()
