#!/usr/bin/env python3
"""Keep delivery deadlines and privileged audit boundaries internally consistent."""
import json
import fnmatch
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
SPEC = importlib.util.spec_from_file_location('security_report', ROOT / 'scripts/ci/repository-security-report.py')
security_report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(security_report)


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
        # determinate-nix-action invokes the installer inside its upstream
        # composite. Scanning local uses entries cannot discover this dependency.
        self.assertIn('DeterminateSystems/nix-installer-action@*', selected['patterns_allowed'])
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

    def test_reusable_builder_accepts_only_active_profile_channel_pairs(self):
        steps = workflow('image')['jobs']['build']['steps']
        guard = next(step for step in steps if step.get('name') == 'Validate active image channel')
        checkout = next(step for step in steps if step.get('uses', '').startswith('actions/checkout@'))
        self.assertLess(steps.index(guard), steps.index(checkout))
        self.assertNotIn('if', guard)
        active = ('finite', 'finite-dev')
        profiles = (*active, 'finite-native', 'finite-native-dev', '', '*')
        for profile in profiles:
            for channel in profiles:
                with self.subTest(profile=profile, channel=channel):
                    result = subprocess.run(['bash', '-eu', '-c', guard['run']], capture_output=True,
                                            env={'PATH': os.environ['PATH'], 'PROFILE': profile, 'CHANNEL': channel})
                    self.assertEqual(result.returncode == 0, profile in active and profile == channel)

    def test_reusable_attestation_rejects_native_before_checkout(self):
        steps = workflow('attest-image')['jobs']['attest']['steps']
        guard = next(step for step in steps if step.get('name') == 'Validate immutable subject and producer artifact')
        checkout = next(step for step in steps if step.get('uses', '').startswith('actions/checkout@'))
        self.assertLess(steps.index(guard), steps.index(checkout))
        self.assertNotIn('if', guard)
        for profile in ('finite', 'finite-dev', 'finite-native', 'finite-native-dev'):
            with self.subTest(profile=profile):
                env = {'PATH': os.environ['PATH'], 'PROFILE': profile, 'DIGEST': 'sha256:' + 'a' * 64,
                       'EVIDENCE': f'security-{profile}-7-1', 'GITHUB_RUN_ID': '7',
                       'GITHUB_RUN_ATTEMPT': '1', 'EVIDENCE_ATTEMPT': '1'}
                result = subprocess.run(['bash', '-eu', '-c', guard['run']], capture_output=True, env=env)
                self.assertEqual(result.returncode == 0, profile in ('finite', 'finite-dev'))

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

    def test_automatic_events_preserve_checks_without_selecting_legacy_images(self):
        build = workflow('build')
        events = build.get('on', build.get(True))
        self.assertEqual(events['push'], {'branches': ['main']})
        self.assertNotIn('schedule', events)
        jobs = build['jobs']
        steps = jobs['impact']['steps']
        self.assertNotIn('reconcile', events['workflow_dispatch']['inputs'])
        self.assertNotIn('reconcile', json.dumps(jobs['impact']))
        impact = next(step for step in steps if step.get('id') == 'impact')
        self.assertEqual(impact['if'], "steps.target.outputs.selected != 'true'")
        for key in ('checks', 'nix', 'profiles'):
            self.assertEqual(jobs['impact']['outputs'][key],
                             "${{ steps.target.outputs.%s || steps.impact.outputs.%s }}" %
                             (key, key))

        self.assertNotIn('release', {step.get('id') for step in steps})
        self.assertNotIn('--build-selection', json.dumps(steps))
        publish = jobs['publish']['if']
        self.assertIn("needs.payload.result == 'skipped'", publish)
        self.assertIn("inputs.resume_run != '' && inputs.resume_digest != ''", publish)
        self.assertNotIn("needs.payload.result == 'success'", publish)
        self.assertEqual(jobs['gate']['env']['RESUME_CANDIDATE'],
                         "${{ inputs.resume_run != '' && inputs.resume_digest != '' }}")
        checks = {step.get('id'): step for step in jobs['checks']['steps']}
        self.assertEqual(checks['selection']['if'], "github.event_name == 'workflow_dispatch'")
        self.assertEqual(checks['selection']['run'], 'python3 scripts/ci/payloads.py')
        self.assertEqual(checks['selection']['env']['IMPACT'], "${{ toJSON(needs.impact.outputs) }}")
        self.assertNotIn('native', checks)
        self.assertNotIn('native_channel', jobs['checks']['outputs'])
        self.assertNotIn('native_profiles', jobs['impact']['outputs'])
        self.assertEqual(jobs['gate']['env']['TRUSTED_PUBLICATION'],
                         "${{ github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main' && "
                         "github.event_name == 'workflow_dispatch' }}")

    def test_vintage_release_jobs_require_the_explicit_paired_dispatch(self):
        jobs = workflow('build')['jobs']
        self.assertNotIn('prepare-release', jobs)
        for name in ('release-prepare', 'release-sign', 'release-publish'):
            with self.subTest(job=name):
                guard = jobs[name]['if']
                for check in ("!cancelled()", "github.repository == 'closure-labs/finite'",
                              "github.ref == 'refs/heads/main'", "github.event_name == 'workflow_dispatch'",
                              "inputs.target == 'finite-vintage-pair'"):
                    self.assertIn(check, guard)
                self.assertNotIn('||', guard)
                self.assertIn("inputs.proposal_hash != ''", guard)
                for need in ([jobs[name]['needs']] if isinstance(jobs[name]['needs'], str) else jobs[name]['needs']):
                    self.assertIn(f"needs.{need}.result == 'success'", guard)
                origin = 'impact.outputs.proposal' if name == 'release-prepare' else 'release-prepare.outputs.proposal_hash'
                self.assertIn(f"needs.{origin} == inputs.proposal_hash", guard)
        self.assertEqual(jobs['release-prepare']['needs'], ['impact', 'gate'])

    def test_obsolete_automatic_recovery_requests_stop_before_selection(self):
        build = workflow('build')
        events = build.get('on', build.get(True))
        inputs = events['workflow_dispatch']['inputs']
        for obsolete in ('recovery_revision', 'manual_recovery', 'decision_request', 'prepare_run'):
            self.assertNotIn(obsolete, inputs)
        steps = build['jobs']['impact']['steps']
        guard = next(step for step in steps if step.get('name') == 'Reject bot build dispatches')
        target = next(step for step in steps if step.get('id') == 'target')
        self.assertLess(steps.index(guard), steps.index(target))
        self.assertNotIn('if', guard)
        for key in ('resume_run', 'resume_digest'):
            self.assertIn(key, inputs)
            self.assertEqual(target['env'][key.upper()], "${{ inputs." + key + " || '' }}")
        env = {'PATH': os.environ['PATH'], 'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_ACTOR': 'cl-decider[bot]'}

        def allowed(**change):
            return subprocess.run(['bash', '-eu', '-c', guard['run']], env=env | change, capture_output=True).returncode == 0

        self.assertTrue(allowed(GITHUB_ACTOR='maintainer'))
        for event in ('push', 'merge_group', 'pull_request'):
            self.assertTrue(allowed(GITHUB_EVENT_NAME=event))
        self.assertFalse(allowed())
        self.assertFalse(allowed(GITHUB_ACTOR='github-actions[bot]', RECOVERY_REVISION='b' * 40))
        self.assertFalse(allowed(MANUAL_RECOVERY='true', DECISION_REQUEST='a' * 64))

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
        self.assertEqual(result['if'], "always() && !cancelled() && steps.checkout.outcome == 'success'")
        self.assertEqual(result['env'], {'COMPARE_OUTCOME': '${{ steps.compare.outcome }}'})
        report = audit['jobs']['report']
        self.assertEqual(report['needs'], ['audit'])
        self.assertEqual(report['permissions'], {'contents': 'read', 'issues': 'write'})
        self.assertIn('always() && !cancelled()', report['if'])
        self.assertIn("github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main'", report['if'])
        self.assertIn("needs.audit.result == 'success' || needs.audit.result == 'failure'", report['if'])
        checkout, step = report['steps']
        self.assertFalse(checkout['with']['persist-credentials'])
        self.assertRegex(checkout['uses'], r'^actions/checkout@[0-9a-f]{40}$')
        self.assertEqual(step['env'], {
            'GH_TOKEN': '${{ github.token }}',
            'AUDIT_STATE': '${{ needs.audit.outputs.state }}',
            'AUDIT_DRIFT': '${{ needs.audit.outputs.drift }}',
            'AUDIT_RESULT': '${{ needs.audit.result }}',
        })
        for forbidden in ('secrets.', 'steps.audit-token', 'DECIDER', 'SECAUDIT', '${{'):
            self.assertNotIn(forbidden, step['run'])


class RepositorySecurityReport(unittest.TestCase):
    run_url = 'https://github.com/closure-labs/finite/actions/runs/42'
    drift = 'actions.selected_actions.verified_allowed'
    environment = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': security_report.REPOSITORY,
                   'GITHUB_REF': 'refs/heads/main', 'GITHUB_WORKFLOW_REF': security_report.WORKFLOW,
                   'GITHUB_EVENT_NAME': 'schedule', 'GITHUB_RUN_ID': '42'}

    def issue(self, number=17, state='open', **fields):
        return {'number': number, 'state': state, 'title': security_report.TITLE, 'user': security_report.BOT.copy(),
                'body': security_report.MARKER + '\nPrior result', **fields}

    def live_report(self):
        repo = 'repos/closure-labs/finite'
        page = '?per_page=100&page=1'
        paths = ['', '/actions/permissions', '/actions/permissions/selected-actions', '/actions/permissions/workflow',
                 '/automated-security-fixes', '/vulnerability-alerts', '/environments' + page,
                 '/rules/branches/main' + page, '/rulesets/20912451']
        for name in ('boot-signing', 'package-cleanup', 'image-signing', 'release', 'native-iso-publication'):
            path = '/environments/' + name
            paths.extend([path, path + '/deployment-branch-policies' + page, path + '/deployment_protection_rules' + page])
        return {'schema': 1, 'repository': security_report.REPOSITORY, 'status': 'pass', 'drift': [],
                'coverage': 'partial', 'coverageScope': 'reviewed repository policy', 'unavailable': [],
                'inspected': [repo + path for path in paths],
                'excluded': ['legacy branch protection (effective rulesets checked)',
                             'organization membership and secret access', 'environment secret values',
                             repo + '/rulesets/20912451.bypass_actors: not visible in read-only App mode; '
                             'requires a separate administrator CLI audit']}

    def test_projection_only_accepts_valid_live_reports_matching_comparison(self):
        document = self.live_report()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'report.json'
            self.assertEqual(security_report.summarize(path, 'failure'), ('unavailable', []))
            for changes, outcome, expected in (
                ({}, 'success', ('pass', [])),
                ({'coverage': 'complete', 'excluded': document['excluded'][:-1]}, 'success', ('pass', [])),
                ({'inspected': document['inspected'][::-1]}, 'success', ('pass', [])),
                ({'status': 'drift', 'drift': [self.drift]}, 'failure', ('drift', [self.drift])),
                ({'status': 'drift', 'drift': ['environments.native-iso-publication'],
                  'inspected': document['inspected'][:-3]}, 'failure', ('drift', ['environments.native-iso-publication'])),
                ({}, 'failure', ('unavailable', [])),
                ({'status': 'drift', 'drift': [self.drift]}, 'success', ('unavailable', [])),
                ({}, 'skipped', ('unavailable', [])),
                ({'inspected': ['snapshot']}, 'success', ('unavailable', [])),
                ({'repository': 'other/repo'}, 'success', ('unavailable', [])),
                ({'status': 'drift', 'drift': ['invalid\nkey']}, 'failure', ('unavailable', [])),
                ({'unavailable': ['incomplete read']}, 'success', ('unavailable', [])),
            ):
                with self.subTest(changes=changes, outcome=outcome):
                    path.write_text(json.dumps({**document, **changes}))
                    self.assertEqual(security_report.summarize(path, outcome), expected)

    def test_incomplete_or_inconsistent_evidence_cannot_close_a_drift_alert(self):
        doc = self.live_report()
        reads, excluded = doc['inspected'], doc['excluded']
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'report.json'
            for item in reads:
                with self.subTest(missing=item):
                    path.write_text(json.dumps(dict(doc, inspected=[p for p in reads if p != item])))
                    self.assertEqual(security_report.summarize(path, 'success'), ('unavailable', []))
            for changes in (
                {'inspected': [reads[3]]}, {'inspected': reads + [reads[0]]},
                {'inspected': reads[:-1] + ['repos/other/repo/environments/release']},
                {'inspected': reads + [None]}, {'coverage': 'complete'},
                {'excluded': excluded[:-1]}, {'excluded': excluded + [excluded[0]]},
                {'excluded': excluded + ['unknown control']}, {'excluded': []},
            ):
                with self.subTest(changes=changes):
                    path.write_text(json.dumps({**doc, **changes}))
                    self.assertEqual(security_report.summarize(path, 'success'), ('unavailable', []))
            path.write_text('{"inspected":[],' + json.dumps(doc)[1:])
            self.assertEqual(security_report.summarize(path, 'success'), ('unavailable', []))
            del doc['excluded']
            path.write_text(json.dumps(doc))
            output = Path(temporary) / 'output'
            env = dict(self.environment, COMPARE_OUTCOME='success', GITHUB_OUTPUT=str(output))
            self.assertEqual(security_report.main(['summarize', str(path)], env), 1)
            self.assertEqual(output.read_text(), 'state=unavailable\ndrift=\n')

    def test_pass_uses_checked_in_environment_names_and_page_boundaries(self):
        doc = self.live_report()
        policy = json.loads((security_report.POLICY_DIR / 'repository-security.json').read_bytes())
        env = policy['environments'].pop('release')
        env['deployment_branches'] = [{'name': f'topic-{i}', 'type': 'branch'} for i in range(100)]
        policy['environments']['release/test'] = env
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'policies').mkdir()
            rules = Path('policies/main-merge-queue.json')
            (root / rules).write_bytes((security_report.POLICY_DIR / rules).read_bytes())
            (root / 'repository-security.json').write_text(json.dumps(policy))
            with patch.object(security_report, 'POLICY_DIR', root):
                self.assertFalse(security_report.complete_pass(doc))
                doc['inspected'] = [p.replace('/release', '/release%2Ftest') for p in doc['inspected']]
                self.assertFalse(security_report.complete_pass(doc))
                doc['inspected'].append('repos/closure-labs/finite/environments/release%2Ftest/'
                                        'deployment-branch-policies?per_page=100&page=2')
                self.assertTrue(security_report.complete_pass(doc))

    def test_report_distinguishes_drift_and_protected_unavailability(self):
        for state in ('', 'unavailable', 'pass'):
            self.assertEqual(security_report.report_inputs(state, '', 'failure'), ('unavailable', []))
        self.assertEqual(security_report.report_inputs('drift', self.drift, 'failure'), ('drift', [self.drift]))
        for inputs in (('pass', self.drift, 'success'), ('drift', '', 'failure'), ('drift', self.drift, 'success'),
                       ('unavailable', '', 'skipped'), ('unavailable', '', 'cancelled'), ('unknown', '', 'failure')):
            with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                security_report.report_inputs(*inputs)

    def test_only_trusted_main_audit_workflow_can_write(self):
        self.assertEqual(security_report.context(self.environment), self.run_url)
        for key, value in (('GITHUB_WORKFLOW_REF', 'other.yml'), ('GITHUB_REF', 'refs/heads/topic'),
                           ('GITHUB_EVENT_NAME', 'pull_request'), ('GITHUB_RUN_ID', 'invalid')):
            with self.subTest(key=key), patch.object(security_report, 'write_issue') as write, self.assertRaises(ValueError):
                security_report.main(['report'], {**self.environment, key: value})
            write.assert_not_called()

    def test_create_update_reopen_preserve_and_close_the_single_tracked_issue(self):
        for state, issues, method in (
                ('pass', [], None), ('pass', [self.issue(state='closed')], None),
                ('pass', [self.issue()], 'PATCH'), ('drift', [], 'POST'),
                ('drift', [self.issue()], 'PATCH'), ('drift', [self.issue(state='closed')], 'PATCH'),
                ('unavailable', [], 'POST'), ('unavailable', [self.issue()], 'PATCH')):
            with self.subTest(state=state, issues=issues):
                read, write = Mock(return_value=issues), Mock()
                keys = [self.drift] if state == 'drift' else []
                security_report.reconcile(state, keys, self.run_url, read, write)
                read.assert_called_once_with(security_report.ISSUES + '?state=all&creator=github-actions%5Bbot%5D&per_page=100&page=1')
                if method is None:
                    write.assert_not_called()
                    continue
                endpoint, operation, data = write.call_args.args
                self.assertEqual(operation, method)
                self.assertEqual(endpoint, security_report.ISSUES + ('/17' if issues else ''))
                if state == 'pass':
                    self.assertEqual(data, {'state': 'closed', 'state_reason': 'completed'})
                    continue
                self.assertIn(self.run_url, data['body'])
                self.assertTrue(data['body'].startswith(security_report.MARKER + '\n'))
                if state == 'drift':
                    self.assertIn(self.drift, data['body'])
                else:
                    self.assertIn('could not verify', data['body'])

    def test_issue_identity_preserves_lookalikes_and_requires_complete_unique_listing(self):
        unrelated = [self.issue(number=101, body='unmarked'),
                     self.issue(number=102, user={**security_report.BOT, 'id': 2}),
                     self.issue(number=103, pull_request={'url': 'example'})]
        first_page = [{'number': number} for number in range(1, 101)]
        second_page = [*unrelated, self.issue(number=104)]
        read = Mock(side_effect=[first_page, second_page])
        write = Mock()
        security_report.reconcile('pass', [], self.run_url, read, write)
        self.assertEqual([call.args[0].rsplit('=', 1)[-1] for call in read.call_args_list], ['1', '2'])
        self.assertEqual(write.call_args.args[0], security_report.ISSUES + '/104')
        for pages in ([first_page, [self.issue(number=2)]], [[self.issue(11), self.issue(12)]],
                      [[{'number': i + 100 * page} for i in range(1, 101)] for page in range(security_report.PAGE_LIMIT)]):
            write = Mock()
            with self.subTest(pages=len(pages)), self.assertRaises(ValueError):
                security_report.reconcile('pass', [], self.run_url, Mock(side_effect=pages), write)
            write.assert_not_called()

    def test_retries_and_later_audits_preserve_unchanged_open_alerts(self):
        for state, keys in (('drift', [self.drift]), ('unavailable', [])):
            write = Mock()
            security_report.reconcile(state, keys, self.run_url, Mock(return_value=[]), write)
            issue = self.issue(body=write.call_args.args[2]['body'])
            self.assertIn('/actions/workflows/repository-security.yml', issue['body'])
            write.reset_mock()
            for url in (self.run_url, security_report.RUNS + '43'):
                with self.subTest(state=state, url=url):
                    security_report.reconcile(state, keys, url, Mock(return_value=[issue]), write)
                    write.assert_not_called()

    def test_changes_reopening_and_invalid_links_refresh_the_alert(self):
        write = Mock()
        security_report.reconcile('drift', [self.drift], self.run_url, Mock(return_value=[]), write)
        body = write.call_args.args[2]['body']
        later = security_report.RUNS + '43'
        for issue, state, keys in (
                (self.issue(body=body), 'drift', [self.drift, 'environments.native-iso-publication']),
                (self.issue(body=body), 'unavailable', []),
                (self.issue(body=body, state='closed'), 'drift', [self.drift]),
                (self.issue(body=body.replace(self.run_url, 'https://example.org/42')), 'drift', [self.drift])):
            with self.subTest(issue=issue, state=state):
                write.reset_mock()
                security_report.reconcile(state, keys, later, Mock(return_value=[issue]), write)
                write.assert_called_once()
                endpoint, method, data = write.call_args.args
                self.assertEqual((endpoint, method, data['state']), (security_report.ISSUES + '/17', 'PATCH', 'open'))
                self.assertIn(later, data['body'])
                self.assertNotIn(self.run_url, data['body'])
                for key in keys:
                    self.assertIn(key, data['body'])


if __name__ == '__main__':
    unittest.main()
