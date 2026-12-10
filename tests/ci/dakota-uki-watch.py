#!/usr/bin/env python3
"""Dakota stable installer observation fixtures, with no network."""
import base64
import hashlib
import io
import json
from pathlib import Path
import runpy
import sys
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
watch = runpy.run_path(str(ROOT / 'scripts/ci/dakota-uki-watch.py'))
REPO, SOURCE, WORKFLOW = (watch[key] for key in ('REPO', 'INSTALLER', 'WORKFLOW'))
TYPE1 = """class Installer:
    def _move(self):
        entry = f'{e}/loader/entries/bootc.conf'
        return (f'linux /EFI/Linux/{bootdir}/vmlinuz'
                f'initrd /EFI/Linux/{bootdir}/initrd'
                f'options {options}')
"""
UKI = """class Installer:
    def _move(self):
        run('ukify', 'build', '--output', f'{e}/EFI/Linux/os.efi')
"""


class DakotaWatchTests(unittest.TestCase):
    def setUp(self):
        build = io.BytesIO()
        with zipfile.ZipFile(build, 'w') as archive:
            archive.writestr(watch['ISO_METADATA'], json.dumps({
                'image_reference': watch['IMAGE'], 'manifest_digest': 'sha256:' + '1' * 64,
            }))
        self.build = build.getvalue()
        self.release_revision = 'a' * 40
        self.installer_revision = 'b' * 40
        self.run = {
            'id': 19, 'head_sha': self.installer_revision, 'path': WORKFLOW,
            'event': 'workflow_dispatch', 'conclusion': 'success',
            'head_repository': {'full_name': watch['UPSTREAM']},
        }
        self.artifact = {
            'id': 93, 'name': 'daily-iso-logs', 'expired': False,
            'digest': 'sha256:' + hashlib.sha256(self.build).hexdigest(),
            'workflow_run': {'id': 19, 'head_sha': self.installer_revision},
        }
        self.issue_state = 'open'
        self.reads = []

    def read(self, endpoint, *, missing=False):
        self.reads.append(endpoint)
        if endpoint.startswith(f'{REPO}/contents/'):
            self.assertTrue(missing)
            return {
                'path': SOURCE, 'type': 'file', 'encoding': 'base64',
                'content': base64.encodebytes(TYPE1.encode()).decode(),
            }
        return {
            f'{REPO}/issues/2017': {'number': 2017, 'state': self.issue_state},
            f'{REPO}/releases/latest': {'tag_name': 'stable-20261210', 'draft': False, 'prerelease': False},
            f'{REPO}/commits/stable-20261210': {'sha': self.release_revision},
            f'{REPO}/actions/workflows/daily-iso.yml/runs?event=workflow_dispatch&status=success&per_page=5':
                {'workflow_runs': [self.run]},
            f'{REPO}/actions/runs/19/artifacts?per_page=10': {'artifacts': [self.artifact]},
        }[endpoint]

    def download(self, artifact_id):
        self.assertEqual(artifact_id, 93)
        return self.build

    def test_release_tag_and_installer_build_can_have_different_revisions(self):
        report = watch['observe'](self.read, self.download)
        self.assertEqual(report['release']['revision'], self.release_revision)
        self.assertEqual(report['stableIso']['build']['installerSourceRevision'], self.installer_revision)
        self.assertIn(f'{REPO}/contents/{SOURCE}?ref={self.installer_revision}', self.reads)
        self.assertEqual(report['installerSource']['format'], 'type-1-entry-in-source')
        self.assertEqual(report['installerSource']['lines'], {'entry': 3, 'linux': 4, 'initrd': 5, 'options': 6})
        self.assertEqual(report['qualification'], 'not-performed')

    def test_closed_issue_leaves_type_one_evidence_and_qualification_unchanged(self):
        self.issue_state = 'closed'
        report = watch['observe'](self.read, self.download)
        self.assertEqual(report['issue']['state'], 'closed')
        self.assertEqual(report['installerSource']['format'], 'type-1-entry-in-source')
        self.assertEqual(report['qualification'], 'not-performed')

    def test_unavailable_archive_uses_labelled_release_source_and_no_observed_build(self):
        def unavailable(_):
            raise OSError('unavailable')

        report = watch['observe'](self.read, unavailable)
        self.assertIsNone(report['stableIso']['build'])
        self.assertIn(f'{REPO}/contents/{SOURCE}?ref={self.release_revision}', self.reads)
        self.assertEqual(report['installerSource']['scope'], 'release-tag-only')

    def test_mismatched_archive_or_run_cannot_supply_evidence(self):
        self.artifact['digest'] = 'sha256:' + '2' * 64
        with self.assertRaisesRegex(ValueError, 'does not match'):
            watch['observe'](self.read, self.download)
        self.artifact['workflow_run']['head_sha'] = self.release_revision
        with self.assertRaisesRegex(ValueError, 'another build'):
            watch['observe'](self.read, self.download)

    def test_source_format_requires_explicit_markers_in_install_method(self):
        for text, expected in [
            (TYPE1.replace('initrd /EFI/Linux', 'device /EFI/Linux'), 'unknown'),
            (UKI, 'possible-type-2-in-source'),
            (TYPE1.replace('        return', "        run('ukify', 'build', '--output', f'{e}/EFI/Linux/os.efi')\n        return"),
             'mixed-source-markers'),
            (TYPE1.replace('_move', '_unrelated'), 'unknown'),
            (None, 'unknown'),
        ]:
            self.assertEqual(watch['installer_evidence'](text)['format'], expected)


if __name__ == '__main__':
    unittest.main()
