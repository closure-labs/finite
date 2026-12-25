#!/usr/bin/env python3
"""Security integration boundaries: identity, privileges and supported coverage."""
import json
from pathlib import Path
import re
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / '.github/workflows'


def release_jobs():
    jobs = document('build')['jobs']
    return {phase: jobs['release-' + phase] for phase in ('prepare', 'sign', 'publish')}


def document(name):
    return yaml.safe_load((WORKFLOWS / (name + '.yml')).read_text())


def uses(step, action):
    return step.get('uses', '').split('@')[0] == action


REVIEW_APP = '$/.github/actions/review-app-token'


def permissions(step):
    return dict(line.strip().split(': ') for line in step['with']['permissions'].splitlines() if line.strip())


class Integrations(unittest.TestCase):
    def test_retired_entry_points_cannot_be_dispatched(self):
        for name in ('release.yml', 'release-recovery.yml'):
            self.assertFalse((WORKFLOWS / name).exists())
        for name in ('create-release-draft.sh', 'release-recovery.py', 'legacy-release-boundary.py'):
            self.assertFalse((ROOT / 'scripts/ci' / name).exists())

    def test_codeql_has_one_actions_python_matrix_per_event(self):
        entries = []
        for path in WORKFLOWS.glob('*.yml'):
            workflow = yaml.safe_load(path.read_text())
            for name, job in workflow.get('jobs', {}).items():
                if any(uses(step, 'github/codeql-action/init') for step in job.get('steps', [])):
                    entries.append((path.name, name, job))
        self.assertEqual({entry[0] for entry in entries}, {'codeql.yml'})
        self.assertEqual(len(entries), 2)
        jobs = {name: job for _, name, job in entries}
        self.assertEqual(jobs['analyze']['if'], "github.event_name == 'pull_request'")
        self.assertEqual(jobs['analyze-branch']['if'], "github.event_name != 'pull_request'")
        self.assertEqual(jobs['analyze']['permissions'], {'contents': 'read'})
        self.assertEqual(jobs['analyze-branch']['permissions'], {'contents': 'read', 'security-events': 'write'})
        self.assertEqual(jobs['analyze']['name'], 'Analyze (${{ matrix.language }})')
        self.assertNotEqual(jobs['analyze']['name'], jobs['analyze-branch']['name'])
        for key in ('strategy', 'steps'):
            self.assertEqual(jobs['analyze'][key], jobs['analyze-branch'][key])
        workflow = document('codeql')
        events = workflow.get('on', workflow.get(True))
        self.assertEqual(set(events), {'push', 'pull_request', 'schedule', 'workflow_dispatch'})
        self.assertEqual(events['push']['branches'], ['main'])
        self.assertEqual(events['pull_request']['branches'], ['main'])
        self.assertTrue(events['schedule'])
        # Complementary conditions retain branch scans for every non-PR trigger.
        for event in events:
            selected = 'analyze' if event == 'pull_request' else 'analyze-branch'
            self.assertEqual(jobs[selected]['strategy']['matrix']['language'], ['actions', 'python'])
        build = document('build')
        self.assertIn('merge_group', build.get('on', build.get(True)))
        job = entries[0][2]
        self.assertEqual(job['strategy']['matrix']['language'], ['actions', 'python'])
        self.assertEqual(job['permissions'], {'contents': 'read'})
        init = next(s for s in job['steps'] if uses(s, 'github/codeql-action/init'))
        self.assertEqual(init['with']['languages'], '${{ matrix.language }}')
        self.assertEqual(init['with']['build-mode'], 'none')
        analyze = next(s for s in job['steps'] if uses(s, 'github/codeql-action/analyze'))
        self.assertIn('matrix.language', analyze['with']['category'])

    def test_admitted_pr_jobs_have_no_secrets_or_write_grants(self):
        build = document('build')
        jobs = build['jobs']
        self.assertEqual(build['permissions'], {'contents': 'read'})
        events = build.get('on', build.get(True))
        self.assertIn('pull_request', events)
        # The optional native VM tools benchmark is archived.
        self.assertNotIn('vm-tools-benchmark', jobs)
        for name in ('impact', 'checks', 'gate', 'repository-secrets'):
            job = jobs[name]
            self.assertTrue(all(value == 'read' for value in job.get('permissions', {}).values()), name)
            self.assertNotIn('secrets.', str(job), name)
            self.assertNotIn('secrets', job, name)
            for step in job.get('steps', []):
                if uses(step, 'actions/checkout'):
                    self.assertIs(step['with']['persist-credentials'], False)
                if 'setup-nix' in step.get('uses', ''):
                    self.assertNotIn('merge-queue-token', step.get('with', {}))
        self.assertFalse({'payload', 'images', 'publish'}.intersection(jobs))
        self.assertEqual(jobs['gate']['if'], "always() && github.event_name != 'pull_request_review'")
        self.assertEqual(set(jobs['gate']['needs']), {'impact', 'checks', 'repository-secrets'})
        scanner = document('incoming-secret-scan')
        self.assertEqual(scanner['permissions'], {'contents': 'read'})
        self.assertNotIn('secrets.', str(scanner))
        for job in scanner['jobs'].values():
            self.assertEqual(job['permissions'], {'contents': 'read'})
            for step in job['steps']:
                if uses(step, 'actions/checkout'):
                    self.assertIs(step['with']['persist-credentials'], False)
        signal = build['jobs']['review-event']
        self.assertEqual(signal['permissions'], {})
        self.assertEqual(signal['if'], "github.event_name == 'pull_request_review'")
        self.assertEqual(len(signal['steps']), 1)
        self.assertEqual(set(signal['steps'][0]), {'run'})
        self.assertNotIn('${{', signal['steps'][0]['run'])
        self.assertIn("github.event_name != 'pull_request_review'", jobs['impact']['if'])
        self.assertFalse((WORKFLOWS / 'decision-events.yml').exists())
        pr = document('codeql')['jobs']['analyze']
        self.assertNotIn('secrets.', str(pr))
        self.assertEqual(pr['permissions'], {'contents': 'read'})
        self.assertFalse((WORKFLOWS / 'benchmark-vm-tools.yml').exists())

    def test_harden_runner_is_pinned_first_hosted_audit_without_paid_features(self):
        count = 0
        for path in WORKFLOWS.glob('*.yml'):
            workflow = yaml.safe_load(path.read_text())
            for job in workflow.get('jobs', {}).values():
                steps = job.get('steps', [])
                monitors = [i for i, step in enumerate(steps) if uses(step, 'step-security/harden-runner')]
                if not monitors:
                    continue
                count += 1
                self.assertEqual(monitors, [0], path.name)
                monitor = steps[0]
                self.assertRegex(monitor['uses'], r'@[0-9a-f]{40}$')
                self.assertEqual(monitor['with'].get('egress-policy'), 'audit', path.name)
                self.assertNotIn('self-hosted', str(job.get('runs-on', '')))
                self.assertNotIn('api-key', monitor['with'])
                self.assertNotIn('policy', monitor['with'])
        self.assertGreaterEqual(count, 3)

    def test_build_cannot_create_new_vintage_proposals_or_request_app_write_access(self):
        jobs = document('build')['jobs']
        self.assertNotIn('prepare-release', jobs)
        self.assertNotIn('propose --kind release-set', json.dumps(jobs))
        for job in jobs.values():
            for step in job.get('steps', []):
                self.assertFalse(uses(step, 'actions/create-github-app-token'))
                if uses(step, REVIEW_APP):
                    self.assertEqual(set(permissions(step).values()), {'read'})

    def test_app_manifest_limits_organization_access_to_members_read(self):
        manifest = json.loads((ROOT / 'automation/github/apps/maintainer-decisions.json').read_text())
        self.assertFalse(manifest['hook_attributes']['active'])
        self.assertEqual(manifest['default_events'], [])
        self.assertEqual(manifest['default_permissions'], {
            'administration': 'read', 'actions': 'write', 'checks': 'write',
            'contents': 'write', 'issues': 'write', 'pull_requests': 'write', 'members': 'read'})
        docs = (ROOT / 'docs/maintainer-decision-app.md').read_text()
        self.assertIn('select **only finite**', docs)
        self.assertIn('No Workflows write', docs)
        self.assertIn('Keep cl-sec-audit read-only', docs)

    def test_all_decision_and_release_tokens_can_verify_the_pinned_team(self):
        for name in ('decision-authority', 'decision-proposals'):
            minted = 0
            for job_id, job in document(name)['jobs'].items():
                for step in job.get('steps', []):
                    self.assertFalse(uses(step, 'actions/create-github-app-token'), name)
                    if uses(step, REVIEW_APP):
                        if job_id == 'queue-dependabot':
                            self.assertEqual(permissions(step), {'contents': 'write', 'pull-requests': 'write'})
                            continue
                        minted += 1
                        self.assertEqual(permissions(step)['members'], 'read', name)
            self.assertTrue(minted, name)
        rules = json.loads((ROOT / 'automation/github/repository-security.json').read_text())
        reviewers = next(rule['reviewers'] for rule in rules['environments']['package-cleanup']['protection_rules']
                         if rule['type'] == 'required_reviewers')
        self.assertEqual(reviewers, [{'type': 'Team', 'id': 20196962}])
        release = rules['environments']['release']
        self.assertEqual(release['protection_rules'], [{'type': 'branch_policy'}])
        self.assertFalse(release['can_admins_bypass'])
        self.assertEqual(release['deployment_branches'], [{'name': 'main', 'type': 'branch'}])

    def test_review_app_token_action_scopes_tokens_and_always_clears_the_key(self):
        import os
        import subprocess
        import tempfile
        action = yaml.safe_load((ROOT / '.github/actions/review-app-token/action.yml').read_text())
        steps = action['runs']['steps']
        self.assertEqual([s.get('id') for s in steps], ['permissions', None, 'token', None])
        resolve = steps[1]
        self.assertIn('finite-ci-secrets-run review-app --', resolve['run'])
        self.assertIn('--profile review-app', resolve['run'])
        self.assertIn('--scope review-app', resolve['run'])
        self.assertIn('"$REASON"', resolve['run'])
        self.assertEqual(resolve['env']['REASON'], '${{ inputs.reason }}')
        token = steps[2]
        self.assertTrue(uses(token, 'actions/create-github-app-token'))
        self.assertEqual(token['with']['owner'], '${{ github.repository_owner }}')
        self.assertEqual(token['with']['repositories'], '${{ github.event.repository.name }}')
        self.assertEqual(steps[3]['if'], 'always()')
        self.assertIn('FINITE_REVIEW_PRIVATE_KEY=\\n', steps[3]['run'])
        self.assertEqual(action['outputs']['token']['value'], '${{ steps.token.outputs.token }}')
        names = {k.removeprefix('permission-') for k in token['with'] if k.startswith('permission-')}
        for request, expected in [('contents: write\npull-requests: read\n', {'contents': 'write', 'pull-requests': 'read'}),
                                  ('', None), ('contents: admin', None), ('workflows: write', None),
                                  ('contents: read\ncontents: write', None), ('contents read', None)]:
            with self.subTest(request=request), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'output'
                result = subprocess.run(['bash', '-e', '-c', steps[0]['run']], capture_output=True, text=True,
                                        env={**os.environ, 'PERMISSIONS': request, 'GITHUB_OUTPUT': str(output)})
                if expected is None:
                    self.assertNotEqual(result.returncode, 0)
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                values = dict(line.split('=', 1) for line in output.read_text().splitlines())
                self.assertEqual(set(values), names)
                self.assertEqual({k: v for k, v in values.items() if v}, expected)


if __name__ == '__main__':
    unittest.main()
