#!/usr/bin/env python3
"""Execution approval never becomes review, queue or publication authority."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
spec = importlib.util.spec_from_file_location('admission', ROOT / 'scripts/ci/ci-run-admission.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
HEAD = 'a' * 40


class Admission(unittest.TestCase):
    def setUp(self):
        self.rules = mod.policy()
        self.repo = {'id': self.rules['repositoryId'], 'full_name': self.rules['repository']}
        self.author = {'type': 'Bot', 'login': 'cl-decider[bot]', 'id': 344936881}
        self.pr = {'number': 7, 'state': 'open', 'draft': True, 'user': deepcopy(self.author),
                   'base': {'ref': 'main', 'repo': self.repo},
                   'head': {'sha': HEAD, 'ref': 'topic', 'repo': {'id': 99, 'full_name': 'fork/finite'}}}
        self.run = {'id': 40, 'run_attempt': 1, 'repository': self.repo,
                    'event': 'pull_request', 'path': '.github/workflows/build.yml', 'workflow_id': 50,
                    'head_sha': HEAD, 'head_branch': 'topic', 'head_repository': self.pr['head']['repo'],
                    'status': 'completed', 'conclusion': 'action_required', 'pull_requests': [{'number': 7}]}
        self.workflow = {'id': 50, 'path': self.run['path'], 'state': 'active'}
        self.members = {'human': 123}
        self.membership = {'state': 'active', 'role': 'member'}
        self.permission = {'permission': 'admin', 'role_name': 'admin'}
        self.posts = []
        self.pr_reads = self.run_reads = 0
        self.move = self.revoke = False
        self.env = {'GITHUB_REPOSITORY': self.rules['repository'], 'GITHUB_EVENT_NAME': 'workflow_run'}
        self.event = {'workflow_run': {'id': self.run['id']}}

    def api(self, endpoint):
        if endpoint.endswith('/pulls/7'):
            self.pr_reads += 1
            value = deepcopy(self.pr)
            if self.move and self.pr_reads > 1: value['head']['sha'] = 'b' * 40
            return value
        if endpoint.endswith('/actions/runs/40'):
            self.run_reads += 1
            return deepcopy(self.run)
        if endpoint.endswith('/actions/workflows/50'): return deepcopy(self.workflow)
        if '/actions/runs?' in endpoint:
            return {'total_count': 1, 'workflow_runs': [deepcopy(self.run)]}
        if '/pulls?state=open&base=main&head=' in endpoint: return [{'number': 7}]
        if endpoint.endswith('/teams/super-admins'):
            return {'id': 20196962, 'slug': 'super-admins', 'organization': {'login': 'closure-labs'}}
        if '/teams/super-admins/members?' in endpoint:
            if self.revoke and self.pr_reads > 2: return []
            return [{'id': identity, 'login': login, 'type': 'User'} for login, identity in self.members.items()]
        if '/teams/super-admins/memberships/' in endpoint: return deepcopy(self.membership)
        if '/collaborators/' in endpoint: return deepcopy(self.permission)
        raise AssertionError(endpoint)

    def approve(self, **kwargs):
        return mod.approve(self.rules, 7, HEAD, [40], api=kwargs.get('api', self.api),
                           post=kwargs.get('post', self.posts.append))

    def human(self):
        self.pr['user'] = {'id': 123, 'login': 'human', 'type': 'User'}

    def test_draft_and_ready_decider_runs_are_approved_without_review(self):
        for draft in (True, False):
            self.pr['draft'] = draft
            result = self.approve()
            self.assertEqual(result['runs'][0]['status'], 'execution-approved')
            self.assertFalse(result['grantsMergeApproval'])
            self.assertFalse(result['authorizesPublication'])
        self.assertEqual(self.posts, ['repos/closure-labs/finite/actions/runs/40/approve'] * 2)

    def test_live_super_admin_membership_and_permission_are_required(self):
        self.human()
        self.assertEqual(self.approve()['status'], 'checked')
        self.assertEqual(len(self.posts), 1)
        for change in ('removed', 'pending', 'maintainer-only', 'write-only'):
            with self.subTest(change=change):
                self.setUp();self.human()
                if change in ('removed', 'maintainer-only'): self.members = {}
                elif change == 'pending': self.membership['state'] = 'pending'
                else: self.permission['role_name'] = 'write'
                self.assertEqual(self.approve()['status'], 'manual-execution-approval-required')
                self.assertEqual(self.posts, [])

    def test_bot_login_or_type_spoof_and_wrong_immutable_id_cannot_approve(self):
        for change in ({'id': 999}, {'login': 'other[bot]'}, {'id': True}):
            with self.subTest(change=change):
                self.setUp();self.pr['user'].update(change)
                self.assertEqual(self.approve()['status'], 'manual-execution-approval-required')
                self.assertEqual(self.posts, [])

    def test_invalid_human_identity_is_rejected_before_approval(self):
        self.pr['user']['type'] = 'User'
        with self.assertRaisesRegex(ValueError, 'Invalid immutable human'): self.approve()
        self.assertEqual(self.posts, [])

    def test_all_reviewed_ci_workflows_can_start_but_no_other_workflow_can(self):
        for path in self.rules['workflows']:
            with self.subTest(path=path):
                self.setUp();self.run['path'] = self.workflow['path'] = path
                self.assertEqual(self.approve()['status'], 'checked')
                self.assertEqual(len(self.posts), 1)

    def test_forged_super_admin_team_identity_is_rejected(self):
        self.human()
        def api(endpoint):
            value = self.api(endpoint)
            if endpoint.endswith('/teams/super-admins'): value['id'] = 999
            return value
        with self.assertRaisesRegex(ValueError, 'pinned team'): self.approve(api=api)
        self.assertEqual(self.posts, [])

    def test_native_author_identity_swap_cannot_reuse_membership(self):
        self.human();self.pr['user']['id'] = 999
        with self.assertRaisesRegex(ValueError, 'identity differs'): self.approve()
        self.assertEqual(self.posts, [])

    def test_revoked_or_moved_pr_cannot_be_approved(self):
        for change in ('head', 'closed', 'base', 'base-repository'):
            with self.subTest(change=change):
                self.setUp()
                if change == 'head': self.move = True
                elif change == 'closed': self.pr['state'] = 'closed'
                elif change == 'base': self.pr['base']['ref'] = 'other'
                else: self.pr['base']['repo'] = {'id': 9, 'full_name': 'attacker/repo'}
                with self.assertRaises(ValueError): self.approve()
                self.assertEqual(self.posts, [])
        self.setUp();self.human();self.revoke = True
        with self.assertRaisesRegex(ValueError, 'authority changed'): self.approve()
        self.assertEqual(self.posts, [])

    def test_forged_or_mismatched_run_origins_cannot_be_approved(self):
        for change in ({'head_sha': 'b' * 40}, {'event': 'workflow_dispatch'}, {'event': 'merge_group'},
                       {'head_branch': 'other'}, {'path': '.github/workflows/publication.yml'},
                       {'repository': {'id': 99, 'full_name': 'closure-labs/finite'}},
                       {'head_repository': {'id': 98, 'full_name': 'fork/finite'}}, {'run_attempt': True}):
            with self.subTest(change=change):
                self.setUp();self.run.update(change)
                with self.assertRaises(ValueError): self.approve()
                self.assertEqual(self.posts, [])

    def test_workflow_identity_and_approval_state_are_revalidated(self):
        self.workflow['path'] = '.github/workflows/release-set.yml'
        with self.assertRaisesRegex(ValueError, 'workflow identity'): self.approve()
        self.assertEqual(self.posts, [])
        self.setUp()
        def api(endpoint):
            value = self.api(endpoint)
            if endpoint.endswith('/actions/runs/40') and self.run_reads > 1: value['run_attempt'] = 2
            return value
        with self.assertRaisesRegex(ValueError, 'execution changed'): self.approve(api=api)
        self.assertEqual(self.posts, [])

    def test_exact_run_and_workflow_binding_cannot_change_between_reads(self):
        for key, value in (('id', 41), ('workflow_id', 51), ('path', '.github/workflows/codeql.yml')):
            for later in ((False, True) if key == 'id' else (True,)):
                self.setUp()
                def api(endpoint):
                    result = self.api(endpoint)
                    if endpoint.endswith('/actions/runs/40') and (not later or self.run_reads > 1):
                        result[key] = value
                    return result
                with self.subTest(key=key, later=later), self.assertRaises(ValueError):
                    self.approve(api=api)
                self.assertEqual(self.posts, [])

    def test_final_run_read_rejects_changes_after_last_author_validation(self):
        for key, value in (('id', 41), ('workflow_id', 51), ('path', '.github/workflows/codeql.yml'),
                           ('run_attempt', 2), ('head_sha', 'b' * 40), ('head_branch', 'other')):
            self.setUp()
            def api(endpoint):
                result = self.api(endpoint)
                if endpoint.endswith('/actions/runs/40') and self.run_reads == 3:
                    result[key] = value
                return result
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'immediately before approval'):
                self.approve(api=api)
            self.assertEqual(self.posts, [])
        self.setUp()
        def started(endpoint):
            result = self.api(endpoint)
            if endpoint.endswith('/actions/runs/40') and self.run_reads == 3:
                result.update(status='in_progress', conclusion=None)
            return result
        self.assertEqual(self.approve(api=started)['runs'][0]['status'], 'already-started-or-no-approval-required')
        self.assertEqual(self.posts, [])

    def test_missing_fork_association_is_resolved_through_native_source_tuple(self):
        self.run['pull_requests'] = []
        self.assertEqual(self.approve()['status'], 'checked')
        self.assertEqual(len(self.posts), 1)

    def test_missing_run_and_commit_associations_need_only_bounded_source_lookup(self):
        self.run['pull_requests'] = []
        reads = []
        def api(endpoint):
            reads.append(endpoint)
            if '/commits/' in endpoint: self.fail('Commit associations may be empty and are not needed')
            return self.api(endpoint)
        self.assertEqual(self.approve(api=api)['status'], 'checked')
        self.assertTrue(any('/pulls?state=open&base=main&head=fork%3Atopic&per_page=100&page=1' in path for path in reads))
        self.assertEqual(len(self.posts), 1)

    def test_source_lookup_never_substitutes_for_live_exact_head_or_author(self):
        self.run['pull_requests'] = []
        for mutation in ('head', 'repository', 'branch', 'untrusted-author'):
            with self.subTest(mutation=mutation):
                self.setUp();self.run['pull_requests'] = []
                def api(endpoint):
                    value = self.api(endpoint)
                    if endpoint.endswith('/pulls/7') and self.pr_reads > 1:
                        if mutation == 'head': value['head']['sha'] = 'b' * 40
                        elif mutation == 'repository': value['head']['repo']['id'] = 100
                        elif mutation == 'branch': value['head']['ref'] = 'other'
                        else: value['user'] = {'type': 'User', 'login': 'outsider', 'id': 999}
                    return value
                with self.assertRaises(ValueError): self.approve(api=api)
                self.assertEqual(self.posts, [])

    def test_review_event_collector_is_allowed_but_other_review_workflows_are_not(self):
        self.run.update(event='pull_request_review', path='.github/workflows/build.yml')
        self.workflow['path'] = self.run['path']
        self.assertEqual(self.approve()['status'], 'checked')
        self.assertEqual(len(self.posts), 1)
        for path in ('.github/workflows/decision-events.yml', '.github/workflows/codeql.yml'):
            with self.subTest(path=path):
                self.setUp();self.run.update(event='pull_request_review', path=path)
                with self.assertRaises(ValueError): self.approve()
                self.assertEqual(self.posts, [])

    def test_coalesced_inventory_includes_review_collector_but_excludes_manual_runs(self):
        review = {**deepcopy(self.run), 'id': 41, 'workflow_id': 51,
                  'event': 'pull_request_review', 'path': '.github/workflows/build.yml'}
        manual = {**deepcopy(self.run), 'id': 42, 'event': 'workflow_dispatch'}
        reads = []
        def api(endpoint):
            reads.append(endpoint)
            if endpoint.endswith('/actions/runs/41'): return deepcopy(review)
            if endpoint.endswith('/actions/workflows/51'):
                return {'id': 51, 'path': review['path'], 'state': 'active'}
            if '/actions/runs?' in endpoint:
                return {'total_count': 3, 'workflow_runs': [deepcopy(self.run), deepcopy(review), manual]}
            return self.api(endpoint)
        result = self.approve(api=api)
        self.assertEqual([row['runId'] for row in result['runs']], [40, 41])
        self.assertEqual(len(self.posts), 2)
        self.assertFalse(any('event=pull_request&' in endpoint for endpoint in reads))

    def test_empty_ambiguous_or_oversized_source_lookup_fails_closed(self):
        for candidates in ([], [{'number': 7}] * 2, [{'number': 7}] * 17):
            with self.subTest(count=len(candidates)):
                self.setUp();self.run['pull_requests'] = []
                def api(endpoint):
                    if '/pulls?state=open&base=main&head=' in endpoint: return candidates
                    return self.api(endpoint)
                with self.assertRaises(ValueError): self.approve(api=api)
                self.assertEqual(self.posts, [])

    def test_source_branch_is_url_encoded_and_missing_identity_is_rejected(self):
        self.run['pull_requests'] = []
        self.run['head_branch'] = self.pr['head']['ref'] = 'topic/quote$'
        reads = []
        def api(endpoint):
            reads.append(endpoint)
            return self.api(endpoint)
        self.assertEqual(self.approve(api=api)['status'], 'checked')
        self.assertTrue(any('head=fork%3Atopic%2Fquote%24' in path for path in reads))
        self.assertEqual(len(self.posts), 1)
        for change in ({'head_branch': ''}, {'head_sha': 'invalid'},
                       {'head_repository': {'id': 99, 'full_name': 'invalid'}},
                       {'head_repository': {'id': True, 'full_name': 'fork/finite'}}):
            with self.subTest(change=change):
                self.setUp();self.run.update(change, pull_requests=[])
                with self.assertRaises(ValueError): self.approve()
                self.assertEqual(self.posts, [])

    def test_source_lookup_api_failure_is_not_an_empty_successful_origin(self):
        self.run['pull_requests'] = []
        def api(endpoint):
            if '/pulls?state=open&base=main&head=' in endpoint: raise RuntimeError('metadata unavailable')
            return self.api(endpoint)
        with self.assertRaises(RuntimeError): self.approve(api=api)
        self.assertEqual(self.posts, [])

    def test_ambiguous_or_foreign_pr_associations_cannot_approve(self):
        self.run['pull_requests'] = [{'number': 7}, {'number': 7}]
        with self.assertRaisesRegex(ValueError, 'one current native PR'): self.approve()
        self.assertEqual(self.posts, [])

    def test_running_failed_and_environment_waiting_runs_are_not_approved(self):
        for status, conclusion in (('in_progress', None), ('waiting', None), ('queued', None),
                                   ('completed', 'failure'), ('completed', 'success')):
            with self.subTest(status=status, conclusion=conclusion):
                self.setUp();self.run.update(status=status, conclusion=conclusion)
                self.assertEqual(self.approve()['runs'][0]['status'], 'already-started-or-no-approval-required')
                self.assertEqual(self.posts, [])

    def test_uncertain_approval_response_reconciles_native_state_without_post_retry(self):
        def post(endpoint):
            self.posts.append(endpoint)
            self.run.update(status='in_progress', conclusion=None)
            raise RuntimeError('lost response')
        result = self.approve(post=post)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(result['runs'][0]['status'], 'native-state-reconciled-after-uncertain-response')
        self.setUp()
        def missing(endpoint):
            self.posts.append(endpoint)
            raise RuntimeError('lost response')
        with self.assertRaisesRegex(RuntimeError, 'outcome unknown'): self.approve(post=missing)
        self.assertEqual(len(self.posts), 1)

    def test_metadata_failures_do_not_approve(self):
        self.human()
        def failed(endpoint):
            if '/memberships/' in endpoint: raise RuntimeError('unavailable')
            return self.api(endpoint)
        with self.assertRaises(RuntimeError): self.approve(api=failed)
        self.assertEqual(self.posts, [])

    def test_discovery_handles_draft_ready_and_native_blocked_completion(self):
        for path, event in (('.github/workflows/build.yml', 'pull_request'),
                            ('.github/workflows/codeql.yml', 'pull_request'),
                            ('.github/workflows/build.yml', 'pull_request_review')):
            for draft in (True, False):
                with self.subTest(path=path, event=event, draft=draft):
                    self.pr['draft'] = draft
                    self.run.update(path=path, event=event)
                    previous_reads = self.pr_reads
                    result = mod.discover(self.event, self.env, self.rules, self.api)
                    self.assertEqual(self.pr_reads - previous_reads, 1)
                    self.assertEqual(result, {'include': [{'number': 7, 'head': HEAD, 'runs': [40]}]})
        self.run.update(conclusion='success')
        self.assertEqual(mod.discover(self.event, self.env, self.rules, self.api), {'include': []})
        self.run.update(event='pull_request')
        self.assertEqual(mod.discover(self.event, self.env, self.rules, self.api), {'include': []})
        self.assertEqual(self.posts, [])

    def test_direct_pr_events_cannot_discover_or_start_workers(self):
        event = {'number': 7, 'pull_request': {'head': {'sha': HEAD}}}
        for name in ('pull_request_target', 'pull_request', 'workflow_dispatch'):
            with self.subTest(event=name), self.assertRaisesRegex(ValueError, 'Unsupported'):
                mod.discover(event, {**self.env, 'GITHUB_EVENT_NAME': name}, self.rules, self.api)
        self.assertEqual((self.pr_reads, self.run_reads, self.posts), (0, 0, []))

    def test_only_successful_reviews_can_ignore_obsolete_origins(self):
        def api(endpoint):
            if '/pulls?state=open&base=main&head=' in endpoint:
                return []
            if '/actions/runs?' in endpoint:
                self.fail('An obsolete review must not search for other held runs')
            return self.api(endpoint)

        for case in ('closed', 'moved', 'retargeted', 'no-open-pr'):
            with self.subTest(case=case):
                self.setUp()
                self.run.update(event='pull_request_review', conclusion='success')
                if case == 'closed':
                    self.pr['state'] = 'closed'
                elif case == 'moved':
                    self.pr['head']['sha'] = 'b' * 40
                elif case == 'retargeted':
                    self.pr['base']['ref'] = 'release'
                else:
                    self.run['pull_requests'] = []
                self.assertEqual(mod.discover(self.event, self.env, self.rules, api), {'include': []})
                for event in ('pull_request_review', 'pull_request'):
                    self.run.update(event=event, conclusion='action_required')
                    with self.assertRaises(ValueError):
                        mod.discover(self.event, self.env, self.rules, api)

    def test_successful_reviews_still_require_unambiguous_native_metadata(self):
        self.run.update(event='pull_request_review', conclusion='success')
        self.pr['state'] = 'closed'
        for change in ({'repository': {'id': 1, 'full_name': self.rules['repository']}},
                       {'pull_requests': [{'number': 7}, {'number': 7}]}, {'pull_requests': [{}]},
                       {'head_repository': {'id': 98, 'full_name': 'fork/finite'}},
                       {'head_branch': 'another'}, {'head_sha': 'invalid'}, {'run_attempt': False}):
            with self.subTest(change=change), patch.dict(self.run, change), self.assertRaises(ValueError):
                mod.discover(self.event, self.env, self.rules, self.api)
        for change in ({'number': 8}, {'base': {'repo': {'id': 1}, 'ref': 'main'}}, {'state': 'unknown'}):
            with self.subTest(change=change), patch.dict(self.pr, change), self.assertRaises(ValueError):
                mod.discover(self.event, self.env, self.rules, self.api)

    def test_review_source_lookup_failure_is_not_an_empty_inventory(self):
        self.run.update(event='pull_request_review', conclusion='success', pull_requests=[])
        def unavailable(endpoint):
            if '/pulls?' in endpoint:
                raise RuntimeError('metadata unavailable')
            return self.api(endpoint)
        with self.assertRaisesRegex(RuntimeError, 'metadata unavailable'):
            mod.discover(self.event, self.env, self.rules, unavailable)

    def test_discovery_does_not_approve_or_accept_incomplete_inventory(self):
        self.run.update(event='pull_request_review', conclusion='success')
        def incomplete(endpoint):
            value = self.api(endpoint)
            if '/actions/runs?' in endpoint: value['total_count'] = 2
            return value
        with self.assertRaisesRegex(ValueError, 'Incomplete'): mod.discover(self.event, self.env, self.rules, incomplete)
        self.assertEqual(self.posts, [])

    def test_newest_worker_reconciles_all_blocked_current_head_runs(self):
        other = {**deepcopy(self.run), 'id': 41, 'workflow_id': 51, 'path': '.github/workflows/codeql.yml'}
        def api(endpoint):
            if endpoint.endswith('/actions/runs/41'): return deepcopy(other)
            if endpoint.endswith('/actions/workflows/51'):
                return {'id': 51, 'path': other['path'], 'state': 'active'}
            if '/actions/runs?' in endpoint:
                return {'total_count': 2, 'workflow_runs': [deepcopy(self.run), deepcopy(other)]}
            return self.api(endpoint)
        # Only the newest event's run is passed in. The older pending worker
        # may have been replaced; both native blocked executions must progress.
        result = mod.approve(self.rules, 7, HEAD, [41], api=api, post=self.posts.append)
        self.assertEqual([row['runId'] for row in result['runs']], [40, 41])
        self.assertEqual(self.posts, ['repos/closure-labs/finite/actions/runs/40/approve',
                                      'repos/closure-labs/finite/actions/runs/41/approve'])

    def test_worker_requires_complete_blocked_inventory_before_any_mutation(self):
        def incomplete(endpoint):
            value = self.api(endpoint)
            if '/actions/runs?' in endpoint: value['total_count'] = 2
            return value
        with self.assertRaisesRegex(ValueError, 'Incomplete'): self.approve(api=incomplete)
        self.assertEqual(self.posts, [])

    def test_invalid_target_lists_never_issue_approval(self):
        for targets in ([], [True], [40, 40], [-1], [40] * 17):
            with self.subTest(targets=targets), self.assertRaises(ValueError):
                mod.approve(self.rules, 7, HEAD, targets, api=self.api, post=self.posts.append)
        self.assertEqual(self.posts, [])

    def test_cli_rejects_pr_checkout_and_wrong_app_identity_before_mutation(self):
        env = {**self.env,
               'GITHUB_WORKFLOW_REF': 'closure-labs/finite/.github/workflows/ci-run-admission.yml@refs/heads/main',
               'FINITE_CI_ADMISSION_APP_SLUG': 'cl-decider', 'FINITE_REVIEW_APP_ID': '5384448',
               'FINITE_REVIEW_BOT_LOGIN': 'cl-decider[bot]'}
        for key, value in (('GITHUB_EVENT_NAME', 'pull_request_target'),
                           ('GITHUB_WORKFLOW_REF', 'closure-labs/finite/.github/workflows/ci-run-admission.yml@refs/pull/7/merge'),
                           ('FINITE_CI_ADMISSION_APP_SLUG', 'other'), ('FINITE_REVIEW_APP_ID', '1'),
                           ('FINITE_REVIEW_BOT_LOGIN', 'other[bot]')):
            with self.subTest(key=key), patch.dict(mod.os.environ, {**env, key: value}, clear=True), \
                    patch.object(sys, 'argv', ['admission', '--pull-request', '7', '--head', HEAD, '--runs', '[40]']), \
                    patch.object(mod, 'approve') as approve, self.assertRaises(ValueError):
                mod.main()
            approve.assert_not_called()

    def test_discovery_starts_only_for_native_holds_review_signals_or_authority_recovery(self):
        from types import SimpleNamespace
        workflow = yaml.safe_load((ROOT / '.github/workflows/ci-run-admission.yml').read_text())
        expression = workflow['jobs']['discover']['if'].replace('&&', ' and ').replace('||', ' or ')
        def selected(name, event, conclusion, trigger='workflow_run'):
            native = SimpleNamespace(event=event, name=name, head_branch='main', conclusion=conclusion)
            github = SimpleNamespace(repository='closure-labs/finite', event_name=trigger,
                                     event=SimpleNamespace(workflow_run=native))
            return bool(eval(expression, {'__builtins__': {}}, {'github': github}))
        for name in ('Build Finite', 'CodeQL Advanced'):
            self.assertTrue(selected(name, 'pull_request', 'action_required'))
            self.assertFalse(selected(name, 'pull_request', 'action_required', 'pull_request_target'))
            self.assertFalse(selected(name, 'pull_request', 'success'))
            self.assertFalse(selected(name, 'pull_request', 'failure'))
        self.assertTrue(selected('Build Finite', 'pull_request_review', 'action_required'))
        self.assertTrue(selected('Build Finite', 'pull_request_review', 'success'))
        self.assertFalse(selected('CodeQL Advanced', 'pull_request_review', 'success'))
        # Even a main-named fork cannot enter trusted-main recovery.
        for event, wanted in [('workflow_run', False), ('schedule', True),
                              ('workflow_dispatch', True), ('pull_request_target', False),
                              ('pull_request_review', False)]:
            for conclusion in ('success', 'failure'):
                self.assertEqual(selected('Verify maintainer decision authority', event, conclusion), wanted)

    def test_workflow_uses_only_trusted_main_and_narrow_credentialed_worker(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/ci-run-admission.yml').read_text())
        triggers = workflow.get('on', workflow.get(True))
        self.assertEqual(triggers, {'workflow_run': {
            'workflows': ['Build Finite', 'CodeQL Advanced', 'Verify maintainer decision authority'],
            'types': ['completed'],
        }})
        discovery = workflow['jobs']['discover']
        self.assertFalse(any('setup-nix' in step.get('uses', '') for step in discovery['steps']))
        self.assertNotIn('secrets.', json.dumps(discovery))
        worker = workflow['jobs']['approve-execution']
        self.assertEqual(worker['if'], "needs.discover.outputs.has-targets == 'true'")
        self.assertFalse(worker['concurrency']['cancel-in-progress'])
        token = next(step for step in worker['steps'] if step.get('id') == 'ci-token')
        self.assertEqual(token['uses'], '$/.github/actions/review-app-token')
        self.assertEqual(dict(line.strip().split(': ') for line in token['with']['permissions'].splitlines() if line.strip()),
                         {'actions': 'write', 'contents': 'read', 'pull-requests': 'read', 'members': 'read'})
        for job in workflow['jobs'].values():
            checkout = next(step['with'] for step in job['steps'] if step.get('uses', '').startswith('actions/checkout@'))
            self.assertEqual(checkout, {'ref': 'main', 'persist-credentials': False})
            self.assertNotIn('draft', str(job.get('if', '')))
        self.assertIn('python3 tests/ci/ci-run-admission.py', (ROOT / 'lib/bluebuild-checks.nix').read_text())


if __name__ == '__main__':
    unittest.main()
