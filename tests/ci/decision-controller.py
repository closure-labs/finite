#!/usr/bin/env python3
"""Controller trust boundaries: authoritative archives, current rules and inert summaries."""
import copy
import importlib.util
import contextlib
import io
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import decision_controller as mod

HEAD = 'a' * 40
RUN = {'id': 7, 'path': '.github/workflows/build.yml', 'event': 'push', 'head_branch': 'main',
       'status': 'completed', 'conclusion': 'failure', 'head_repository': {'full_name': mod.REPOSITORY},
       'head_sha': HEAD, 'run_attempt': 2, 'created_at': '2026-01-01T00:00:00Z', 'updated_at': '2026-01-01T02:00:00Z'}
ORIGIN = {'repository': mod.REPOSITORY, 'workflow': 'build.yml', 'runId': 7,
          'runAttempt': 2, 'headSha': HEAD, 'artifacts': []}
AUDIT_ORIGIN = {**ORIGIN, 'workflow': mod.PUBLISHED_AUDIT}


def artifacts():
    return [{'id': i, 'name': f'security-{profile}-7-2', 'expired': False,
             'workflow_run': {'id': 7, 'head_sha': HEAD}, 'digest': 'sha256:' + str(i) * 64,
             'size_in_bytes': 100, 'created_at': '2026-01-01T01:00:00Z'}
            for i, profile in enumerate(mod.PROFILES, 1)]


def audit_artifacts():
    sample = artifacts()[0]
    return [{**sample, 'id': i, 'name': f'published-security-{profile}-7-2', 'digest': 'sha256:' + str(i) * 64}
            for i, profile in enumerate(mod.AUDIT_PROFILES, 1)]


def audit_jobs():
    return [{'id': i, 'name': f'audit ({profile})', 'run_id': 7, 'run_attempt': 2,
             'head_sha': HEAD, 'status': 'completed', 'conclusion': 'success'}
            for i, profile in enumerate(mod.AUDIT_PROFILES, 1)]


def rules(app_id=123, **queue):
    return [{'type': 'required_status_checks', 'parameters': {'required_status_checks': [
        {'context': 'Maintainer decision authority', 'integration_id': app_id}]}},
        {'type': 'merge_queue', 'parameters': {'max_entries_to_build': 3, 'max_entries_to_merge': 1,
                                               'grouping_strategy': 'ALLGREEN', **queue}}]


def proposal():
    origin = copy.deepcopy(ORIGIN)
    origin['artifacts'] = [{k: a[k] for k in ('id', 'name', 'digest')} for a in artifacts()]
    return {'schema': 1, 'kind': 'security-findings', 'payload': {
        'reviewScope': 'candidate', 'profiles': list(mod.PROFILES), 'findings': [], 'disposition': 'accepted', 'supersedes': [],
        'rationale': 'Human review required', 'packet': {'reference': 'ghcr.io/closure-labs/finite-decisions@sha256:' + 'f' * 64, 'sha256': 'a' * 64, 'producer': origin}}}


class Controller(unittest.TestCase):
    def callback_event(self):
        run = {**RUN, 'head_repository': {'id': 1293375784, 'full_name': mod.REPOSITORY}}
        return {'repository': {'id': 1293375784, 'full_name': mod.REPOSITORY}, 'workflow_run': run}

    def callback_reads(self, event, items=None):
        return [event['workflow_run'], {'total_count': len(items or []), 'artifacts': items or []},
                copy.deepcopy(event['workflow_run'])]

    def test_failed_callback_without_scans_skips_privileged_setup_only(self):
        for conclusion in ('failure', 'cancelled', 'timed_out'):
            event = self.callback_event()
            event['workflow_run']['conclusion'] = conclusion
            with self.subTest(conclusion=conclusion), \
                    mock.patch.object(mod, 'api', side_effect=self.callback_reads(event)) as api:
                result = mod.callback_work('workflow_run', event)
            self.assertFalse(result['needed'])
            self.assertEqual(result['sourceAttempt'], 2)
            self.assertEqual(result['sourceConclusion'], conclusion)
            self.assertFalse(result['authorizesPublication'])
            self.assertEqual(len(api.call_args_list), 3)
            self.assertTrue(all(len(call.args) == 1 and not call.kwargs for call in api.call_args_list))

    def test_success_manual_untrusted_schedule_and_audit_callbacks_keep_work_without_reads(self):
        event = self.callback_event()
        for name in ('workflow_dispatch', 'schedule', 'push'):
            with self.subTest(name=name), mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(mod, 'api') as api:
                self.assertTrue(mod.callback_work(name, event)['needed'])
                api.assert_not_called()
        for field, value in (('conclusion', 'success'), ('conclusion', 'unknown'),
                             ('path', '.github/workflows/image-security.yml'),
                             ('event', 'pull_request'), ('head_branch', 'feature')):
            changed = copy.deepcopy(event)
            changed['workflow_run'][field] = value
            with self.subTest(field=field, value=value), mock.patch.object(mod, 'api') as api:
                self.assertTrue(mod.callback_work('workflow_run', changed)['needed'])
                api.assert_not_called()

    def checks_only_callback(self):
        event = self.callback_event()
        run = event['workflow_run']
        run.update(event='workflow_dispatch', conclusion='success', display_title='Build Finite [target:checks-only]')
        reads = self.callback_reads(event, [{'id': 1, 'name': 'nix-observations-7-2'}])
        jobs = self.no_image_jobs()
        for name in ('Stage shared image payload', 'Build native tools', 'Native production / root',
                     'Native production / attest'):
            jobs.append({**jobs[-1], 'name': name})
        reads.insert(2, {'total_count': len(jobs), 'jobs': jobs})
        return event, reads

    def test_checks_only_callback_requires_both_image_families_to_be_skipped(self):
        event, reads = self.checks_only_callback()
        with mock.patch.object(mod, 'api', side_effect=reads) as api:
            result = mod.callback_work('workflow_run', event)
        self.assertFalse(result['needed'])
        self.assertEqual(result['reason'], 'checks-only-without-scans')
        self.assertFalse(result['authorizesPublication'])
        self.assertEqual(len(api.call_args_list), 4)
        self.assertIn('/runs/7/attempts/2/jobs?', api.call_args_list[2].args[0])
        self.assertTrue(all(len(call.args) == 1 and not call.kwargs for call in api.call_args_list))
        for index, job in enumerate(reads[2]['jobs']):
            changed = copy.deepcopy(reads)
            changed[2]['jobs'][index]['conclusion'] = 'success' if job['conclusion'] == 'skipped' else 'skipped'
            with self.subTest(job=job['name']), mock.patch.object(mod, 'api', side_effect=changed):
                self.assertTrue(mod.callback_work('workflow_run', event)['needed'])

    def test_checks_only_title_never_suppresses_scans_or_uncertain_metadata(self):
        for mutate in (
            lambda r: r[1]['artifacts'][0].update(name='security-finite-native-7-2'),
            lambda r: r[1]['artifacts'][0].update(name='security-finite-7-1', expired=True),
            lambda r: r[2].update(total_count=1000),
            lambda r: r[2]['jobs'][0].update(run_attempt=3),
            lambda r: r[2]['jobs'][0].update(head_sha='b' * 40),
            lambda r: r[2]['jobs'][-2].update(name='Other job'),
            lambda r: r[2]['jobs'][-1].update(name='Publish (finite) / build'),
            lambda r: r[2]['jobs'][-1].update(name='Build native tools'),
            lambda r: r[2].clear(),
            lambda r: r[3].update(run_attempt=3),
            lambda r: r[3].update(display_title='Build Finite'),
        ):
            event, reads = self.checks_only_callback()
            mutate(reads)
            with self.subTest(mutate=mutate), mock.patch.object(mod, 'api', side_effect=reads):
                self.assertTrue(mod.callback_work('workflow_run', event)['needed'])
        for field, value in (('path', '.github/workflows/image-security.yml'), ('event', 'push'),
                             ('display_title', 'Build Finite [target:finite-native]')):
            event, _ = self.checks_only_callback()
            event['workflow_run'][field] = value
            with self.subTest(field=field), mock.patch.object(mod, 'api') as api:
                self.assertTrue(mod.callback_work('workflow_run', event)['needed'])
                api.assert_not_called()

    def test_partial_expired_wrong_attempt_and_malformed_scan_metadata_keep_collector(self):
        event = self.callback_event()
        for item in ({'id': 1, 'name': 'security-finite-7-2'},
                     {'id': 1, 'name': 'security-finite-7-1', 'expired': True},
                     {'id': '1', 'name': 'costs'}, {'id': 1, 'name': None}):
            with self.subTest(item=item), \
                    mock.patch.object(mod, 'api', side_effect=self.callback_reads(event, [item])):
                self.assertTrue(mod.callback_work('workflow_run', event)['needed'])

    def test_callback_origin_mismatch_and_rerun_races_keep_existing_validation(self):
        event = self.callback_event()
        for index in (0, 2):
            for field, value in (('id', 8), ('run_attempt', 3), ('head_sha', 'b' * 40),
                                 ('status', 'in_progress'), ('conclusion', 'success'),
                                 ('event', 'workflow_dispatch'), ('path', 'other.yml'),
                                 ('head_branch', 'feature'), ('head_repository', {'full_name': 'other/repo'})):
                reads = self.callback_reads(event)
                reads[index] = {**reads[index], field: value}
                with self.subTest(index=index, field=field), mock.patch.object(mod, 'api', side_effect=reads):
                    self.assertTrue(mod.callback_work('workflow_run', event)['needed'])
        for key, value in (('repository', {'id': 1, 'full_name': mod.REPOSITORY}),
                           ('repository', {'id': 1293375784, 'full_name': 'other/repo'}),
                           ('workflow_run', None)):
            with self.subTest(key=key, value=value), mock.patch.object(mod, 'api'):
                self.assertTrue(mod.callback_work('workflow_run', {**event, key: value})['needed'])

    def test_callback_inventory_pagination_is_complete_and_bounded(self):
        event = self.callback_event()
        items = [{'id': n, 'name': 'costs-' + str(n)} for n in range(1, 101)]
        for count, last in ((100, []), (101, [{'id': 101, 'name': 'costs-101'}])):
            reads = [event['workflow_run'], {'total_count': count, 'artifacts': items},
                     {'total_count': count, 'artifacts': last}, event['workflow_run']]
            with self.subTest(count=count), mock.patch.object(mod, 'api', side_effect=reads):
                self.assertFalse(mod.callback_work('workflow_run', event)['needed'])
        for inventory in ({'total_count': 1, 'artifacts': []},
                          {'total_count': 1000, 'artifacts': items},
                          {'total_count': True, 'artifacts': []},
                          {'total_count': 2, 'artifacts': [items[0], items[0]]},
                          {'total_count': 0, 'artifacts': 'unknown'}, {}):
            with self.subTest(inventory=inventory), mock.patch.object(mod, 'api',
                    side_effect=[event['workflow_run'], inventory]):
                self.assertTrue(mod.callback_work('workflow_run', event)['needed'])
        with mock.patch.object(mod, 'api', side_effect=[event['workflow_run'],
                {'total_count': 100, 'artifacts': items}, {'total_count': 99, 'artifacts': []}]):
            self.assertTrue(mod.callback_work('workflow_run', event)['needed'])
        with mock.patch.object(mod, 'api', side_effect=ValueError('read failed')):
            self.assertTrue(mod.callback_work('workflow_run', event)['needed'])

    def test_callback_workflow_gates_setup_and_credentials(self):
        import yaml
        steps = yaml.safe_load((ROOT / '.github/workflows/decision-proposals.yml').read_text())['jobs']['reconcile']['steps']
        probe = next(step for step in steps if step.get('id') == 'callback')
        setup = next(step for step in steps if step.get('uses') == '$/.github/actions/setup-nix')
        self.assertLess(steps.index(probe), steps.index(setup))
        self.assertEqual(probe['env'], {'GH_TOKEN': '${{ github.token }}'})
        self.assertIn('callback_work(', probe['run'])
        for step in steps:
            if step.get('uses') == '$/.github/actions/setup-nix' or step.get('id') == 'review-token' \
                    or step.get('name') in ('Resolve declared review App credentials', 'Propose findings or reconcile approved decisions'):
                self.assertIn("steps.callback.outputs.needed == 'true'", step['if'])

    def test_audit_replay_is_scheduled_under_the_same_eligible_job_lock(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/decision-proposals.yml').read_text())
        self.assertTrue(workflow[True]['schedule'])
        self.assertEqual(workflow[True]['workflow_run']['branches'], ['main'])
        self.assertNotIn('concurrency', workflow)
        job = workflow['jobs']['reconcile']
        self.assertEqual(job['concurrency'], {'group': 'finite-decision-reconciliation', 'cancel-in-progress': False})
        self.assertIn('github.event.workflow_run.head_repository.full_name == github.repository', job['if'])
        controller = next(step['run'] for step in job['steps'] if step.get('name') == 'Propose findings or reconcile approved decisions')
        self.assertIn('elif [[ $GITHUB_EVENT_NAME == schedule ]]; then\n    python3 scripts/ci/decision-controller.py replay-audits', controller)

    def test_audit_replay_discovery_is_bounded_recent_and_trusted(self):
        now = datetime(2026, 1, 2, 1, tzinfo=timezone.utc)
        valid = {**RUN, 'path': '.github/workflows/image-security.yml', 'event': 'schedule', 'created_at': '2026-01-02T00:00:00Z'}
        newer = {**valid, 'id': 8, 'created_at': '2026-01-02T00:59:00Z'}
        stale = {**valid, 'id': 9, 'created_at': '2026-01-01T00:59:59Z'}
        foreign = {**newer, 'id': 10, 'head_repository': {'full_name': 'fork/finite'}}
        other_head = {**newer, 'id': 11, 'head_branch': 'not-main'}
        untrusted_event = {**newer, 'id': 12, 'event': 'push'}
        with mock.patch.object(mod, 'api', return_value={'workflow_runs': [valid, stale, foreign, other_head, untrusted_event, newer]}) as api:
            self.assertEqual([origin['runId'] for origin in mod.recent_published_audits(now)], [8, 7])
            endpoint = api.call_args.args[0]
            self.assertIn('branch=main&status=completed', endpoint)
            self.assertIn('created=%3E%3D2026-01-01T01:00:00Z&per_page=10', endpoint)
            self.assertEqual(api.call_count, 1)
        for records in ([valid] * 11, [valid, valid], [{**valid, 'created_at': '2026-01-02T01:01:00Z'}]):
            with self.subTest(records=records), mock.patch.object(mod, 'api', return_value={'workflow_runs': records}), \
                    self.assertRaises(ValueError):
                mod.recent_published_audits(now)

    def test_security_summary_exposes_both_profiles_and_prioritizes_review_risks(self):
        from security_decisions import normalize_findings
        def observation(advisory, severity, known=False):
            return {'component': 'pkg:rpm/fedora/example@1', 'advisory': advisory,
                    'aliases': [], 'severity': severity, 'cvss': 9.8 if severity == 'Critical' else None,
                    'knownExploited': known, 'locations': ['/usr/bin/example'],
                    'locationCoverage': 'complete', 'fixVersions': []}
        low = [observation(f'CVE-2026-{10000 + i}', 'Low') for i in range(155)]
        known = observation('GHSA-abcd-1234-efgh', 'Medium', True)
        critical = observation('CVE-2026-99999', 'Critical')
        document = proposal()
        document['payload']['findings'] = normalize_findings(
            {'status': 'pass', 'observations': low + [known]}, 'finite') + normalize_findings(
            {'status': 'pass', 'observations': [critical]}, 'finite-dev')
        rendered = mod.summary(document)
        self.assertIn('| finite | Medium: 1, Low: 155 |', rendered)
        self.assertIn('| finite-dev | Critical: 1 |', rendered)
        self.assertIn('Critical | 9.8 | No', rendered)
        advisory = 'https://github.com/advisories/GHSA-abcd-1234-efgh'
        cve = 'https://nvd.nist.gov/vuln/detail/CVE-2026-99999'
        self.assertLess(rendered.index(advisory), rendered.index(cve))
        self.assertNotIn('CVE-2026-10154', rendered)
        self.assertIn('Showing 150 of 157 findings', rendered)
        self.assertIn('Files changed tab and immutable scan packet', rendered)
        self.assertIn('Candidate scan', rendered)
        self.assertIn('/actions/runs/7/attempts/2', rendered)
        document['payload']['reviewScope'] = 'published-audit'
        document['payload']['packet']['producer']['workflow'] = mod.PUBLISHED_AUDIT
        findings = document['payload']['findings']
        delta = {'decision': {'proposalHash': 'a' * 64, 'disposition': 'accepted'},
                 'new': [next(f for f in findings if f['advisory'] == 'CVE-2026-10154')],
                 'worsened': [{'finding': next(f for f in findings if f['advisory'] == 'CVE-2026-10153'),
                               'reasons': ['exposure-expanded']}]}
        before = mod.canonical_hash(document)
        rendered = mod.summary(document, {'finite': delta, 'finite-dev': {'status': 'review-required'}})
        self.assertIn('Published image audit', rendered)
        self.assertIn('1 new and 1 worsened findings (1 with expanded exposure)', rendered)
        self.assertIn('finite-dev has no active acceptance', rendered)
        self.assertIn('CVE-2026-10154', rendered)
        self.assertIn('| New |', rendered)
        self.assertIn('| Worsened |', rendered)
        self.assertEqual(before, mod.canonical_hash(document))

    def test_only_retired_provenance_is_shared_within_one_paired_admission(self):
        with mock.patch.dict(mod.os.environ, {'FINITE_REVIEW_BOT_LOGIN': 'cl-decider[bot]'}), \
                mock.patch.object(mod, 'native_result', return_value={}), \
                mock.patch('security_admission.verify', return_value={'status': 'covered'}) as verify:
            for scope in ('candidate', 'published-audit'):
                self.assertEqual(set(mod.current_admission('/unused', scope=scope)), set(mod.PROFILES))
        self.assertEqual([call.kwargs['scope'] for call in verify.call_args_list], ['candidate'] * 2 + ['published-audit'] * 2)
        self.assertEqual([call.args[1] for call in verify.call_args_list], list(mod.PROFILES) * 2)
        histories = [call.kwargs['historical'] for call in verify.call_args_list]
        self.assertIs(histories[0], histories[1])
        self.assertIsNot(histories[0], histories[2])

    def test_interrupted_proposal_creation_reuses_only_identical_branch(self):
        import release_set
        document = proposal()
        path = mod.authority.proposal_path(document)
        with mock.patch.object(release_set.GitHubClient, 'api', return_value={'object': {'sha': HEAD}}), \
                mock.patch.object(mod.authority, 'document_at', return_value=document), \
                mock.patch.object(mod, 'api') as mutation:
            mod.proposal_branch(document, path, 'automation/decision-fixture')
            mutation.assert_not_called()
        with mock.patch.object(release_set.GitHubClient, 'api', return_value={'object': {'sha': HEAD}}), \
                mock.patch.object(mod.authority, 'document_at', return_value={'forged': True}), \
                mock.patch.object(mod, 'api') as mutation:
            with self.assertRaisesRegex(ValueError, 'differs'):
                mod.proposal_branch(document, path, 'automation/decision-fixture')
            mutation.assert_not_called()

    def test_release_pr_includes_scan_counts_and_vulnerability_links(self):
        from security_decisions import normalize_findings
        scan = {'status': 'pass', 'observations': [{
            'component': 'pkg:rpm/fedora/example@1', 'advisory': 'CVE-2026-12345',
            'aliases': [], 'severity': 'Unknown', 'knownExploited': False,
            'locations': ['/usr/bin/example'], 'locationCoverage': 'complete', 'fixVersions': []}]}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'findings.json').write_text(json.dumps(normalize_findings(scan, 'finite')))
            rendered = mod.release_scan_summary(directory)
            self.assertIn('Unknown: 1', rendered)
            self.assertIn('https://nvd.nist.gov/vuln/detail/CVE-2026-12345', rendered)
            self.assertIn('finite-dev | 0', rendered)
            self.assertIn('risk acceptance is verified separately', rendered)

    def test_completed_failed_build_can_supply_scans_but_forks_and_prs_cannot(self):
        with mock.patch.object(mod, 'api', return_value=RUN):
            self.assertEqual(mod.producer(7), ORIGIN)
        for field, value in (('event', 'pull_request'), ('head_branch', 'feature'),
                             ('head_repository', {'full_name': 'attacker/finite'}), ('run_attempt', 0), ('id', 8)):
            run = {**RUN, field: value}
            with mock.patch.object(mod, 'api', return_value=run), self.assertRaises(ValueError):
                mod.producer(7)

    def test_exact_complete_unexpired_same_attempt_artifacts(self):
        self.assertEqual(set(mod.artifacts_for(ORIGIN, artifacts())), set(mod.PROFILES))
        for change in ({'expired': True}, {'name': 'security-finite-7-1'},
                       {'workflow_run': {'id': 9, 'head_sha': HEAD}}, {'digest': 'bad'}, {'size_in_bytes': 0}):
            values = artifacts()
            values[0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                mod.artifacts_for(ORIGIN, values)
        with self.assertRaises(ValueError):
            mod.artifacts_for(ORIGIN, artifacts()[:1])
        with self.assertRaises(ValueError):
            mod.artifacts_for(ORIGIN, artifacts() + artifacts()[:1])

    def test_live_app_bound_rule_and_single_pr_queue_are_mandatory(self):
        for build in (1, 2, 3):
            with mock.patch.dict(mod.os.environ, {'FINITE_REVIEW_APP_ID': '123'}), mock.patch.object(mod, 'api', return_value=rules(max_entries_to_build=build)):
                self.assertEqual(mod.require_live_authority_rule(), 123)
        # Speculative building is bounded; merging stays one all-green entry at a time.
        unsafe = [rules(max_entries_to_build=value) for value in (0, 4, True, '3', None)]
        unsafe += [rules(max_entries_to_merge=2), rules(grouping_strategy='HEADGREEN'), rules(grouping_strategy=None),
                   rules() + rules(max_entries_to_merge=2)[1:]]
        for value in (rules(999), [], rules()[:1], *unsafe):
            with mock.patch.dict(mod.os.environ, {'FINITE_REVIEW_APP_ID': '123'}), mock.patch.object(mod, 'api', return_value=value), self.assertRaises(ValueError):
                mod.require_live_authority_rule()
        with mock.patch.dict(mod.os.environ, {'FINITE_REVIEW_APP_ID': ''}), self.assertRaises(ValueError):
            mod.require_live_authority_rule()

    def test_unconfigured_rules_prevent_all_proposal_mutation(self):
        with mock.patch.object(mod, 'trusted_context'), mock.patch.object(mod, 'api') as api, mock.patch.dict(mod.os.environ, {'FINITE_REVIEW_APP_ID': ''}):
            with self.assertRaises(ValueError):
                mod.propose(proposal())
            api.assert_not_called()

    def test_producer_clock_diagnostics_preserve_future_and_ordering_rejection(self):
        from datetime import datetime, timezone
        now = datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)
        run = dict(RUN, created_at='2026-11-01T01:00:00-05:00', updated_at='2026-11-01T01:30:00-05:00')
        with mock.patch.object(mod, 'api', return_value=run):
            self.assertEqual(mod.producer_window(ORIGIN, now=now)[1], now)
        for updated, reason in [('2026-11-01T07:30:00Z', 'future-update'),
                                ('2026-11-01T05:30:00Z', 'reversed-window')]:
            with mock.patch.object(mod, 'api', return_value=dict(run, updated_at=updated)), \
                    self.assertRaisesRegex(ValueError, 'reason=' + reason) as error:
                mod.producer_window(ORIGIN, now=now)
            self.assertIn('source=github-run', str(error.exception))
            self.assertIn('observedAt=2026-11-01T06:30:00+00:00', str(error.exception))

    def test_historical_scan_clock_binds_to_github_upload(self):
        with mock.patch.object(mod, 'api', return_value=RUN):
            window = mod.producer_window(ORIGIN)
        value = mod.artifact_clock(artifacts()[0], window)
        self.assertEqual(value.isoformat(), '2026-01-01T01:00:00+00:00')
        for when in ('2025-12-31T23:00:00Z', '2026-01-01T03:00:00Z', '2026-01-01T01:00:00'):
            with self.assertRaises(ValueError):
                mod.artifact_clock({**artifacts()[0], 'created_at': when}, window)

    def test_native_evaluation_asof_authenticated_upload_and_future_timestamp_rejected(self):
        evaluate = mock.Mock(return_value={'status': 'complete'})
        policy = SimpleNamespace(load_policy=lambda path: {}, read_manifests=lambda path: {},
                                 production_baseline=lambda *args: {}, read_baseline=lambda path: {},
                                 evaluate=evaluate, timestamp=lambda v: datetime.fromisoformat(v.replace('Z', '+00:00')))
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        upload = datetime(2026, 1, 1, 1, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(mod, 'module', return_value=policy), \
                mock.patch.object(mod, 'native_observation_policy', return_value={}):
            directory = Path(temporary)
            for name, value in {'security-result.json': {'image': 'immutable', 'status': 'complete', 'scannerHealth': 'healthy'}, 'sbom.syft.json': {},
                                'database-coverage.json': {}, 'vulnerabilities.json': {'descriptor': {'timestamp': '2026-01-01T00:30:00Z'}}}.items():
                (directory / name).write_text(json.dumps(value))
            mod.native_result(directory, upload, start)
            self.assertEqual(evaluate.call_args.kwargs['now'], upload)
            (directory / 'vulnerabilities.json').write_text(json.dumps({'descriptor': {'timestamp': '2026-01-01T01:30:00Z'}}))
            with self.assertRaises(ValueError):
                mod.native_result(directory, upload, start)

    def packet_validation(self, forged=False, extra=False, published=None, audit_succeeds=True):
        document = proposal()
        origin = ORIGIN
        profiles = mod.PROFILES
        archives = artifacts()
        if published is not None:
            origin = AUDIT_ORIGIN
            document['payload']['reviewScope'] = 'published-audit'
            profiles = published
            archives = audit_artifacts()
            document['payload']['profiles'] = list(profiles)
            producer = document['payload']['packet']['producer']
            producer['workflow'] = mod.PUBLISHED_AUDIT
            producer['artifacts'] = [{key: artifact[key] for key in ('id', 'name', 'digest')}
                                     for profile, artifact in zip(mod.AUDIT_PROFILES, archives) if profile in profiles]
        def extract(artifact, directory):
            directory.mkdir()
            (directory / 'native.json').write_text('authentic GitHub archive bytes')
        def fetch(reference, directory, expected):
            directory.mkdir()
            for profile in profiles:
                target = directory / profile
                target.mkdir()
                (target / 'native.json').write_text('forged bytes' if forged else 'authentic GitHub archive bytes')
            files = {f'{p}/native.json': values for p in profiles
                     for _, values in mod.decision_packets.inventory(directory / p).items()}
            if extra:
                (directory / 'injected.json').write_text('{}')
                files['injected.json'] = {'size': 2, 'sha256': 'b' * 64}
            return {'producer': document['payload']['packet']['producer'], 'files': files}
        window = (datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 1, 2, tzinfo=timezone.utc))
        jobs = audit_jobs()
        if not audit_succeeds:
            jobs[mod.AUDIT_PROFILES.index(profiles[0])]['conclusion'] = 'failure'
        with mock.patch.object(mod, 'producer', return_value=origin), mock.patch.object(mod, 'collection', return_value=archives), \
                mock.patch.object(mod, 'exact_audit_jobs', return_value={profile: job for profile, job in zip(mod.AUDIT_PROFILES, jobs)}), \
                mock.patch.object(mod, 'producer_window', return_value=window), \
                mock.patch.object(mod, 'extract_artifact', side_effect=extract), \
                mock.patch.object(mod, 'native_result', return_value={'status': 'complete', 'scannerHealth': 'healthy', 'observations': []}), \
                mock.patch.object(mod.decision_packets, 'fetch', side_effect=fetch):
            return mod.validate_proposal_packet(document)

    def test_packet_bytes_must_match_actual_archives_not_just_metadata(self):
        self.packet_validation()
        with self.assertRaises(ValueError):
            self.packet_validation(forged=True)
        with self.assertRaises(ValueError):
            self.packet_validation(extra=True)

    def test_published_packets_keep_legacy_and_native_audit_scopes_separate(self):
        for profiles in (mod.PROFILES, ('finite-native',), ('finite-native-dev',)):
            with self.subTest(profiles=profiles):
                self.packet_validation(published=profiles)
                with self.assertRaisesRegex(ValueError, 'successful same-attempt jobs'):
                    self.packet_validation(published=profiles, audit_succeeds=False)
        with self.assertRaisesRegex(ValueError, 'Decision profiles must be explicit and unique'):
            self.packet_validation(published=('finite-native', 'finite-native-dev'))

    def test_native_iso_revocation_packet_uses_the_exact_publication_contract(self):
        payload = {'schema': 1, 'profile': 'finite-native', 'image': f'ghcr.io/{mod.REPOSITORY}@sha256:' + 'c' * 64,
                   'sourceRevision': HEAD, 'producerRun': 7, 'qualificationAttempt': 1, 'promotionAttempt': 2,
                   'isoSha256': 'd' * 64, 'artifactId': 25, 'artifactName': 'native-production-iso-finite-native-7-1',
                   'artifactDigest': 'sha256:' + 'e' * 64}
        record = {'schema': 1, 'kind': 'native-iso-revocation', 'payload': payload}
        mod.validate_proposal_packet(record)
        invalid = {**record, 'payload': {**payload, 'artifactName': payload['artifactName'].replace('-7-1', '-7-2')}}
        with self.assertRaisesRegex(ValueError, 'Invalid exact Native stable ISO publication'):
            mod.validate_proposal_packet(invalid)

    def test_published_scopes_disregard_failed_and_earlier_attempt_jobs(self):
        jobs = audit_jobs()
        jobs[2]['conclusion'] = 'failure'
        jobs[1]['run_attempt'] = 1
        with mock.patch.object(mod, 'collection', return_value=jobs) as read:
            scopes, states = mod.published_audit_scopes(AUDIT_ORIGIN)
        self.assertTrue(read.call_args.args[0].endswith('/attempts/2/jobs'))
        self.assertEqual(scopes, [('finite-native-dev',)])
        self.assertEqual(states, {'finite': 'success', 'finite-dev': 'unavailable',
                                  'finite-native': 'failure', 'finite-native-dev': 'success'})
        for invalid in ([jobs[0], jobs[0]], [{**jobs[0], 'head_sha': 'b' * 40}],
                        [{**jobs[0], 'run_attempt': 3}]):
            with self.subTest(jobs=invalid), self.assertRaisesRegex(ValueError, 'Invalid or ambiguous published audit job'):
                mod.audit_jobs(AUDIT_ORIGIN, invalid)

    def test_published_scan_collection_cannot_use_a_candidate_archive_or_reused_verdict(self):
        profile = ('finite-native',)
        window = (datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 1, 2, tzinfo=timezone.utc))
        entry = audit_artifacts()[2]
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(mod, 'extract_artifact') as extract:
            with self.assertRaisesRegex(ValueError, 'exact profile scan artifacts'):
                mod.collect_scope(AUDIT_ORIGIN, [{**entry, 'name': 'security-finite-native-7-2'}],
                                  Path(temporary) / 'candidate', profile, window)
            extract.assert_not_called()
            with mock.patch.object(mod, 'has_reused_evidence', return_value=True), \
                    self.assertRaisesRegex(ValueError, 'fresh vulnerability evidence'):
                mod.collect_scope(AUDIT_ORIGIN, [entry], Path(temporary) / 'published', profile, window)

    def test_published_native_sibling_is_processed_after_collection_failure(self):
        spec = importlib.util.spec_from_file_location('controller_cli_published', ROOT / 'scripts/ci/decision-controller.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        args = SimpleNamespace(packet_directory=Path('/unused'), disposition='accepted', audit_scope='automatic')
        scopes = [(profile,) for profile in mod.NATIVE_PROFILES]
        producer = {**AUDIT_ORIGIN, 'artifacts': [audit_artifacts()[3]]}
        with mock.patch.object(mod, 'published_audit_scopes', return_value=(scopes, {})), \
                mock.patch.object(mod, 'collection', return_value=audit_artifacts()), \
                mock.patch.object(mod, 'producer_window'), \
                mock.patch.object(mod, 'collect_scope', side_effect=[ValueError('unavailable'), (producer, [])]), \
                mock.patch.object(cli, 'propose_findings', return_value={'status': 'covered'}) as propose_findings, \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as stdout, \
                self.assertRaisesRegex(ValueError, 'could not be authenticated and collected'):
            cli.collect_published(args, AUDIT_ORIGIN)
        self.assertEqual(propose_findings.call_args.args[1], producer)
        self.assertEqual(json.loads(stdout.getvalue())['results'], [
            {'profiles': ['finite-native'], 'status': 'collection-failed'},
            {'profiles': ['finite-native-dev'], 'status': 'covered'}])

    def test_audit_script_scans_the_verified_profile_and_requires_current_tag(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            commands = directory / 'tools'
            commands.mkdir()
            scripts = directory / 'scripts/bluebuild'
            scripts.mkdir(parents=True)
            interpreter = '#!' + shutil.which('bash') + '\n'
            skopeo = commands / 'skopeo'
            skopeo.write_text(interpreter + '''set -euo pipefail
if [[ ${!#} == *@sha256:* ]]; then
  printf '%s\\n' "$IMAGE_PROFILE"
elif [[ -f scanned ]]; then
  printf '%s\\n' "$FINAL_DIGEST"
else
  printf '%s\\n' "$INITIAL_DIGEST"
fi
''')
            cosign = commands / 'cosign'
            cosign.write_text(interpreter + '''set -euo pipefail
[[ ${!#} == "ghcr.io/closure-labs/finite@$INITIAL_DIGEST" ]]
[[ $SIGNATURE_VALID == true ]]
touch signed
''')
            for command in (skopeo, cosign):
                command.chmod(0o755)
            (scripts / 'security-run.sh').write_text('''set -euo pipefail
[[ -f signed && $1 == "ghcr.io/closure-labs/finite@$INITIAL_DIGEST" ]]
[[ $2 == ".bluebuild/security-$CHANNEL" && $FINITE_REUSE_INVENTORY == false ]]
touch scanned
''')
            digest = 'sha256:' + 'd' * 64
            environment = {**os.environ, 'PATH': f'{commands}:{os.environ["PATH"]}', 'CHANNEL': 'finite-native',
                           'IMAGE_PROFILE': 'finite-native', 'INITIAL_DIGEST': digest, 'FINAL_DIGEST': digest,
                           'SIGNATURE_VALID': 'true', 'FINITE_REUSE_INVENTORY': 'true'}
            script = ROOT / 'scripts/bluebuild/audit-published.sh'
            for override, status, scanned in (({}, 0, True), ({'SIGNATURE_VALID': 'false'}, 1, False),
                    ({'IMAGE_PROFILE': 'finite-native-dev'}, 2, False), ({'FINAL_DIGEST': 'sha256:' + 'e' * 64}, 2, True)):
                with self.subTest(override=override):
                    for marker in ('signed', 'scanned'):
                        (directory / marker).unlink(missing_ok=True)
                    result = subprocess.run(['bash', script], cwd=directory, env={**environment, **override},
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, status, result.stderr)
                    self.assertEqual((directory / 'scanned').exists(), scanned)

    def test_single_profile_stays_blocked_without_recommending_retired_build(self):
        jobs = [{**{'run_id': 7, 'run_attempt': 2, 'head_sha': HEAD, 'status': 'completed', 'conclusion': 'success'},
                 'name': f'Publish (finite) / {name}'} for name in ('build / build', 'security')]
        window = (datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 1, 2, tzinfo=timezone.utc))
        with mock.patch.object(mod, 'trusted_context'), mock.patch.object(mod, 'require_live_authority_rule'), \
                mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                mock.patch.object(mod, 'collection', side_effect=[jobs, artifacts()[:1]]), \
                mock.patch.object(mod, 'producer_window', return_value=window), \
                mock.patch.object(mod, 'extract_artifact'), \
                mock.patch.object(mod, 'native_result', return_value={'status': 'complete', 'scannerHealth': 'healthy', 'observations': []}), \
                mock.patch('security_admission.verify', return_value={'status': 'review-required'}), \
                mock.patch.object(mod, 'decision_ids', return_value=['a' * 64]), \
                mock.patch.object(mod, 'pending_proposal', return_value=None) as pending, \
                mock.patch.object(mod, 'api') as api:
            result = mod.consolidation_status(ORIGIN)
            pending.assert_called_once_with([], ['a' * 64], mod.PROFILES)
            self.assertEqual(result['status'], 'consolidation-required')
            self.assertFalse(result['manualBuildRequired'])
            self.assertIn('Keep the candidate blocked', result['reason'])
            self.assertFalse(result['authorizesPublication'])
            api.assert_not_called()
            mod.collection.side_effect = [jobs, artifacts()[:1]]
            pending.return_value = {'status': 'pending-review', 'authorizesPublication': False}
            self.assertEqual(mod.consolidation_status(ORIGIN), pending.return_value)
            api.assert_not_called()
        jobs.append({**jobs[0], 'name': 'Publish (finite-dev) / build / build', 'conclusion': 'failure'})
        with mock.patch.object(mod, 'trusted_context'), mock.patch.object(mod, 'require_live_authority_rule'), \
                mock.patch.object(mod, 'producer', return_value=ORIGIN), mock.patch.object(mod, 'collection', return_value=jobs), \
                mock.patch.object(mod, 'api') as api, self.assertRaises(ValueError):
            mod.consolidation_status(ORIGIN)
        api.assert_not_called()

    def test_native_build_completion_requires_both_build_and_signer(self):
        prefix = 'Publish (finite) / build / '
        root = {'name': prefix + 'root / build', 'status': 'completed', 'conclusion': 'success'}
        seal = {**root, 'name': prefix + 'seal / seal'}
        self.assertTrue(mod.completed_publication_build([root, seal], 'finite'))
        for jobs in [[root], [seal], [root, seal, seal],
                     [root, {**seal, 'conclusion': 'failure'}],
                     [root, seal, {**root, 'name': prefix + 'build'}]]:
            with self.subTest(jobs=jobs):
                self.assertFalse(mod.completed_publication_build(jobs, 'finite'))

    def test_covered_single_profile_reuse_does_not_dispatch_another_build(self):
        jobs = [{'run_id': 7, 'run_attempt': 2, 'head_sha': HEAD, 'status': 'completed', 'conclusion': 'success',
                 'name': f'Publish (finite) / {name}'} for name in ('build / build', 'security')]
        window = (datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 1, 2, tzinfo=timezone.utc))
        with mock.patch.object(mod, 'trusted_context'), mock.patch.object(mod, 'require_live_authority_rule'), \
                mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                mock.patch.object(mod, 'collection', side_effect=[jobs, artifacts()[:1]]), \
                mock.patch.object(mod, 'producer_window', return_value=window), mock.patch.object(mod, 'extract_artifact'), \
                mock.patch.object(mod, 'has_reused_evidence', return_value=True), \
                mock.patch.object(mod, 'native_result', return_value={'status': 'complete', 'scannerHealth': 'healthy', 'observations': []}) as native, \
                mock.patch('security_admission.verify', return_value={'status': 'covered'}), mock.patch.object(mod, 'api') as api:
            result = mod.consolidation_status(ORIGIN)
            self.assertEqual(result['status'], 'covered')
            self.assertFalse(result['proposalRequired'])
            self.assertEqual(native.call_args.kwargs['profile'], 'finite')
            self.assertEqual(len(native.call_args.args), 1)
            api.assert_not_called()

    def no_image_jobs(self):
        return [{'name': name, 'run_id': 7, 'run_attempt': 2, 'head_sha': HEAD,
                 'status': 'completed', 'conclusion': conclusion} for name, conclusion in (
            ('Select checks', 'success'), ('Documentation checks', 'success'),
            ('Nix and runtime contracts', 'success'), ('CI gate', 'success'),
            ('Validate (${{ matrix.profile }})', 'skipped'),
            ('Publish (${{ matrix.profile }})', 'skipped'))]

    def test_collect_skips_only_authenticated_no_image_build(self):
        with mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                mock.patch.object(mod, 'collection', side_effect=[[], self.no_image_jobs()]) as inventory, \
                mock.patch.object(mod, 'extract_artifact') as extract, \
                self.assertRaises(mod.NoImageWork):
            mod.collect(7, Path('/unused'))
        self.assertIn('/attempts/2/jobs', inventory.call_args.args[0])
        extract.assert_not_called()

    def test_no_image_detection_rejects_incomplete_failed_or_mismatched_jobs(self):
        mutations = (
            lambda jobs: jobs.clear(),
            lambda jobs: jobs.pop(),
            lambda jobs: jobs[0].update(run_id=8),
            lambda jobs: jobs[0].update(run_attempt=1),
            lambda jobs: jobs[0].update(head_sha='b' * 40),
            lambda jobs: jobs[0].update(status='in_progress'),
            lambda jobs: jobs[3].update(conclusion='failure'),
            lambda jobs: jobs[-1].update(conclusion='success'),
            lambda jobs: jobs.append(copy.deepcopy(jobs[0])),
            lambda jobs: jobs.append({**jobs[0], 'name': 'Publish (finite) / security'}),
        )
        for mutation in mutations:
            jobs = self.no_image_jobs()
            mutation(jobs)
            with self.subTest(mutation=mutation), mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                    mock.patch.object(mod, 'collection', side_effect=[[], jobs]), \
                    mock.patch.object(mod, 'api', return_value=RUN):
                try:
                    mod.collect(7, Path('/unused'))
                except mod.NoImageWork:
                    self.fail('Incomplete or image-producing build was incorrectly ignored')
                except ValueError:
                    pass
                else:
                    self.fail('Missing native scans must fail closed')

    def test_native_signer_awaiting_review_does_not_create_a_paired_scan_requirement(self):
        jobs = self.no_image_jobs()
        jobs.append({**jobs[0], 'name': 'Native production / Sign the qualified native developer digest for bootc',
                     'conclusion': 'failure'})
        native = {**artifacts()[0], 'name': 'security-finite-native-dev-7-2'}
        with mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                mock.patch.object(mod, 'collection', side_effect=[[native], jobs]), \
                self.assertRaises(mod.NoImageWork):
            mod.collect(7, Path('/unused'))

    def test_security_decision_pushes_keep_source_checks_and_only_report_changed_image_inputs(self):
        import impact
        import security_admission

        def tree():
            return subprocess.check_output(['git', 'write-tree'], text=True).strip()

        def check_push(before, profiles=(), native=(), nix=False):
            head = tree()
            Path('event').write_text(json.dumps({'before': before, 'after': head}))
            Path('output').write_text('')
            with mock.patch.dict(os.environ, GITHUB_EVENT_NAME='push', GITHUB_REPOSITORY=mod.REPOSITORY,
                                 GITHUB_REF='refs/heads/main', GITHUB_SHA=head, GITHUB_EVENT_PATH='event',
                                 GITHUB_OUTPUT='output', GITHUB_STEP_SUMMARY='summary'):
                impact.main()
            outputs = dict(line.split('=', 1) for line in Path('output').read_text().splitlines())
            self.assertEqual({k: json.loads(v) for k, v in outputs.items()}, {
                'checks': True, 'nix': nix, 'profiles': list(profiles),
            })
            # Continue reporting affected Native sources without selecting them for production.
            affected = ', '.join(sorted((*profiles, *native))) or 'none'
            self.assertEqual(Path('summary').read_text().splitlines()[-1],
                             '- Profiles affected by source changes: ' + affected)

        with tempfile.TemporaryDirectory() as temporary, contextlib.chdir(temporary):
            subprocess.run(['git', 'init', '-q'], check=True)
            base = tree()
            ledger = Path('automation/decisions/security')
            ledger.mkdir(parents=True)
            for workflow, scope in (('build.yml', mod.CANDIDATE), (mod.NATIVE_PRODUCTION, mod.CANDIDATE),
                                    (mod.PUBLISHED_AUDIT, mod.PUBLISHED)):
                groups = (('finite-native-dev',),) if workflow == mod.NATIVE_PRODUCTION else mod.AUDIT_REVIEW_SCOPES
                for profiles in groups:
                    with self.subTest(workflow=workflow, profiles=profiles):
                        record = proposal()
                        payload = record['payload']
                        payload.update(profiles=list(profiles), reviewScope=scope)
                        producer = payload['packet']['producer']
                        producer['workflow'] = workflow
                        prefix = 'published-security' if scope == mod.PUBLISHED else 'security'
                        producer['artifacts'] = [dict(item, name=f'{prefix}-{profile}-7-2')
                                                 for item, profile in zip(producer['artifacts'], profiles)]
                        security_admission.validate_proposal(record, mod.REPOSITORY)
                        before = tree()
                        Path(mod.authority.proposal_path(record)).write_text(json.dumps(record))
                        subprocess.run(['git', 'add', str(ledger)], check=True)
                        check_push(before)
            check_push(base)
            # The path selector must leave validation of mixed and unreadable
            # records to the independent security checks.
            for disposition in ('rejected', 'revoked'):
                record = proposal()
                record['payload']['disposition'] = disposition
                if disposition == 'revoked':
                    record['kind'] = 'security-revocation'
                    record['payload']['supersedes'] = [mod.canonical_hash(proposal())]
                Path(mod.authority.proposal_path(record)).write_text(json.dumps(record))
            (ledger / ('a' * 64 + '.json')).write_text('{')
            subprocess.run(['git', 'add', str(ledger)], check=True)
            check_push(base)
            Path('recipes').mkdir()
            Path('recipes/finite.yml').touch()
            Path('recipes/finite-native.yml').touch()
            Path('flake.lock').touch()
            subprocess.run(['git', 'add', 'recipes', 'flake.lock'], check=True)
            check_push(base, ('finite',), ('finite-native',), nix=True)

    def test_no_image_detection_never_hides_wrong_attempt_or_partial_scan_archives(self):
        for values in ([{**artifacts()[0], 'name': 'security-finite-7-1'}], artifacts()[:1]):
            with self.subTest(values=values), mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                    mock.patch.object(mod, 'collection', return_value=values), \
                    mock.patch.object(mod, 'api', return_value=RUN), \
                    mock.patch.object(mod, 'skipped_image_work') as skipped, self.assertRaises(ValueError):
                mod.collect(7, Path('/unused'))
            skipped.assert_not_called()
        published = {**ORIGIN, 'workflow': 'image-security.yml'}
        with mock.patch.object(mod, 'producer', return_value=published), \
                mock.patch.object(mod, 'collection', return_value=[]), \
                mock.patch.object(mod, 'skipped_image_work') as skipped, self.assertRaises(ValueError):
            mod.collect(7, Path('/unused'))
        skipped.assert_not_called()

    def test_no_image_cli_returns_success_without_proposal_or_dispatch(self):
        spec = importlib.util.spec_from_file_location('controller_cli_no_image', ROOT / 'scripts/ci/decision-controller.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with mock.patch.object(sys, 'argv', ['decision-controller.py', 'collect', '--run', '7']), \
                mock.patch.object(mod, 'trusted_context'), \
                mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                mock.patch.object(mod, 'collect', side_effect=mod.NoImageWork(ORIGIN)), \
                mock.patch.object(mod, 'current_admission') as admission, \
                mock.patch.object(mod, 'consolidation_status') as dispatch, \
                mock.patch.object(mod, 'propose') as propose, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            cli.main()
        result = json.loads(output.getvalue())
        self.assertEqual(result['status'], 'no-image-work')
        self.assertFalse(result['authorizesPublication'])
        self.assertFalse(result['proposalRequired'])
        admission.assert_not_called()
        dispatch.assert_not_called()
        propose.assert_not_called()

    def test_decision_workflow_cannot_dispatch_legacy_builds(self):
        import yaml
        document = yaml.safe_load((ROOT / '.github/workflows/decision-proposals.yml').read_text())
        events = document[True]
        self.assertNotIn('push', events)
        self.assertEqual(events['workflow_run']['workflows'], ['Build Finite', 'Audit published image security'])
        condition = document['jobs']['reconcile']['if']
        self.assertNotIn("workflow_run.event == 'push'", condition)
        self.assertIn("workflow_run.name == 'Audit published image security'", condition)
        inputs = events['workflow_dispatch']['inputs']
        self.assertEqual(set(inputs), {'producer_run', 'disposition', 'rationale', 'audit_scope', 'decision_hash'})
        self.assertEqual(inputs['disposition']['options'], ['accepted', 'rejected', 'revoked'])
        job = document['jobs']['reconcile']
        self.assertEqual(job.get('permissions', document['permissions'])['actions'], 'read')
        tokens = [yaml.safe_load(step['with']['permissions']) for step in job['steps']
                  if step.get('uses') == '$/.github/actions/review-app-token']
        self.assertEqual([token['actions'] for token in tokens], ['read'])
        script = next(step['run'] for step in job['steps'] if 'PRODUCER_RUN' in step.get('env', {}))
        self.assertNotIn('reconcile-decisions.py', script)
        for operation in ('revoke', 'collect --native-build-scan', 'collect --run', 'replay-audits'):
            self.assertIn('decision-controller.py ' + operation, script)

    def test_producer_scope_cannot_be_overridden_in_packet_validation(self):
        document = proposal()
        document['payload']['reviewScope'] = 'published-audit'
        with mock.patch.object(mod, 'producer') as reader, self.assertRaisesRegex(ValueError, 'review scope'):
            mod.validate_proposal_packet(document)
        reader.assert_not_called()

    def test_native_developer_scope_requires_its_exact_attempt_and_profile(self):
        native = {**ORIGIN, 'workflow': mod.NATIVE_PRODUCTION}
        artifact = {**artifacts()[0], 'name': 'security-finite-native-dev-7-2'}
        self.assertEqual(mod.scan_profiles(native), ('finite-native-dev',))
        self.assertEqual(mod.artifacts_for(native, [*artifacts(), artifact]), {'finite-native-dev': artifact})
        for leftovers in (artifacts(), [{**artifact, 'name': 'security-finite-native-dev-7-1'}]):
            with self.subTest(leftovers=leftovers), self.assertRaises(ValueError):
                mod.artifacts_for(native, leftovers)
        with mock.patch.object(mod, 'producer', return_value=native), \
                mock.patch.object(mod, 'collection', return_value=artifacts()), \
                self.assertRaises(mod.NoImageWork):
            mod.collect(7, Path('/unused'))

    def test_mixed_build_creates_disjoint_native_and_ostree_packet_identities(self):
        for profile in mod.NATIVE_PROFILES:
            archive = {**artifacts()[0], 'id': 3, 'name': f'security-{profile}-7-2'}
            scans = [*artifacts(), archive]
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as directory, \
                    mock.patch.object(mod, 'api', return_value=RUN), mock.patch.object(mod, 'collection', return_value=scans), \
                    mock.patch.object(mod, 'extract_artifact'), mock.patch.object(mod, 'native_result', return_value={
                        'status': 'complete', 'scannerHealth': 'healthy', 'observations': []}):
                for native, profiles, entries in ((True, (profile,), [archive]), (False, mod.PROFILES, artifacts())):
                    origin, _ = mod.collect(7, Path(directory) / profiles[0], native=native)
                    self.assertEqual(mod.scan_profiles(origin), profiles)
                    self.assertEqual([entry['id'] for entry in origin['artifacts']], [entry['id'] for entry in entries])

    def test_native_build_scan_cannot_mix_profiles_or_use_a_previous_attempt(self):
        stable, developer = [{**artifacts()[0], 'name': f'security-{profile}-7-2'} for profile in mod.NATIVE_PROFILES]
        with mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                mock.patch.object(mod, 'collection', return_value=[stable, developer]), \
                self.assertRaisesRegex(ValueError, 'one native scan profile per run'):
            mod.collect(7, Path('/unused'), native=True)
        with mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                mock.patch.object(mod, 'collection', return_value=[{**stable, 'name': 'security-finite-native-7-1'}]), \
                self.assertRaises(mod.NoImageWork):
            mod.collect(7, Path('/unused'), native=True)

    def test_native_developer_admission_does_not_supersede_grub_decisions(self):
        import security_admission
        legacy = proposal()
        native = copy.deepcopy(legacy)
        native['payload']['profiles'] = ['finite-native-dev']
        native['payload']['packet']['producer']['workflow'] = mod.NATIVE_PRODUCTION
        security_admission.validate_proposal(native, mod.REPOSITORY)
        with mock.patch.object(mod, 'producer', return_value={**ORIGIN, 'workflow': mod.NATIVE_PRODUCTION}), \
                self.assertRaisesRegex(ValueError, 'authenticated scan producer scope'):
            mod.validate_proposal_packet(legacy)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary, 'automation/decisions/security')
            directory.mkdir(parents=True)
            audit = proposal()
            audit['payload'].update(reviewScope='published-audit', disposition='rejected')
            audit['payload']['packet']['producer']['workflow'] = mod.PUBLISHED_AUDIT
            for document in (legacy, native, audit):
                (directory / (mod.canonical_hash(document) + '.json')).write_text(json.dumps(document))
            with mock.patch.object(mod, 'ROOT', Path(temporary)):
                self.assertEqual(mod.decision_ids(), [mod.canonical_hash(legacy)])
                self.assertEqual(mod.decision_ids(scope='published-audit'), [mod.canonical_hash(audit)])
                self.assertEqual(mod.decision_ids(('finite-native-dev',)), [mod.canonical_hash(native)])
        native['payload']['profiles'] = ['finite-dev', 'finite-native-dev']
        with self.assertRaisesRegex(ValueError, 'explicit and unique'):
            security_admission.validate_proposal(native, mod.REPOSITORY)

    def test_collect_does_not_mistake_full_build_missing_scan_for_valid_partial_packet(self):
        with mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                mock.patch.object(mod, 'collection', return_value=artifacts()[:1]), self.assertRaises(mod.ConsolidationRequired):
            mod.collect(7, Path('/unused'))

    def test_covered_and_pending_skip_registry_upload_and_new_pr(self):
        spec = importlib.util.spec_from_file_location('controller_cli_test', ROOT / 'scripts/ci/decision-controller.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        for statuses, pending in (({'finite': {'status': 'covered'}, 'finite-dev': {'status': 'covered'}}, None),
                                  ({'finite': {'status': 'review-required'}, 'finite-dev': {'status': 'covered'}}, {'status': 'pending-review'})):
            with mock.patch.object(sys, 'argv', ['decision-controller.py', 'collect', '--run', '7', '--packet-directory', '/unused']), \
                    mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                    mock.patch.object(mod, 'trusted_context'), mock.patch.object(mod, 'collect', return_value=(ORIGIN, [])), \
                    mock.patch.object(mod, 'current_admission', return_value=statuses), mock.patch.object(mod, 'decision_ids', return_value=[]), \
                    mock.patch.object(mod, 'pending_proposal', return_value=pending), mock.patch.object(cli.decision_packets, 'push') as push, \
                    mock.patch.object(mod, 'propose') as propose, contextlib.redirect_stdout(io.StringIO()) as output:
                cli.main()
                push.assert_not_called()
                propose.assert_not_called()
                self.assertIn('covered' if pending is None else 'pending-review', output.getvalue())

    def test_pending_snapshot_deduplicates_without_authorizing_publication(self):
        document = proposal()
        path = mod.authority.proposal_path(document)
        pull = {'number': 12, 'user': {'type': 'Bot', 'login': 'finite-review[bot]'}, 'state': 'open',
                'base': {'ref': 'main'}, 'head': {'sha': HEAD, 'repo': {'full_name': mod.REPOSITORY}},
                'html_url': 'https://github.com/closure-labs/finite/pull/12'}
        files = [{'filename': path, 'status': 'added'}]
        with mock.patch.dict(mod.os.environ, {'FINITE_REVIEW_BOT_LOGIN': 'finite-review[bot]'}), \
                mock.patch.object(mod, 'collection', side_effect=[[pull], files]), \
                mock.patch.object(mod.authority, 'document_at', return_value=document):
            pending = mod.pending_proposal([], [])
            self.assertEqual(pending['status'], 'pending-review')
            self.assertFalse(pending['authorizesPublication'])
        with mock.patch.dict(mod.os.environ, {'FINITE_REVIEW_BOT_LOGIN': 'finite-review[bot]'}), \
                mock.patch.object(mod, 'collection', side_effect=[[pull], files]), \
                mock.patch.object(mod.authority, 'document_at', return_value=document):
            self.assertIsNone(mod.pending_proposal([], ['b' * 64]))

    def test_pending_audit_never_suppresses_candidate_and_requires_unchanged_exposure(self):
        def scan(profile, location):
            observation = {'component': 'pkg:generic/kernel@1', 'advisory': 'CVE-2026-12345',
                           'aliases': [], 'severity': 'High', 'knownExploited': False,
                           'locations': [location], 'locationCoverage': 'complete', 'fixVersions': []}
            return mod.normalize_findings({'status': 'pass', 'observations': [observation]}, profile)

        document = proposal()
        document['payload']['reviewScope'] = 'published-audit'
        document['payload']['packet']['producer']['workflow'] = mod.PUBLISHED_AUDIT
        document['payload']['findings'] = scan('finite', '/kernel/1') + scan('finite-dev', '/kernel/1')
        path = mod.authority.proposal_path(document)
        pull = {'number': 12, 'user': {'type': 'Bot', 'login': 'finite-review[bot]'}, 'state': 'open',
                'base': {'ref': 'main'}, 'head': {'sha': HEAD, 'repo': {'full_name': mod.REPOSITORY}}}
        files = [{'filename': path, 'status': 'added'}]
        with mock.patch.dict(mod.os.environ, {'FINITE_REVIEW_BOT_LOGIN': 'finite-review[bot]'}), \
                mock.patch.object(mod, 'collection', side_effect=[[pull], files] * 4), \
                mock.patch.object(mod.authority, 'document_at', return_value=document):
            self.assertIsNone(mod.pending_proposal(scan('finite', '/kernel/1'), []))
            pending = mod.pending_proposal(scan('finite', '/kernel/1'), [], scope='published-audit')
            self.assertFalse(pending['authorizesPublication'])
            self.assertIsNone(mod.pending_proposal(scan('finite', '/kernel/2'), [], scope='published-audit'))
            self.assertIsNone(mod.pending_proposal(scan('finite-native-dev', '/kernel/1'), [], ('finite-native-dev',)))

    def test_uncovered_reused_scan_keeps_recovery_blocked(self):
        with mock.patch.object(mod, 'trusted_context'), mock.patch.object(mod, 'require_live_authority_rule'), \
                mock.patch.object(mod, 'producer', return_value=ORIGIN), mock.patch.object(mod, 'api') as api:
            result = mod.fresh_scan_status(ORIGIN)
            self.assertEqual(result['status'], 'fresh-scans-required')
            self.assertFalse(result['authorizesPublication'])
            self.assertFalse(result['manualBuildRequired'])
            self.assertIn('Keep the candidate blocked', result['reason'])
            api.assert_not_called()

    def test_reused_presence_only_signals_refresh_and_cannot_grant_authority(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            self.assertFalse(mod.has_reused_evidence(directory))
            (directory / 'reuse-provenance.json').write_text('{"approved":true,"reviewer":"forged"}')
            self.assertTrue(mod.has_reused_evidence(directory))

    def test_uncovered_reused_cli_refreshes_before_packet_upload_or_proposal(self):
        spec = importlib.util.spec_from_file_location('reused_controller_cli_test', ROOT / 'scripts/ci/decision-controller.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with mock.patch.object(sys, 'argv', ['decision-controller.py', 'collect', '--run', '7', '--packet-directory', '/unused']), \
                mock.patch.object(mod, 'producer', return_value=ORIGIN), \
                mock.patch.object(mod, 'trusted_context'), mock.patch.object(mod, 'collect', return_value=(ORIGIN, [])), \
                mock.patch.object(mod, 'current_admission', return_value={'finite': {'status': 'review-required'}, 'finite-dev': {'status': 'covered'}}), \
                mock.patch.object(mod, 'has_reused_evidence', return_value=True), \
                mock.patch.object(mod, 'decision_ids', return_value=[]), \
                mock.patch.object(mod, 'pending_proposal', return_value=None) as pending, \
                mock.patch.object(mod, 'fresh_scan_status', return_value={'status': 'fresh-scans-required'}) as fresh, \
                mock.patch.object(cli.decision_packets, 'push') as push, mock.patch.object(mod, 'propose') as propose, \
                contextlib.redirect_stdout(io.StringIO()):
            cli.main()
            fresh.assert_called_once_with(ORIGIN)
            pending.return_value = {'status': 'pending-review', 'authorizesPublication': False}
            cli.main()
            fresh.assert_called_once_with(ORIGIN)
            push.assert_not_called()
            propose.assert_not_called()

    def test_scan_summary_cannot_introduce_markdown_commands_or_mentions(self):
        document = proposal()
        document['payload']['rationale'] = '<script>\n/approve\n@maintainer [link](https://attacker) `code` | table'
        text = mod.summary(document)
        self.assertNotIn('<script>', text)
        self.assertNotIn('\n/approve', text)
        self.assertNotIn('@maintainer', text)
        self.assertNotIn('[link]', text)


class AuditReplay(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('controller_cli_replay', ROOT / 'scripts/ci/decision-controller.py')
        self.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.cli)
        self.args = SimpleNamespace(packet_directory=Path('/unused'), disposition='accepted', audit_scope='automatic')
        self.records = {}
        self.journal = mock.Mock()
        self.journal.read_journal.side_effect = lambda key: self.records.get(key, (None, None))
        self.journal.write_journal.side_effect = self.write_receipt

    def write_receipt(self, key, document, expected):
        self.assertIsNone(expected)
        self.assertNotIn(key, self.records)
        self.records[key] = (document, 'a' * 40)

    def completed_audit(self):
        for scope in mod.AUDIT_REVIEW_SCOPES:
            key, document = mod.audit_collection_receipt(AUDIT_ORIGIN, scope)
            self.records[key] = (document, HEAD)
        run = {**RUN, 'path': '.github/workflows/image-security.yml', 'event': 'schedule',
               'created_at': datetime.now(timezone.utc).isoformat(), 'conclusion': 'success'}
        return [{'total_count': 1, 'workflow_runs': [run]}, run,
                {'total_count': 4, 'jobs': audit_jobs()}, run]

    def probe(self, reads, **changes):
        env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': mod.REPOSITORY, 'GITHUB_REF': 'refs/heads/main',
               'GITHUB_WORKFLOW_REF': mod.AUDIT_WORKFLOW_REF, 'GITHUB_EVENT_NAME': 'schedule', **changes}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(mod, 'api', side_effect=reads) as api, \
                mock.patch('release_set.GitHubClient', return_value=self.journal):
            result = mod.callback_work(env['GITHUB_EVENT_NAME'], {})
        self.assertTrue(all(len(call.args) == 1 and not call.kwargs for call in api.call_args_list))
        self.journal.write_journal.assert_not_called()
        return result, [call.args[0] for call in api.call_args_list]

    def test_scheduled_probe_skips_only_after_all_exact_receipts_and_live_recheck(self):
        result, reads = self.probe(self.completed_audit())
        self.assertFalse(result['needed'])
        self.assertFalse(result['authorizesPublication'])
        self.assertEqual((result['status'], result['unavailableScopes']), ('published-audit-replay-complete', []))
        self.assertIn('/workflows/image-security.yml/runs?', reads[0])
        self.assertIn('/runs/7/attempts/2/jobs?', reads[2])
        self.assertEqual(reads[1], reads[-1])
        self.assertEqual(self.journal.read_journal.call_args_list, [mock.call(key) for key in self.records])

    def test_scheduled_probe_defers_incomplete_failed_or_changed_audits_to_full_replay(self):
        runs, run, jobs, _ = self.completed_audit()
        items = jobs['jobs']
        for bad_jobs in ({**jobs, 'total_count': 5}, {'total_count': 3, 'jobs': items[:-1]},
                         {**jobs, 'jobs': items[:-1] + [items[0]]}, {**jobs, 'jobs': None},
                         *({**jobs, 'jobs': [{**items[0], **bad}, *items[1:]]}
                           for bad in ({'conclusion': 'failure'}, {'run_attempt': 1}, {'head_sha': 'b' * 40},
                                       {'id': 2}, {'name': 'another job'}))):
            with self.subTest(jobs=bad_jobs):
                self.assertTrue(self.probe([runs, run, bad_jobs])[0]['needed'])
        for bad in ({'total_count': 0, 'workflow_runs': []}, {**runs, 'total_count': 2},
                    mod.GitHubReadError('read failed'), {'workflow_runs': [run]}):
            self.assertTrue(self.probe([bad])[0]['needed'])
        for change in ({'run_attempt': 3}, {'head_sha': 'b' * 40}, {'status': 'in_progress'},
                       {'conclusion': 'failure'}, {'path': 'image-security.yml'}):
            self.assertTrue(self.probe([runs, run, jobs, {**run, **change}])[0]['needed'])
            self.assertTrue(self.probe([runs, {**run, **change}])[0]['needed'])

    def test_missing_stale_or_unreadable_receipts_always_run_controller(self):
        reads = self.completed_audit()
        for key, (document, version) in list(self.records.items()):
            for invalid in ((None, None), ({**document, 'runAttempt': 1}, version), (document, 'invalid'),
                            ({**document, 'authorizesPublication': True}, version)):
                self.records[key] = invalid
                self.assertTrue(self.probe(reads)[0]['needed'])
            self.records[key] = (document, version)
        self.journal.read_journal.side_effect = mod.GitHubReadError('unavailable')
        self.assertTrue(self.probe(reads)[0]['needed'])
        for change in ({'GITHUB_WORKFLOW_REF': 'another workflow'}, {'GITHUB_REF': 'refs/heads/feature'},
                       {'GITHUB_EVENT_NAME': 'workflow_dispatch'}):
            result, calls = self.probe([], **change)
            self.assertTrue(result['needed'])
            self.assertEqual(calls, [])

    def test_successful_scope_is_journaled_and_failed_scope_retries_independently(self):
        scopes = [(profile,) for profile in mod.NATIVE_PROFILES]
        stable, dev = [mod.audit_collection_receipt(AUDIT_ORIGIN, scope)[0] for scope in scopes]
        covered = {'status': 'covered'}
        with mock.patch.object(mod, 'collection', return_value=audit_artifacts()) as inventory, \
                mock.patch.object(mod, 'producer_window'), \
                mock.patch.object(mod, 'collect_scope', return_value=(AUDIT_ORIGIN, [])) as collect, \
                mock.patch.object(self.cli, 'propose_findings', side_effect=[ValueError('scan unavailable'), covered, covered]), \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(self.cli.AuditCollectionFailed):
                self.cli.collect_published(self.args, AUDIT_ORIGIN, audit=(scopes, {}), journal=self.journal)
            self.assertEqual(set(self.records), {dev})
            self.cli.collect_published(self.args, AUDIT_ORIGIN, audit=(scopes, {}), journal=self.journal)
            self.assertEqual(set(self.records), {stable, dev})
            self.cli.collect_published(self.args, AUDIT_ORIGIN, audit=(scopes, {}), journal=self.journal)
        self.assertEqual([call.args[3] for call in collect.call_args_list], [scopes[0], scopes[1], scopes[0]])
        self.assertEqual(inventory.call_count, 2)
        self.assertEqual([item['status'] for item in json.loads(output.getvalue().splitlines()[-1])['results']],
                         ['already-collected', 'already-collected'])
        self.assertFalse(self.records[stable][0]['authorizesPublication'])

    def test_receipts_bind_the_producer_attempt_source_and_scope(self):
        profile = ('finite-native',)
        original, document = mod.audit_collection_receipt(AUDIT_ORIGIN, profile)
        for change in ({'runId': 8}, {'runAttempt': 3}, {'headSha': 'b' * 40}):
            self.assertNotEqual(original, mod.audit_collection_receipt({**AUDIT_ORIGIN, **change}, profile)[0])
        self.assertNotEqual(original, mod.audit_collection_receipt(AUDIT_ORIGIN, ('finite-native-dev',))[0])
        self.records[original] = ({**document, 'headSha': 'b' * 40}, 'a' * 40)
        with mock.patch.object(mod, 'collection') as inventory, contextlib.redirect_stderr(io.StringIO()), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(self.cli.AuditCollectionFailed):
            self.cli.collect_published(self.args, AUDIT_ORIGIN, audit=([profile], {}), journal=self.journal)
        inventory.assert_not_called()
        self.journal.write_journal.assert_not_called()

    def test_replay_uses_newest_available_scope_without_reprocessing_siblings(self):
        newest = {**AUDIT_ORIGIN, 'runId': 9}
        older = {**AUDIT_ORIGIN, 'runId': 8}
        stable, dev = [(profile,) for profile in mod.NATIVE_PROFILES]
        with mock.patch.object(mod, 'recent_published_audits', return_value=[newest, older, AUDIT_ORIGIN]), \
                mock.patch.object(mod, 'producer', side_effect=[newest, older]) as producer, \
                mock.patch.object(mod, 'published_audit_scopes', side_effect=[([dev], {}), (list(mod.AUDIT_REVIEW_SCOPES), {})]), \
                mock.patch.object(self.cli, 'collect_published') as collect, contextlib.redirect_stdout(io.StringIO()):
            self.cli.replay_audits(self.args, self.journal)
        self.assertEqual([call.args[0] for call in producer.call_args_list], [9, 8])
        self.assertEqual([(call.args[1]['runId'], call.kwargs['audit'][0]) for call in collect.call_args_list],
                         [(9, [dev]), (8, [mod.PROFILES, stable])])
        self.assertTrue(all(call.kwargs['journal'] is self.journal for call in collect.call_args_list))

    def test_replay_rejects_a_changed_attempt_and_manual_collection_bypasses_receipts(self):
        with mock.patch.object(mod, 'recent_published_audits', return_value=[AUDIT_ORIGIN]), \
                mock.patch.object(mod, 'producer', return_value={**AUDIT_ORIGIN, 'runAttempt': 3}), \
                mock.patch.object(self.cli, 'collect_published') as collect, \
                self.assertRaisesRegex(ValueError, 'changed during replay discovery'):
            self.cli.replay_audits(self.args, self.journal)
        collect.assert_not_called()
        with mock.patch.object(sys, 'argv', ['decision-controller.py', 'collect', '--run', '7']), \
                mock.patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'workflow_dispatch'}), \
                mock.patch.object(mod, 'trusted_context'), mock.patch.object(mod, 'producer', return_value=AUDIT_ORIGIN), \
                mock.patch.object(self.cli, 'collect_published') as collect:
            self.cli.main()
        self.assertIsNone(collect.call_args.kwargs['journal'])

    def test_automatic_audit_callback_and_scheduled_replay_use_the_same_journal(self):
        environments = {'GITHUB_WORKFLOW_REF': mod.AUDIT_WORKFLOW_REF, 'GITHUB_EVENT_NAME': 'workflow_run'}
        with mock.patch.dict(os.environ, environments), mock.patch.object(mod, 'trusted_context'), \
                mock.patch.object(mod, 'producer', return_value=AUDIT_ORIGIN), \
                mock.patch('release_set.GitHubClient', return_value=self.journal) as client, \
                mock.patch.object(self.cli, 'collect_published') as collect, \
                mock.patch.object(self.cli, 'replay_audits') as replay:
            with mock.patch.object(sys, 'argv', ['decision-controller.py', 'collect', '--run', '7']):
                self.cli.main()
            with mock.patch.object(sys, 'argv', ['decision-controller.py', 'replay-audits']):
                with self.assertRaisesRegex(ValueError, 'requires a scheduled reconciliation'):
                    self.cli.main()
                with mock.patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'schedule'}):
                    self.cli.main()
        self.assertIs(collect.call_args.kwargs['journal'], self.journal)
        self.assertIs(replay.call_args.args[1], self.journal)
        self.assertEqual(client.call_args_list, [mock.call(mod.REPOSITORY, 'automation/decision-journal')] * 2)


class BootstrapNativeObservations(unittest.TestCase):
    """Exercise the real native evaluator and publisher receipt before mode cutover."""
    def setUp(self):
        self.policy = mod.module('bootstrap_real_security_policy', ROOT / 'scripts/bluebuild/security-policy.py')
        self.source = mod.load_json(ROOT / 'automation/security/image-policy.json')
        self.now = datetime.now(timezone.utc)
        self.stamp = self.now.isoformat()

    def bundle(self, directory, profile):
        foundation = 'bluefin' if profile == 'finite' else 'bluefin-dx'
        base = 'ghcr.io/ublue-os/' + foundation + '@sha256:' + 'c' * 64
        trust_path = ROOT / 'sources/bluefin-trust.json'
        trust = json.loads(trust_path.read_text())
        trust_hash = hashlib.sha256(trust_path.read_bytes()).hexdigest()
        baseline = {'schema': 1, 'status': 'verified', 'profile': profile, 'sourceRevision': HEAD,
                    'buildIdentity': 'v1:' + 'b' * 64, 'baseImage': base, 'trustPolicySha256': trust_hash}
        config = {'os': 'linux', 'architecture': 'amd64', 'config': {'Labels': {
            'org.opencontainers.image.source': 'https://github.com/closure-labs/finite',
            'org.opencontainers.image.revision': HEAD, 'io.finite.profile': profile,
            'io.finite.build-inputs': baseline['buildIdentity'],
            'org.opencontainers.image.base.name': base.replace('@', ':stable@'),
            'org.opencontainers.image.base.digest': 'sha256:' + 'c' * 64}}}
        raw_config = json.dumps(config)
        manifest = {'schemaVersion': 2, 'mediaType': 'application/vnd.oci.image.manifest.v1+json',
                    'config': {'mediaType': 'application/vnd.oci.image.config.v1+json',
                               'digest': 'sha256:' + hashlib.sha256(raw_config.encode()).hexdigest(),
                               'size': len(raw_config.encode())}}
        raw_manifest = json.dumps(manifest)
        digest = 'sha256:' + hashlib.sha256(raw_manifest.encode()).hexdigest()
        image = baseline['image'] = 'ghcr.io/closure-labs/finite@' + digest
        sbom = {'source': {'type': 'image', 'metadata': {'manifestDigest': digest}},
                'distro': {'id': 'bluefin', 'versionID': '44'},
                'artifacts': [{'id': str(i), 'type': 'rpm', 'foundBy': 'rpm-db-cataloger',
                               'name': 'package-' + str(i), 'version': '1'} for i in range(100)]}
        sbom['artifacts'][0].update(name='fedora-release-common', version='44-18')
        scan = {'source': {'type': 'image', 'target': {'manifestDigest': digest}},
                'distro': {'name': 'fedora', 'version': '44'},
                'descriptor': {'name': 'grype', 'version': '0.112.0', 'timestamp': self.stamp,
                               'db': {'status': {'valid': True, 'built': self.stamp},
                                      'providers': {'fedora': {'captured': self.stamp}, 'kev': {'captured': self.stamp}}}},
                'matches': [{'vulnerability': {'id': 'CVE-2026-1234', 'severity': 'Low',
                                              'fix': {'state': 'fixed', 'versions': ['2']},
                                              'knownExploited': [], 'cvss': [{'metrics': {'baseScore': 3.1}}]},
                             'relatedVulnerabilities': [{'id': 'GO-2026-6604', 'severity': 'Critical',
                                                         'cvss': [{'metrics': {'baseScore': 9.8}}]}],
                             'artifact': {'id': 'example', 'purl': 'pkg:rpm/fedora/example@1',
                                          'locations': [{'path': '/usr/bin/example'}]}}]}
        coverage = [{'vulnerability': {'provider': 'fedora'}, 'packages': [
            {'os': {'name': 'fedora', 'version': '44'}, 'package': {'name': 'openssl', 'ecosystem': 'rpm'}}]}]
        publisher = {'schema': 1, 'repository': 'closure-labs/finite', 'sourceRevision': HEAD,
                     'trustPolicySha256': trust_hash,
                     'verified': [{'image': base, 'keySha256': trust['keySha256'], 'signatureFormat': 'legacy'}]}
        manifests = {'parent': raw_manifest, 'child': None, 'config': raw_config}
        legacy = copy.deepcopy(self.source)
        if legacy.get('mode') == 'maintainer-decision':
            legacy.update(mode='desktop-critical-only', maxExceptionDays=30,
                          blockedFixableSeverities=['Critical'], blockKnownExploited=False,
                          exceptions=[], seriousAdvisories=[], reviewedDispositions=[], releaseBlockers=[])
        original = self.policy.evaluate(sbom, scan, image, legacy, now=self.now,
                                        database_coverage=coverage, manifests=manifests, approved_baseline=baseline)
        self.assertNotIn('cvss', original['observations'][0])
        for name, value in {'image-manifest.json': manifest, 'image-config.json': config,
                            'approved-baseline.json': baseline, 'upstream-verification.json': publisher,
                            'security-result.json': original, 'sbom.syft.json': sbom,
                            'vulnerabilities.json': scan, 'database-coverage.json': coverage}.items():
            (directory / name).write_text(json.dumps(value))
        return image, sbom, scan, coverage, baseline, manifests

    def test_legacy_baseline_has_identical_full_risk_ceilings_after_cutover_for_both_profiles(self):
        checked = (ROOT / 'automation/security/image-policy.json').read_bytes()
        from security_decisions import normalize_findings
        for profile in ('finite', 'finite-dev'):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                image, sbom, scan, coverage, baseline, manifests = self.bundle(directory, profile)
                initial = mod.native_result(directory, self.now, self.now, profile)
                health = {key: self.source[key] for key in self.policy.DECISION_FIELDS - {'mode'}}
                health['mode'] = self.policy.DECISION_MODE
                eventual = self.policy.evaluate(sbom, scan, image, health, now=self.now,
                                                database_coverage=coverage, manifests=manifests, approved_baseline=baseline)
                normalized = normalize_findings(initial, profile)
                self.assertEqual(normalized, normalize_findings(eventual, profile))
                self.assertEqual(normalized[0]['severity'], 'Critical')
                self.assertEqual(normalized[0]['cvss'], 9.8)
                self.assertEqual(initial['status'], 'complete')
                self.assertNotIn('admission', initial)
        self.assertEqual((ROOT / 'automation/security/image-policy.json').read_bytes(), checked)

    def test_legacy_ai_fields_cannot_block_or_approve_fresh_native_assessment(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'policy.json'
            legacy = copy.deepcopy(self.source)
            legacy['mode'] = 'desktop-critical-only'
            legacy.update(reviewedDispositions=[{'expiresAt': '2000-01-01T00:00:00Z'}],
                          confirmedDesktopRisks=[{'reviewedBy': 'AI', 'broken': True}],
                          releaseBlockers=[{'reason': 'unvalidated legacy claim'}])
            path.write_text(json.dumps(legacy))
            projected = mod.native_observation_policy(self.policy, path)
            self.assertEqual(set(projected), self.policy.DECISION_FIELDS)
            self.assertEqual(projected['mode'], self.policy.DECISION_MODE)
            self.assertNotIn('reviewedDispositions', projected)
            self.assertEqual(projected['requiredProviders'], self.source['requiredProviders'])

    def test_health_config_projection_fails_closed_for_missing_invalid_or_unknown_fields(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'policy.json'
            for change in ({'maxDatabaseAgeHours': 0}, {'requiredProviders': ['fedora']}, {'schema': True},
                           {'minimumRpmPackages': False}, {'mode': 'unknown'}, {'unknownHealthControl': True}):
                path.write_text(json.dumps({**self.source, **change}))
                with self.subTest(change=change), self.assertRaises(ValueError):
                    mod.native_observation_policy(self.policy, path)
            missing = copy.deepcopy(self.source)
            del missing['coverageProbePackage']
            path.write_text(json.dumps(missing))
            with self.assertRaises(ValueError):
                mod.native_observation_policy(self.policy, path)

    def test_native_health_original_status_provenance_and_cvss_errors_cannot_be_accepted(self):
        changes = [('vulnerabilities.json', lambda value: value['descriptor']['db']['status'].update(valid=False)),
                   ('vulnerabilities.json', lambda value: value['descriptor']['db']['providers'].pop('kev')),
                   ('vulnerabilities.json', lambda value: value['matches'][0]['relatedVulnerabilities'][0].update(cvss=[{'metrics': {'baseScore': 11}}])),
                   ('security-result.json', lambda value: value.update(status='scanner-error')),
                   ('security-result.json', lambda value: value.update(status='complete', scannerHealth='unknown')),
                   ('upstream-verification.json', lambda value: value.update(trustPolicySha256='f' * 64)),
                   ('image-config.json', lambda value: value.update(architecture='arm64'))]
        for name, mutate in changes:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                self.bundle(directory, 'finite')
                path = directory / name
                value = json.loads(path.read_text())
                mutate(value)
                path.write_text(json.dumps(value))
                with self.assertRaises((ValueError, KeyError)):
                    mod.native_result(directory, self.now, self.now, 'finite')


if __name__ == '__main__':
    unittest.main()
