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

    def test_only_bounded_reuse_service_receives_public_bot_login(self):
        workflow = (ROOT / '.github/workflows/publication.yml').read_text()
        security = workflow.split('\n  security:', 1)[1].split('\n  attest:', 1)[0]
        self.assertIn('FINITE_REVIEW_BOT_LOGIN: ${{ vars.FINITE_REVIEW_BOT_LOGIN }}', security)
        self.assertIn('GITHUB_SHA,FINITE_REVIEW_BOT_LOGIN', security)
        self.assertIn('--setenv=FINITE_REVIEW_BOT_LOGIN', security)
        scanner = (ROOT / 'scripts/bluebuild/security-run.sh').read_text()
        self.assertNotIn('--setenv=FINITE_REVIEW_BOT_LOGIN', scanner)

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
        # All PR-reachable jobs and the read-only shared payload producer.
        # The optional native VM tools benchmark is archived.
        self.assertNotIn('vm-tools-benchmark', jobs)
        for name in ('impact', 'docs', 'checks', 'payload', 'gate', 'repository-secrets'):
            job = jobs[name]
            self.assertTrue(all(value == 'read' for value in job.get('permissions', {}).values()), name)
            self.assertNotIn('secrets.', str(job), name)
            self.assertNotIn('secrets', job, name)
            for step in job.get('steps', []):
                if uses(step, 'actions/checkout'):
                    self.assertIs(step['with']['persist-credentials'], False)
                if 'setup-nix' in step.get('uses', ''):
                    self.assertNotIn('merge-queue-token', step.get('with', {}))
        self.assertIn("github.event_name == 'workflow_dispatch'", jobs['images']['if'])
        for guard in ("github.repository == 'closure-labs/finite'", "github.ref == 'refs/heads/main'",
                      "github.event_name == 'workflow_dispatch'"):
            self.assertIn(guard, jobs['publish']['if'])
        for event in ('schedule', 'push'):
            self.assertNotIn(f"github.event_name == '{event}'", jobs['publish']['if'])
        self.assertEqual(jobs['gate']['if'], "always() && github.event_name != 'pull_request_review'")
        self.assertEqual(set(jobs['gate']['needs']), {'impact', 'docs', 'checks', 'payload', 'images', 'publish', 'repository-secrets'})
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
        for name in ('docs', 'impact'):
            self.assertIn("github.event_name != 'pull_request_review'", jobs[name]['if'])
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

    def test_attestation_is_digest_bound_with_sbom_and_scoped_privileges(self):
        workflow = document('attest-image')
        job = workflow['jobs']['attest']
        permissions = job['permissions']
        for capability in ('id-token', 'attestations', 'packages'):
            self.assertEqual(permissions[capability], 'write')
        self.assertEqual(permissions['contents'], 'read')
        self.assertEqual(permissions['actions'], 'read')
        steps = [s for s in job['steps'] if uses(s, 'actions/attest')]
        self.assertEqual(len(steps), 2)
        for step in steps:
            self.assertRegex(step['uses'], r'@[0-9a-f]{40}$')
            self.assertIn('digest', str(step['with'].get('subject-digest', '')))
            self.assertTrue(step['with'].get('push-to-registry'))
        references = [s for s in steps if s['with'].get('predicate-type') ==
                      'https://github.com/closure-labs/finite/blob/main/docs/automation/sbom-reference-v1.md']
        self.assertEqual(len(references), 1)
        self.assertEqual(references[0]['with']['predicate-path'], '.bluebuild/sbom-attestation/sbom-reference.json')
        self.assertTrue(any('--publish-reference' in s.get('run', '') for s in job['steps']))
        self.assertNotIn('COSIGN_PRIVATE_KEY', (WORKFLOWS / 'attest-image.yml').read_text())
        publication = document('publication')
        self.assertIn('attest', publication['jobs']['sign']['needs'])
        self.assertIn('security', publication['jobs']['sign']['needs'])

    def test_review_app_profile_resolution_and_small_token_scope(self):
        job = document('build')['jobs']['prepare-release']
        steps = job['steps']
        token_index = next(i for i, s in enumerate(steps) if uses(s, REVIEW_APP))
        self.assertEqual(steps[token_index]['id'], 'decision-app')
        self.assertEqual(permissions(steps[token_index]),
                         {'administration': 'read', 'actions': 'read', 'contents': 'write',
                          'pull-requests': 'write', 'members': 'read'})
        self.assertFalse(any(uses(s, 'actions/create-github-app-token') for s in steps))
        proposal = next(s for s in steps if s.get('name') == 'Propose the single official release approval')
        origin = next(s for s in steps if s.get('name') == 'Retain qualified product manifest')
        self.assertLess(steps.index(origin), steps.index(proposal))
        self.assertEqual(origin['with']['path'], '.bluebuild/release-product-manifest.json')
        self.assertFalse(any(s.get('with', {}).get('path') == '.bluebuild/release-set-packet/' for s in steps))
        self.assertEqual(origin['with']['retention-days'], 90)
        self.assertEqual(proposal['env']['REGISTRY_TOKEN'], '${{ github.token }}')
        self.assertEqual(proposal['env']['GH_TOKEN'], '${{ steps.decision-app.outputs.token }}')
        self.assertIn('propose --kind release-set', proposal['run'])

    def test_official_bundle_has_one_isolated_signer_and_distinct_publisher_credentials(self):
        jobs = release_jobs()
        self.assertFalse((WORKFLOWS / 'publish-release-set.yml').exists())
        for name, job in jobs.items():
            self.assertEqual(job['name'], 'Publish release / ' + name)
            self.assertIn('proposal', job['concurrency']['group'])
            self.assertFalse(job['concurrency']['cancel-in-progress'])
        self.assertIn('needs.impact.outputs.proposal', jobs['prepare']['if'])
        self.assertFalse((WORKFLOWS / 'release-set.yml').exists())
        self.assertEqual(document('build')['jobs']['prepare-release']['concurrency']['group'],
                         'finite-release-set-preparation-${{ inputs.prepare_run || github.run_id }}')
        self.assertEqual(jobs['sign']['environment'], 'release')
        self.assertEqual(jobs['sign']['needs'], 'release-prepare')
        self.assertEqual(jobs['publish']['needs'], ['release-prepare', 'release-sign'])
        self.assertEqual(jobs['prepare']['permissions']['contents'], 'read')
        self.assertEqual(jobs['sign']['permissions']['contents'], 'read')
        self.assertEqual(jobs['publish']['permissions']['contents'], 'read')
        sign_steps = jobs['sign']['steps']
        key_step = next(i for i, step in enumerate(sign_steps) if 'COSIGN_PRIVATE_KEY' in step.get('env', {}))
        self.assertTrue(any('execute-release-set.py check' in step.get('run', '') for step in sign_steps[:key_step]))
        self.assertNotIn('nix develop', sign_steps[key_step]['run'])
        self.assertIn('finite-ci-secrets-run release-signing', sign_steps[key_step]['run'])
        for job in ('prepare', 'publish'):
            self.assertFalse(any('COSIGN_PRIVATE_KEY' in step.get('env', {}) for step in jobs[job]['steps']))
        publisher = jobs['publish']['steps'][-1]
        self.assertNotEqual(publisher['env']['GH_TOKEN'], publisher['env']['RELEASE_PUBLISH_TOKEN'])
        self.assertTrue(any('execute-release-set.py download' in step.get('run', '') for step in jobs['publish']['steps']))
        self.assertEqual(publisher['env']['RELEASE_PUBLISH_TOKEN'], '${{ secrets.MERGE_QUEUE_PAT }}')
        self.assertIn('finite-ci-secrets-run release-set-publishing', publisher['run'])
        self.assertNotIn('nix develop', publisher['run'])
        for name in ('prepare', 'sign'):
            self.assertNotIn('MERGE_QUEUE_PAT', str(jobs[name]))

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

    def test_long_release_transfers_precede_fresh_authority_credentials(self):
        jobs = release_jobs()
        for name in ('prepare', 'sign', 'publish'):
            steps = jobs[name]['steps']
            transfer = next(i for i, step in enumerate(steps) if
                            ('execute-release-set.py stage' if name == 'prepare' else 'execute-release-set.py download')
                            in step.get('run', ''))
            fresh = next(i for i, step in enumerate(steps) if step.get('id') == 'authority-token')
            self.assertLess(transfer, fresh, name)
            self.assertTrue(uses(steps[fresh], REVIEW_APP), name)
            authority_steps = [step for step in steps[fresh + 1:] if step.get('env', {}).get('GH_TOKEN') ==
                               '${{ steps.authority-token.outputs.token }}']
            self.assertTrue(authority_steps, name)
        stage = next(step for step in jobs['prepare']['steps'] if 'execute-release-set.py stage' in step.get('run', ''))
        self.assertEqual(stage['env']['ARTIFACT_READ_TOKEN'], '${{ github.token }}')
        rescan = next(step for step in jobs['prepare']['steps'] if step.get('id') == 'prepare')
        self.assertIn('prepare --staged', rescan['run'])
        self.assertNotIn('ARTIFACT_READ_TOKEN', rescan['env'])

    def test_publication_stages_then_renews_before_commit_and_downloads_use_job_token(self):
        jobs = release_jobs()
        self.assertEqual([jobs[name]['timeout-minutes'] for name in ('prepare', 'sign', 'publish')], [240, 180, 240])
        for name in ('sign', 'publish'):
            transfer = next(step for step in jobs[name]['steps'] if 'execute-release-set.py download' in step.get('run', ''))
            self.assertEqual(transfer['env']['ARTIFACT_READ_TOKEN'], '${{ github.token }}')
        steps = jobs['publish']['steps']
        stage = next(i for i, step in enumerate(steps) if 'execute-release-set.py stage-publication' in step.get('run', ''))
        fresh = next(i for i, step in enumerate(steps) if step.get('id') == 'commit-authority-token')
        commit = next(i for i, step in enumerate(steps) if 'execute-release-set.py commit-publication' in step.get('run', ''))
        self.assertLess(stage, fresh)
        self.assertLess(fresh, commit)
        self.assertTrue(uses(steps[fresh], REVIEW_APP))
        self.assertEqual(steps[commit]['env']['GH_TOKEN'], '${{ steps.commit-authority-token.outputs.token }}')
        self.assertTrue(all(value == 'read' for value in permissions(steps[fresh]).values()))

    def test_all_decision_and_release_tokens_can_verify_the_pinned_team(self):
        for name in ('decision-authority', 'decision-proposals', 'build'):
            minted = 0
            for job in document(name)['jobs'].values():
                for step in job.get('steps', []):
                    self.assertFalse(uses(step, 'actions/create-github-app-token'), name)
                    if uses(step, REVIEW_APP):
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
