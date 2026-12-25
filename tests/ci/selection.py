#!/usr/bin/env python3
"""Exercise change selection and failure propagation at CI boundaries."""
import contextlib
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import impact
import gate
import image_identity


class Selection(unittest.TestCase):
    def test_only_documentation_can_skip_contracts(self):
        guides = ['README.md', 'docs/installation.md', 'SECURITY.md']
        self.assertFalse(impact.requires_checks(guides))
        for path in ('docs/fixture.json', 'docs/maintainer-decision-app.md', 'docs/example.sh',
                     'docs-like/file.md', 'CHANGELOG.md', '.github/workflows/build.yml',
                     'scripts/dakota/prepare-kit.sh', 'tests/ci/selection.py', 'flake.lock',
                     'automation/decisions/security/receipt.json', 'files/dakota/README.md', 'unknown'):
            with self.subTest(path=path):
                self.assertTrue(impact.requires_checks([path]))
                self.assertTrue(impact.requires_checks([*guides, path]))
        for missing in (None, []):
            self.assertTrue(impact.requires_checks(missing))

    def test_complete_git_diff_for_pr_queue_push_and_renames(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            def git(*args):
                return subprocess.check_output(['git', *args], stderr=subprocess.DEVNULL).decode().strip()
            git('init')
            git('config', 'user.email', 'test@example.invalid')
            git('config', 'user.name', 'CI Test')
            Path('README.md').write_text('Finite\n')
            Path('image-input').write_text('runtime\n')
            git('add', '.')
            git('commit', '-m', 'base')
            base = git('rev-parse', 'HEAD')
            Path('docs').mkdir()
            for index in range(350):
                Path(f'docs/{index}.md').write_text('Guide\n')
            git('mv', 'image-input', 'docs/renamed.md')
            git('add', '.')
            git('commit', '-m', 'change')
            head = git('rev-parse', 'HEAD')
            events = {
                'pull_request': {'pull_request': {'base': {'sha': base}, 'head': {'sha': head}}},
                'merge_group': {'merge_group': {'base_sha': base, 'head_sha': head}},
                'push': {'before': base, 'after': head},
            }
            for name, event in events.items():
                with unittest.mock.patch.dict(os.environ, GITHUB_SHA=head):
                    paths = impact.changed_paths(name, event)
                self.assertEqual(len(paths), 352)
                self.assertIn('image-input', paths)
                self.assertTrue(impact.requires_checks(paths))
            # A change in the assembled tree cannot hide behind PR head metadata.
            with unittest.mock.patch.dict(os.environ, GITHUB_SHA=head):
                event = {'pull_request': {'base': {'sha': base}, 'head': {'sha': base}}}
                self.assertIn('image-input', impact.changed_paths('pull_request', event))

    def test_missing_or_invalid_comparisons_cannot_skip_checks(self):
        for event in ({}, {'before': '0'*40, 'after': 'b'*40},
                      {'before': None, 'after': 'b'*40}, {'before': 'a'*40, 'after': 'b'*40}):
            with self.subTest(event=event):
                self.assertEqual(run_script('impact.py', event, GITHUB_EVENT_NAME='push'), {'checks': 'true'})

    def test_scanner_dependencies_remain_host_only(self):
        allowed = {('incoming-secret-scan.yml', 'scan'),
                   ('repository-secret-history.yml', 'history')}
        needle = '.github/actions/setup-gitleaks'
        for path in (ROOT/'.github/workflows').glob('*.yml'):
            value = yaml.safe_load(path.read_text())
            for name, job in value.get('jobs', {}).items():
                if 'incoming-secret-scan.yml' in job.get('uses', ''):
                    self.assertEqual((path.name, name), ('build.yml', 'repository-secrets'))
                    self.assertNotIn('secrets', job)
                if needle in str(job):
                    self.assertIn((path.name, name), allowed)
                    permissions = job.get('permissions', value.get('permissions', {}))
                    self.assertTrue(all(v == 'read' for v in permissions.values()))
        for path in (ROOT/'.github/actions').rglob('*'):
            if path.is_file() and path.parent.name != 'setup-gitleaks':
                self.assertNotIn(needle.encode(), path.read_bytes(), str(path))
        markers = [p.stem.encode() for p in (ROOT/'scripts/ci').glob('history_*.py')]
        markers.append(b'finding_id_packets')
        for base in ('files', 'recipes'):
            for path in (ROOT/base).rglob('*'):
                if path.is_file() and not path.is_symlink():
                    data = path.read_bytes()
                    self.assertFalse(any(marker in data for marker in markers), str(path))
        payload = (ROOT/'lib/image-payload.nix').read_bytes()
        self.assertFalse(any(marker in payload for marker in markers))

    def test_retired_legacy_producers_cannot_issue_new_image_identities(self):
        # Archived producer definitions are tested in image-identity.py.
        for profile in image_identity.PRODUCTS:
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, 'producer definitions'):
                image_identity.identity(profile, ROOT, '/nix/store/test-payload.drv')


def run_script(script, event, **environment):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / 'event').write_text(json.dumps(event))
        env = dict(os.environ, GITHUB_EVENT_PATH=str(root / 'event'),
                   GITHUB_OUTPUT=str(root / 'output'), GITHUB_STEP_SUMMARY=str(root / 'summary'), **environment)
        subprocess.run([sys.executable, str(ROOT / 'scripts/ci' / script)], env=env, check=True, stdout=subprocess.DEVNULL)
        return dict(line.split('=', 1) for line in (root / 'output').read_text().splitlines())


class Gate(unittest.TestCase):
    @staticmethod
    def needs(event, selected=True, qualification=False):
        return {
            'impact': {'result': 'success', 'outputs': {
                'checks': json.dumps(selected), 'qualification': json.dumps(qualification)}},
            'repository-secrets': {'result': 'success' if event in ('pull_request', 'merge_group') else 'skipped'},
            'checks': {'result': 'success' if selected or qualification else 'skipped'},
        }

    def test_only_selected_jobs_may_succeed_and_only_unselected_jobs_may_skip(self):
        for event in ('pull_request', 'merge_group', 'push', 'workflow_dispatch'):
            for selected in (True, False):
                good = self.needs(event, selected)
                if not selected and event == 'workflow_dispatch':
                    self.assertTrue(gate.failures(good, event))
                    continue
                self.assertEqual(gate.failures(good, event), [])
                for job, config in good.items():
                    for status in {'failure', 'cancelled', 'skipped', 'success'} - {config['result']}:
                        with self.subTest(job=job, event=event, selected=selected, status=status):
                            bad = copy.deepcopy(good)
                            bad[job]['result'] = status
                            self.assertTrue(gate.failures(bad, event))
                for value in ('', None, False, 'invalid'):
                    bad = copy.deepcopy(good)
                    bad['impact']['outputs']['checks'] = value
                    self.assertTrue(gate.failures(bad, event))
                self.assertTrue(gate.failures({**good, 'publish': {'result': 'success'}}, event))
        for event in ('schedule', 'workflow_run', 'pull_request_review', ''):
            self.assertTrue(gate.failures(self.needs(event), event))

    def test_queue_requires_explicit_routing_and_source_checks_for_candidates(self):
        needs = self.needs('merge_group', selected=False, qualification=True)
        self.assertEqual(gate.failures(needs, 'merge_group'), [])
        needs['checks']['result'] = 'skipped'
        self.assertTrue(gate.failures(needs, 'merge_group'))
        del needs['impact']['outputs']['qualification']
        self.assertTrue(gate.failures(needs, 'merge_group'))
        for invalid in ('', False, 'unknown'):
            needs['impact']['outputs']['qualification'] = invalid
            self.assertTrue(gate.failures(needs, 'merge_group'))


class InputUpdater(unittest.TestCase):
    def test_one_immutable_qualification_draft_replaces_both_mutable_updaters(self):
        workflows = ROOT / '.github/workflows'
        for removed in ['update-flake-lock.yml', 'update-foundation.yml']:
            self.assertFalse((workflows / removed).exists())
        workflow = yaml.safe_load((workflows / 'update-bluefin.yml').read_text())
        jobs = workflow['jobs']
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        for job in jobs.values():
            self.assertIn("github.ref == 'refs/heads/main' && github.ref_protected", job['if'])
        prepare = jobs['dakota-proposal']
        self.assertGreaterEqual(prepare['timeout-minutes'], 270)
        self.assertNotIn('secrets.', str(prepare))
        steps = prepare['steps']
        ids = [step.get('id') for step in steps]
        self.assertLess(ids.index('updater-tools'), ids.index('refresh'))
        self.assertLess(ids.index('refresh'), ids.index('release'))
        self.assertLess(ids.index('release'), ids.index('source'))
        self.assertLess(ids.index('source'), ids.index('batch'))
        self.assertEqual(steps[ids.index('release')]['env']['FOUNDATION_VERSION'], '${{ inputs.version }}')
        self.assertIn('args+=("--version=$FOUNDATION_VERSION")', steps[ids.index('release')]['run'])
        for step in steps[ids.index('release'):]:
            self.assertNotRegex(step.get('run', ''), r'\bnix (?:shell|build|develop|eval|run)\b')
        author = jobs['draft']['steps']
        self.assertEqual(author[0]['with'], {'ref': '${{ github.sha }}', 'persist-credentials': False})
        self.assertEqual(author[1]['uses'], '$/.github/actions/setup-nix')
        self.assertEqual(author[1]['with'], {'credential-resolver': 'true'})
        self.assertEqual(author[2]['id'], 'stage')
        token = author[3]
        self.assertEqual(token['if'], "steps.stage.outputs.branch != ''")
        self.assertEqual(token['uses'], '$/.github/actions/review-app-token')
        self.assertEqual(yaml.safe_load(token['with']['permissions']), {'contents': 'write', 'pull-requests': 'write'})
        self.assertEqual(author[4]['env']['GH_TOKEN'], '${{ steps.dakota-token.outputs.token }}')
        self.assertEqual(author[4]['env']['EXPECTED_BRANCH'], '${{ steps.stage.outputs.branch }}')
        self.assertNotIn('MERGE_QUEUE', str(workflow))
        self.assertNotIn('nix ', str(author))
        self.assertNotIn('auto-merge', str(workflow))


if __name__ == '__main__':
    unittest.main()
