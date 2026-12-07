#!/usr/bin/env python3
"""Keep delivery deadlines and privileged audit boundaries internally consistent."""
import json
import fnmatch
import os
from pathlib import Path
import re
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]


def workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text())


def action_allowed(action, selected):
    if not re.fullmatch(r'[^@\s]+@[0-9a-f]{40}', action):
        return False
    # GitHub's owned-actions setting covers both exact organization names.
    github_owned = action.partition('/')[0] in {'actions', 'github'}
    return (selected['github_owned_allowed'] and github_owned
            or any(fnmatch.fnmatchcase(action, pattern) for pattern in selected['patterns_allowed']))


def image_timeout(value, event, profile, vm_validation, publish):
    """Interpret only the reviewed bounded profile expression, never eval YAML."""
    if (event not in ('pull_request', 'merge_group', 'push', 'schedule', 'workflow_dispatch')
            or profile not in ('finite', 'finite-dev', 'finite-native', 'finite-native-dev')
            or type(vm_validation) is not bool or type(publish) is not bool):
        raise ValueError('Unknown image execution context')
    if type(value) is int and value > 0:
        return value
    if not isinstance(value, str):
        raise ValueError('Invalid image deadline')
    match = re.fullmatch(
        r"\$\{\{ inputs\.vm_validation && !inputs\.publish && "
        r"\(\(github\.event_name == 'pull_request' && inputs\.profile == 'finite'\) \|\| "
        r"\(github\.event_name == 'workflow_dispatch' && \(inputs\.profile == 'finite' \|\| "
        r"inputs\.profile == 'finite-dev'\)\)\) && ([1-9][0-9]*) \|\| ([1-9][0-9]*) \}\}",
        ' '.join(value.split()),
    )
    if not match:
        raise ValueError('Unreviewed image deadline expression')
    longer = vm_validation and not publish and (
        (event == 'pull_request' and profile == 'finite')
        or (event == 'workflow_dispatch' and profile in ('finite', 'finite-dev'))
    )
    return int(match[1] if longer else match[2])


class DeliveryPolicy(unittest.TestCase):
    def test_all_external_actions_are_allowed_without_verified_publisher_bypass(self):
        policy = json.loads((ROOT / 'automation/github/repository-security.json').read_text())['actions']
        selected = policy['selected_actions']
        self.assertFalse(selected['verified_allowed'])
        for path in (ROOT / '.github').rglob('*.yml'):
            for action in re.findall(r'\buses:\s*([^\s#]+)', path.read_text()):
                if action.startswith('$/'):
                    continue
                with self.subTest(path=path, action=action):
                    self.assertRegex(action, r'@[0-9a-f]{40}$')
                    self.assertTrue(action_allowed(action, selected), action)

    def test_selected_patterns_name_one_repository_and_still_require_full_sha(self):
        policy = json.loads((ROOT / 'automation/github/repository-security.json').read_text())['actions']
        selected = policy['selected_actions']
        # The allowlist names repositories; the exact commit is enforced by
        # required SHA pinning, the published-tag check and exact-head approval.
        self.assertIs(policy['sha_pinning_required'], True)
        self.assertEqual(selected['patterns_allowed'], sorted(set(selected['patterns_allowed'])))
        sha = 'a' * 40
        for pattern in selected['patterns_allowed']:
            with self.subTest(pattern=pattern):
                # Owner and repository are literal; only a subpath or the ref may vary.
                self.assertRegex(pattern, r'^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+(/[A-Za-z0-9._*/-]+)?@\*$')
                action = pattern.removesuffix('@*').replace('*', 'init')
                owner, _, rest = action.partition('/')
                self.assertTrue(action_allowed(action + '@' + sha, selected))
                for ref in ('v2', 'main', sha[:12], sha + 'a'):
                    self.assertFalse(action_allowed(action + '@' + ref, selected), ref)
                if owner not in ('actions', 'github'):
                    self.assertFalse(action_allowed('untrusted/' + rest + '@' + sha, selected))
                    self.assertFalse(action_allowed(owner + '-evil/' + rest + '@' + sha, selected))
                    self.assertFalse(action_allowed(action + '-evil@' + sha, selected))

    def test_github_owned_actions_require_exact_owner(self):
        selected = {'github_owned_allowed': True, 'patterns_allowed': []}
        sha = '9b3254085494b55a0f7c4c2b3d2d52cc712ce370'
        for action in ('github/codeql-action/init@' + sha,
                       'github/codeql-action/analyze@' + sha,
                       'actions/checkout@' + 'a' * 40):
            with self.subTest(action=action):
                self.assertTrue(action_allowed(action, selected))
        for owner in ('github-evil', 'actions-evil', 'unrelated'):
            with self.subTest(owner=owner):
                self.assertFalse(action_allowed(owner + '/checkout@' + sha, selected))

    def test_allowed_actions_still_require_full_sha(self):
        selected = {'github_owned_allowed': True, 'patterns_allowed': ['unrelated/action@*']}
        for action in ('github/codeql-action/init', 'actions/checkout', 'unrelated/action'):
            for ref in ('v1', 'a' * 39, 'a' * 41, 'g' * 40):
                with self.subTest(action=action, ref=ref):
                    self.assertFalse(action_allowed(action + '@' + ref, selected))

    def test_disabled_owned_actions_require_explicit_allowlist(self):
        selected = {'github_owned_allowed': False, 'verified_allowed': True, 'patterns_allowed': []}
        for action in ('github/codeql-action/init', 'actions/checkout', 'unrelated/action'):
            action += '@' + 'a' * 40
            with self.subTest(action=action):
                self.assertFalse(action_allowed(action, selected))
                self.assertTrue(action_allowed(action, {**selected, 'patterns_allowed': [action]}))

    def test_validation_fits_native_queue_deadline(self):
        jobs = workflow('build')['jobs']
        selection = max(jobs['impact']['timeout-minutes'], jobs['docs']['timeout-minutes'])
        sources = selection + jobs['checks']['timeout-minutes']
        scan = workflow('incoming-secret-scan')['jobs']['scan']['timeout-minutes']
        critical = max(sources, scan) + jobs['gate']['timeout-minutes']
        policy = json.loads((ROOT / 'automation/github/policies/main-merge-queue.json').read_text())
        queue = next(rule['parameters']['check_response_timeout_minutes']
                     for rule in policy['rules'] if rule['type'] == 'merge_queue')
        self.assertGreaterEqual(queue, critical + 20)

    def test_profile_deadlines_preserve_approved_caps(self):
        limit = workflow('image')['jobs']['build']['timeout-minutes']
        for event in ('pull_request', 'merge_group', 'push', 'schedule', 'workflow_dispatch'):
            for profile in ('finite', 'finite-dev', 'finite-native', 'finite-native-dev'):
                for vm in (False, True):
                    for publish in (False, True):
                        with self.subTest(event=event, profile=profile, vm=vm, publish=publish):
                            extended = (event, profile) in {
                                ('pull_request', 'finite'),
                                ('workflow_dispatch', 'finite'),
                                ('workflow_dispatch', 'finite-dev'),
                            }
                            expected = 150 if extended and vm and not publish else 120
                            self.assertEqual(image_timeout(limit, event, profile, vm, publish), expected)

    def test_unknown_deadlines_fail_closed(self):
        for value in (True, 0, -1, '150', '${{ 150 || 0 }}', '${{ inputs.vm_validation && !inputs.publish && 150 || 120 }}'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                image_timeout(value, 'merge_group', 'finite', True, False)

    def test_updater_continuation_is_bounded_and_never_substitutes_for_native_checks(self):
        operations = (ROOT / 'lib/ci-applications/dependency-operations.nix').read_text()
        helper = operations.split('queueDependabot =', 1)[0]
        self.assertIn('timeout 60s gh pr view', helper)
        self.assertIn('timeout 60s gh pr merge', helper)
        self.assertIn('--match-head-commit "$head_sha"', helper)
        for forbidden in ('gh run ', 'gh workflow run', 'gh pr update-branch', '/approve', '--admin', 'sleep '):
            with self.subTest(operation=forbidden):
                self.assertNotIn(forbidden, helper)

    def test_reconciliation_is_added_only_at_trusted_push_boundary(self):
        steps = workflow('build')['jobs']['impact']['steps']
        reconcile = next(step for step in steps if step.get('id') == 'reconcile')
        self.assertEqual(reconcile['if'], "steps.target.outputs.publication_only != 'true' && (inputs.reconcile || (github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main' && github.event_name == 'push'))")
        self.assertEqual(reconcile['env']['IMPACT'], '${{ toJSON(steps.impact.outputs) }}')
        impact = next(step for step in steps if step.get('id') == 'impact')
        self.assertEqual(impact['if'], "${{ !inputs.reconcile && steps.target.outputs.selected != 'true' }}")

    def test_audit_is_read_only_and_never_uses_update_credential(self):
        audit = workflow('repository-security')
        self.assertEqual(audit['permissions'], {'contents': 'read'})
        job = audit['jobs']['audit']
        self.assertEqual(job['if'], "github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main'")
        text = (ROOT / '.github/workflows/repository-security.yml').read_text()
        self.assertIn('vars.SECAUDIT_CLIENTID', text)
        self.assertIn('secrets.SECAUDIT_PEM', text)
        token = next(step for step in job['steps'] if step.get('id') == 'audit-token')
        self.assertEqual(token['with']['permission-administration'], 'read')
        self.assertEqual(token['with']['owner'], '${{ github.repository_owner }}')
        self.assertEqual(token['with']['repositories'], '${{ github.event.repository.name }}')
        self.assertNotIn('skip-token-revoke', token['with'])
        audit_step = next(step for step in job['steps'] if step.get('name') == 'Compare live settings with reviewed policy')
        self.assertEqual(audit_step['env']['GH_TOKEN'], '${{ steps.audit-token.outputs.token }}')
        self.assertNotIn('REPOSITORY_AUDIT_TOKEN', text)
        self.assertNotIn('MERGE_QUEUE_TOKEN', text)
        self.assertEqual(set(yaml.load(text, Loader=yaml.BaseLoader)['on']), {'schedule', 'workflow_dispatch'})
        self.assertIn('nix shell --file lib/ci-tools.nix ci-secrets-run ci-repository-security-audit', text)
        self.assertIn('finite-ci-secrets-run repository-read', audit_step['run'])
        self.assertEqual(token['with']['client-id'], '${{ env.SECAUDIT_CLIENTID }}')
        self.assertEqual(token['with']['private-key'], '${{ env.SECAUDIT_PEM }}')
        self.assertNotIn('nix run', text)
        self.assertIn('ci-repository-security-audit = import', (ROOT / 'lib/ci-tools.nix').read_text())

    def test_drift_issue_job_holds_no_audit_or_app_credential(self):
        audit = workflow('repository-security')
        self.assertEqual(set(audit['jobs']), {'audit', 'report'})
        job = audit['jobs']['audit']
        # The comparison job gains outputs only; it still cannot write anything.
        self.assertNotIn('permissions', job)
        self.assertEqual(job['outputs'], {'state': '${{ steps.result.outputs.state }}',
                                          'drift': '${{ steps.result.outputs.drift }}'})
        result = next(step for step in job['steps'] if step.get('id') == 'result')
        self.assertEqual(result['if'], 'always()')
        self.assertNotIn('env', result)
        report = audit['jobs']['report']
        self.assertEqual(report['needs'], ['audit'])
        self.assertEqual(report['permissions'], {'issues': 'write'})
        # An incomplete comparison must neither open nor close the issue.
        self.assertEqual(report['if'], "always() && (needs.audit.outputs.state == 'pass' || needs.audit.outputs.state == 'drift')")
        self.assertEqual(len(report['steps']), 1)
        step = report['steps'][0]
        self.assertNotIn('uses', step)
        self.assertEqual(step['env'], {
            'GH_TOKEN': '${{ github.token }}',
            'STATE': '${{ needs.audit.outputs.state }}',
            'DRIFT': '${{ needs.audit.outputs.drift }}',
            'RUN_URL': '${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}',
        })
        for forbidden in ('secrets.', 'steps.audit-token', 'DECIDER', 'SECAUDIT', '${{'):
            self.assertNotIn(forbidden, step['run'])

    def test_drift_issue_updates_or_reopens_the_same_record(self):
        step = workflow('repository-security')['jobs']['report']['steps'][0]
        cli = '''
gh() {
  if [[ $1 == api && $2 == --paginate ]]; then
    printf '%s' "$TRACKING"
  else
    printf '%s\\n' "$@"
  fi
}
'''
        for state, tracking, expected in (
            ('pass', '', []),
            ('pass', '17\tclosed', []),
            ('pass', '17\topen', ['issue', 'close', '17']),
            ('drift', '', ['issue', 'create']),
            ('drift', '17\topen', ['api', '--method', 'PATCH', 'repos/closure-labs/finite/issues/17']),
            ('drift', '17\tclosed', ['api', '--method', 'PATCH', 'repos/closure-labs/finite/issues/17']),
        ):
            with self.subTest(state=state, tracking=tracking):
                run = subprocess.run(['bash', '-c', cli + step['run']], text=True, capture_output=True,
                                     env={**os.environ, 'STATE': state, 'TRACKING': tracking,
                                          'GITHUB_REPOSITORY': 'closure-labs/finite',
                                          'RUN_URL': 'https://example.invalid/actions/runs/42',
                                          'DRIFT': 'actions.selected_actions.verified_allowed'})
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stdout.splitlines()[:len(expected)], expected)
                if not expected:
                    self.assertEqual(run.stdout, '')
                if state == 'drift':
                    self.assertIn('Drifted keys:\n\n- `actions.selected_actions.verified_allowed`\n', run.stdout)
                    self.assertIn('https://example.invalid/actions/runs/42', run.stdout)
                    if tracking:
                        self.assertIn('\nstate=open\n', run.stdout)


if __name__ == '__main__':
    unittest.main()
