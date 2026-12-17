#!/usr/bin/env python3
"""Dakota stable installer observation fixtures, with no network."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
import zipfile

import yaml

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


class QualifiedImageTests(unittest.TestCase):
    def test_stock_and_uki_check_pinned_qemu_before_launch(self):
        for workflow, job in [('dakota-pilot', 'stock'), ('dakota-community-nix', 'qualify')]:
            with self.subTest(workflow=workflow):
                spec = yaml.safe_load((ROOT / f'.github/workflows/{workflow}.yml').read_text())
                steps = spec['jobs'][job]['steps']
                tools, = [i for i, step in enumerate(steps) if step.get('uses') == '$/.github/actions/setup-vm-tools']
                host, = [i for i, step in enumerate(steps) if step.get('name') == 'Prepare the disposable VM host']
                self.assertLess(tools, host)
                prepare = steps[host]['run']
                self.assertLess(prepare.index('python3-seccomp'), prepare.index('python3 tests/dakota/tpm-qemu.py'))

    def test_raw_iso_is_the_verified_pilot_and_summary_rejects_digest_drift(self):
        pilot = yaml.safe_load((ROOT / '.github/workflows/dakota-pilot.yml').read_text())
        job = pilot['jobs']['package']
        self.assertEqual(set(job['needs']), {'prepare', 'stock', 'uki'})
        steps = job['steps']
        i, = [i for i, step in enumerate(steps) if step.get('id') == 'complete-iso']
        previous, stage, upload, summary = steps[i - 2:i + 2]
        self.assertEqual(previous['name'], 'Retain the Dakota-signed Type #1 physical pilot kit')
        self.assertEqual(upload['uses'], previous['uses'])
        self.assertIs(upload['with']['archive'], False)
        self.assertEqual(upload['with']['if-no-files-found'], 'error')
        self.assertEqual(upload['with']['retention-days'], 7)
        self.assertEqual(summary['env']['ISO_SHA256'], '${{ steps.complete-iso.outputs.artifact-digest }}')
        self.assertEqual(summary['env']['ISO_URL'], '${{ steps.complete-iso.outputs.artifact-url }}')
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / 'finite-dakota-pilot/iso/dakota-live.iso'
            receipt = Path(tmp) / 'finite-dakota-evidence/dakota-iso-qualification.json'
            output = Path(tmp) / 'summary.md'
            image.parent.mkdir(parents=True)
            receipt.parent.mkdir()
            image.write_bytes(b'qualified disk image')
            digest = hashlib.sha256(image.read_bytes()).hexdigest()
            receipt.write_text(json.dumps({'isoSha256': digest}))
            env = dict(os.environ, RUNNER_TEMP=tmp, GITHUB_RUN_ID='42', GITHUB_RUN_ATTEMPT='2',
                       GITHUB_STEP_SUMMARY=str(output), ISO_URL='https://github.com/example/iso')
            subprocess.run(['bash', '-ec', stage['run']], env=env, check=True)
            path = upload['with']['path'].replace('${{ runner.temp }}', tmp).replace(
                '${{ github.run_id }}', '42').replace('${{ github.run_attempt }}', '2')
            self.assertEqual(Path(path).name, 'finite-gnome-dakota-42-2.iso')
            self.assertTrue(Path(path).samefile(image))
            for invalid in ('', '0' * 64):
                result = subprocess.run(['bash', '-ec', summary['run']], env=dict(env, ISO_SHA256=invalid))
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(output.exists())
            subprocess.run(['bash', '-ec', summary['run']], env=dict(env, ISO_SHA256=digest), check=True)
            self.assertIn(env['ISO_URL'], output.read_text())
            self.assertIn(digest, output.read_text())


if __name__ == '__main__':
    unittest.main()
