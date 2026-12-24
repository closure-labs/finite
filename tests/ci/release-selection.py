#!/usr/bin/env python3
"""Regression tests for the source-only Build Finite workflow."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / '.github/workflows'
BUILD = yaml.safe_load((WORKFLOWS / 'build.yml').read_text())


class ReleaseSelection(unittest.TestCase):
    def test_build_has_no_dispatch_inputs_or_image_jobs(self):
        events = BUILD.get('on', BUILD.get(True))
        self.assertIn('workflow_dispatch', events)
        self.assertIsNone(events['workflow_dispatch'])
        self.assertNotIn('inputs.', json.dumps(BUILD))
        self.assertIn('Build Finite [target:checks-only]', BUILD['run-name'])
        self.assertEqual(set(BUILD['jobs']), {
            'impact', 'docs', 'checks', 'gate', 'repository-secrets', 'review-event'})
        self.assertEqual(set(BUILD['jobs']['gate']['needs']), {
            'impact', 'docs', 'checks', 'repository-secrets'})
        self.assertEqual(BUILD['permissions'], {'contents': 'read'})
        for job in BUILD['jobs'].values():
            self.assertNotIn('environment', job)
            self.assertNotIn('secrets', job)
            self.assertNotIn('secrets.', json.dumps(job))
            self.assertTrue(set(job.get('permissions', {}).values()) <= {'read'})

    def test_review_events_still_trigger_live_authority_without_satisfying_source_gate(self):
        events = BUILD.get('on', BUILD.get(True))
        self.assertEqual(events['pull_request_review']['types'], ['submitted', 'edited', 'dismissed'])
        self.assertEqual(BUILD['jobs']['review-event']['if'], "github.event_name == 'pull_request_review'")
        self.assertEqual(BUILD['jobs']['gate']['if'], "always() && github.event_name != 'pull_request_review'")
        authority = yaml.safe_load((WORKFLOWS / 'decision-authority.yml').read_text())
        callback = authority.get('on', authority.get(True))['workflow_run']
        self.assertEqual(callback, {'workflows': [BUILD['name']], 'types': ['completed']})
        discovery = authority['jobs']['discover']['if']
        self.assertIn("github.event.workflow_run.event == 'pull_request_review'", discovery)
        self.assertIn("github.event.workflow_run.event == 'merge_group'", discovery)

    def test_stale_inputs_cannot_narrow_checks_or_request_a_release(self):
        for target in ('finite', 'finite-dev', 'finite-native', 'finite-native-dev',
                       'finite-vintage', 'finite-vintage-dev', 'finite-vintage-pair', 'checks-only'):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                event = Path(directory, 'event')
                output = Path(directory, 'output')
                event.write_text(json.dumps({'inputs': {'target': target, 'proposal_hash': 'a' * 64,
                                          'resume_run': '123', 'resume_digest': 'sha256:' + 'b' * 64,
                                          'qualify': True, 'diagnostic_security': True}}))
                env = dict(os.environ, GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_EVENT_PATH=str(event),
                           GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(Path(directory, 'summary')))
                subprocess.run([sys.executable, ROOT / 'scripts/ci/impact.py'], env=env, check=True)
                self.assertEqual(set(output.read_text().splitlines()), {'checks=true', 'nix=false', 'profiles=[]'})

    def test_no_reusable_entry_point_or_other_workflow_reaches_legacy_writers(self):
        for name in ('image', 'attest-image', 'qualification', 'publication',
                     'native-production-validation', 'publish-release-set', 'release-set'):
            self.assertFalse((WORKFLOWS / (name + '.yml')).exists())
        for path in WORKFLOWS.glob('*.y*ml'):
            workflow = yaml.safe_load(path.read_text())
            for name, job in workflow['jobs'].items():
                with self.subTest(workflow=path.name, job=name):
                    content = json.dumps(job)
                    for command in ('scripts/bluebuild/build.sh', 'scripts/bluebuild/publication.py',
                                    'scripts/bluebuild/native-publication.py', 'scripts/bluebuild/qualify.sh',
                                    'scripts/bluebuild/sign-release.sh', 'scripts/ci/execute-release-set.py',
                                    'scripts/ci/prepare-release-set.py', 'scripts/native-installer/qualify-production.py'):
                        self.assertNotIn(command, content)
                    permissions = job.get('permissions', workflow.get('permissions', {}))
                    if permissions.get('packages') == 'write':
                        self.assertIn((path.name, name), {('dakota-native-origin.yml', 'promote'),
                                                        ('dakota-iso-reconciliation.yml', 'activate')})
                        self.assertEqual(job['environment'], 'release')
                        if name == 'activate':
                            self.assertEqual(job['needs'], ['publish', 'inspect'])
                            self.assertIn('github.ref_protected', job['if'])
                            self.assertIn('scripts/ci/dakota_delivery.py activate', content)

    def test_legacy_admin_and_gnome_delivery_remain_distinct(self):
        audit = yaml.safe_load((WORKFLOWS / 'image-security.yml').read_text())
        self.assertTrue(audit.get('on', audit.get(True))['schedule'])
        self.assertEqual(audit['permissions']['packages'], 'read')
        admin = yaml.safe_load((WORKFLOWS / 'native-iso-reconciliation.yml').read_text())
        self.assertIn('revoke', admin['jobs'])
        for name, job in (('dakota-native-origin', 'promote'), ('dakota-iso-reconciliation', 'publish')):
            jobs = yaml.safe_load((WORKFLOWS / (name + '.yml')).read_text())['jobs']
            config = jobs[job]
            self.assertEqual(config['environment'], 'release')
            guarded = jobs[config['needs']] if job == 'promote' else config
            self.assertIn("github.ref == 'refs/heads/main'", guarded['if'])
            self.assertIn("github.repository == 'closure-labs/finite'", guarded['if'])


if __name__ == '__main__':
    unittest.main()
