#!/usr/bin/env python3
"""Decision monitoring cannot grant authority or hide unavailable GitHub data."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import unittest
import sys
import contextlib
import io
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('decision_health', ROOT / 'scripts/ci/decision-health.py')
health = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(health)
NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
BOT = 'finite-maintainer-decisions[bot]'
REPO = health.REPOSITORY


class Health(unittest.TestCase):
    def setUp(self):
        self.runs = [self.run_record(100, 'success', 1)]
        self.jobs = {}
        self.gnome = dict(self.run_record(200, 'success', 1, attempt=2),
                          repository={'full_name': REPO, 'id': health.REPOSITORY_ID},
                          head_repository={'full_name': REPO, 'id': health.REPOSITORY_ID},
                          path='.github/workflows/dakota-published-audit.yml',
                          created_at=(NOW - timedelta(hours=2)).isoformat())
        self.gnome_job = dict(self.job(self.gnome, 'finite'), name='audit',
                              started_at=(NOW - timedelta(minutes=70)).isoformat(),
                              steps=[{'name': name, 'status': 'completed', 'conclusion': 'success'}
                                     for name in health.GNOME_STEPS])
        self.inventory = {
            'id': 300, 'name': 'gnome-inventory-200-2', 'size_in_bytes': 960000, 'digest': 'sha256:' + 'b' * 64,
            'created_at': (NOW - timedelta(minutes=61)).isoformat(),
            'expires_at': (NOW + timedelta(days=13)).isoformat(), 'expired': False,
            'workflow_run': {'id': 200, 'head_sha': self.gnome['head_sha'], 'head_branch': 'main',
                             'repository_id': health.REPOSITORY_ID, 'head_repository_id': health.REPOSITORY_ID}}
        self.pulls = []
        self.files = {}
        self.issues = []
        self.writes = []

    def run_record(self, run_id, conclusion, hours, attempt=1):
        return {'id': run_id, 'status': 'completed', 'conclusion': conclusion,
                'head_branch': 'main', 'event': 'schedule', 'head_repository': {'full_name': REPO},
                'head_sha': 'a' * 40, 'run_attempt': attempt,
                'updated_at': (NOW - timedelta(hours=hours)).isoformat()}

    def job(self, run, profile, *, conclusion=None, attempt=None, completed_at=None):
        attempt = attempt or run['run_attempt']
        return {'id': (100 * run['id'] + 10 * attempt + health.AUDIT_PROFILES.index(profile)),
                'name': f'audit ({profile})', 'status': 'completed', 'conclusion': conclusion or run['conclusion'],
                'run_id': run['id'], 'head_sha': run['head_sha'], 'run_attempt': attempt,
                'completed_at': completed_at or run['updated_at']}

    def pull(self, pr=12, hours=73, bot=BOT):
        return {'number': pr, 'user': {'login': bot, 'type': 'Bot'}, 'base': {'ref': 'main'},
                'head': {'repo': {'full_name': REPO}}, 'created_at': (NOW - timedelta(hours=hours)).isoformat()}

    def issue(self, number=9, bot=BOT):
        return {'number': number, 'title': health.TITLE, 'body': health.MARKER,
                'user': {'login': bot, 'type': 'Bot'}}

    def api(self, endpoint, method='GET', payload=None):
        if method != 'GET':
            self.writes.append((endpoint, method, payload))
            return {'number': 9}
        path = endpoint.split('?')[0]
        if path.endswith('/actions/workflows/image-security.yml/runs'):
            return {'workflow_runs': deepcopy(self.runs)}
        if path.endswith('/actions/workflows/dakota-published-audit.yml/runs'):
            self.assertEqual(endpoint.split('?')[1], 'branch=main&event=schedule&status=completed&per_page=1')
            return {'total_count': 5 if self.gnome else 0, 'workflow_runs': [deepcopy(self.gnome)] if self.gnome else []}
        if path.endswith('/actions/runs/200/attempts/2/jobs'):
            return {'total_count': 1, 'jobs': [deepcopy(self.gnome_job)]}
        if path.endswith('/actions/runs/200/artifacts'):
            self.assertEqual(endpoint.split('?')[1], 'name=gnome-inventory-200-2&per_page=2')
            artifacts = [deepcopy(self.inventory)] if self.inventory is not None else []
            return {'total_count': len(artifacts), 'artifacts': artifacts}
        if path.endswith('/jobs'):
            run_id = int(path.split('/')[-2])
            run = next(run for run in self.runs if run['id'] == run_id)
            default = [self.job(run, profile) for profile in health.AUDIT_PROFILES]
            return {'jobs': deepcopy(self.jobs.get(run_id, default))}
        if path.endswith('/pulls'): return deepcopy(self.pulls)
        if path.endswith('/issues'): return deepcopy(self.issues)
        if '/pulls/' in path and path.endswith('/files'):
            return deepcopy(self.files.get(int(path.split('/')[-2]), []))
        raise AssertionError('Unexpected API endpoint: ' + endpoint)

    def inspect(self):
        return health.inspect(REPO, BOT, self.api, NOW)

    def test_healthy_closes_only_owned_health_issues(self):
        self.issues = [self.issue(), self.issue(10, 'other[bot]'), dict(self.issue(11), body='unowned')]
        report, issues = self.inspect()
        self.assertTrue(report['healthy'])
        health.reconcile(REPO, report, issues, self.api)
        self.assertEqual(len(self.writes), 1)
        self.assertTrue(self.writes[0][0].endswith('/issues/9'))
        self.assertEqual(self.writes[0][2]['state'], 'closed')

    def test_latest_failed_audit_alerts_despite_recent_success(self):
        self.runs.insert(0, self.run_record(101, 'failure', 0))
        report, issues = self.inspect()
        self.assertFalse(report['healthy'])
        self.assertIn('concluded failure', report['problems'][0])
        health.reconcile(REPO, report, issues, self.api)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.writes[0][1], 'POST')
        self.assertEqual(self.writes[0][2]['title'], health.TITLE)
        self.assertIn('/actions/runs/101', self.writes[0][2]['body'])

    def test_missing_and_stale_scan_fail_at_36_hour_boundary(self):
        for runs in ([], [self.run_record(100, 'success', 36)], [self.run_record(101, 'cancelled', 1)]):
            with self.subTest(runs=runs):
                self.runs = runs
                self.assertFalse(self.inspect()[0]['healthy'])

    def test_gnome_observes_the_existing_read_only_schedule_without_enrolling_a_scan_producer(self):
        import yaml
        document = yaml.safe_load((ROOT / '.github/workflows' / health.GNOME_WORKFLOW).read_text())
        self.assertTrue(document[True]['schedule'])
        self.assertEqual(set(document['jobs']), {'audit'})
        job = document['jobs']['audit']
        self.assertEqual(job.get('name', 'audit'), 'audit')
        self.assertEqual(job['permissions'], {'contents': 'read', 'attestations': 'read'})
        for name in health.GNOME_STEPS:
            self.assertEqual(sum(step.get('name') == name for step in job['steps']), 1)
        upload = next(step for step in job['steps'] if step.get('name') == health.GNOME_STEPS[1])
        self.assertEqual(upload['with']['name'], 'gnome-inventory-${{ github.run_id }}-${{ github.run_attempt }}')
        self.assertNotIn(health.GNOME_WORKFLOW, health.SCAN_PRODUCERS)
        self.assertFalse(self.inspect()[0]['gnomeAuditFailed'])

    def test_gnome_rollout_grace_applies_only_before_the_first_scheduled_inventory(self):
        start = health.GNOME_INVENTORY_START
        def problem(now):
            return health.gnome_audit_problem('repos/' + REPO, REPO, self.api, now)
        self.gnome.update(created_at=start.isoformat(), updated_at=(start + timedelta(hours=1)).isoformat(),
                          conclusion='failure')
        self.assertIn('failure', problem(start + timedelta(hours=2)))
        self.gnome.update(created_at=(start - timedelta(hours=1)).isoformat(), conclusion='success')
        for record in (self.gnome, None):
            self.gnome = record
            self.assertIsNone(problem(start + timedelta(hours=35)))
            self.assertIn('no completed', problem(start + timedelta(hours=36)))

    def test_gnome_freshness_uses_job_completion_and_both_required_steps(self):
        self.gnome['created_at'] = (NOW - timedelta(days=2)).isoformat()
        job = self.gnome_job
        for change in ({'completed_at': (NOW - timedelta(hours=36)).isoformat()},
                       {'conclusion': 'skipped'}, {'steps': job['steps'][:1]}, {'steps': job['steps'][1:]},
                       {'steps': [job['steps'][0], dict(job['steps'][1], conclusion='skipped')]}):
            with self.subTest(change=change), patch.dict(job, change):
                report, _ = self.inspect()
                self.assertTrue(report['gnomeAuditFailed'])
                self.assertFalse(report['healthy'])
                self.assertFalse(report['imageAuditFailed'])
        self.assertTrue(self.inspect()[0]['healthy'])

    def test_gnome_missing_empty_or_expired_inventory_alerts_once_until_restored(self):
        retained = self.inventory
        for archive in (None, dict(retained, size_in_bytes=0), dict(retained, expired=True),
                        dict(retained, expires_at=NOW.isoformat())):
            with self.subTest(archive=archive):
                self.inventory = archive
                report, issues = self.inspect()
                self.assertTrue(report['gnomeAuditFailed'])
                self.assertFalse(report['imageAuditFailed'])
                self.assertIn('inventory archive', report['problems'][0])
                health.reconcile(REPO, report, issues, self.api)
                self.assertEqual(len(self.writes), 1)
                self.assertEqual(self.writes[0][1], 'POST')
                self.issues = [dict(self.issue(), body=self.writes[0][2]['body'])]
        self.inventory = retained
        health.reconcile(REPO, *self.inspect(), self.api)
        self.assertEqual(self.writes[-1][2]['state'], 'closed')

    def test_gnome_malformed_or_unbound_inventory_aborts_before_issue_changes(self):
        self.issues = [self.issue()]
        for record, changes in (
                (self.inventory, [{'id': True}, {'name': 'gnome-inventory-200-1'}, {'workflow_run': None},
                                  {'size_in_bytes': True}, {'size_in_bytes': -1}, {'expired': 0}, {'digest': None},
                                  {'digest': 'sha256:short'}, {'expires_at': 'unknown'},
                                  {'created_at': self.gnome['created_at']}, {'created_at': NOW.isoformat()}]),
                (self.inventory['workflow_run'], [{'id': 201}, {'head_sha': 'c' * 40}, {'head_branch': 'other'},
                                                  {'repository_id': 1}, {'head_repository_id': 1}])):
            for change in changes:
                with self.subTest(change=change), patch.dict(record, change), self.assertRaises(health.HealthError):
                    self.inspect()
        self.assertEqual(self.writes, [])

    def test_gnome_failures_are_stable_across_daily_runs_and_recovery_respects_other_alerts(self):
        for conclusion in ('cancelled', 'timed_out', 'skipped', 'failure'):
            self.gnome.update(conclusion=conclusion)
            report, issues = self.inspect()
            self.assertIn(conclusion, report['problems'][0])
        health.reconcile(REPO, report, issues, self.api)
        [(endpoint, method, payload)] = self.writes
        self.assertEqual((endpoint, method), ('repos/' + REPO + '/issues', 'POST'))
        self.assertIn('dakota-published-audit.yml?query=event%3Aschedule', payload['body'])
        self.issues = [dict(self.issue(), body=payload['body'])]
        self.writes.clear()
        self.runs.insert(0, self.run_record(101, 'success', 0))
        with patch.dict(self.gnome, id=201):
            health.reconcile(REPO, *self.inspect(), self.api)
        self.assertEqual(self.writes, [])
        self.gnome.update(conclusion='success')
        self.pulls = [self.pull()]
        self.files = {12: [{'filename': 'automation/decisions/security/' + 'a' * 64 + '.json'}]}
        health.reconcile(REPO, *self.inspect(), self.api)
        self.assertIn('Decision PR #12', self.writes[-1][2]['body'])
        self.assertNotIn('GNOME', self.writes[-1][2]['body'])
        self.pulls.clear()
        health.reconcile(REPO, *self.inspect(), self.api)
        self.assertEqual(self.writes[-1][2]['state'], 'closed')

    def test_gnome_untrusted_runs_and_mismatched_attempts_abort_before_issue_updates(self):
        for record, changes in (
                (self.gnome, [{'event': 'workflow_dispatch'}, {'head_branch': 'topic'}, {'run_attempt': True},
                              {'path': '.github/workflows/image-security.yml'}, {'head_sha': 'short'},
                              {'conclusion': 'unknown'},
                              {'repository': {'full_name': REPO, 'id': 1}}, {'head_repository': {'full_name': REPO}},
                              {'head_repository': {'full_name': 'fork/finite'}}, {'repository': {'full_name': 'other/repo'}},
                              {'updated_at': (NOW + timedelta(hours=1)).isoformat()}]),
                (self.gnome_job, [{'run_id': 201}, {'run_attempt': 1}, {'head_sha': 'b' * 40}, {'name': 'other'},
                                  {'started_at': NOW.isoformat()},
                                  {'status': 'queued'}, {'completed_at': NOW.isoformat()}, {'steps': None},
                                  {'conclusion': None}, {'steps': [{'name': health.GNOME_STEPS[0]}]},
                                  {'steps': self.gnome_job['steps'] * 2}])):
            for change in changes:
                with self.subTest(change=change), patch.dict(record, change), self.assertRaises(health.HealthError):
                    self.inspect()
        self.assertEqual(self.writes, [])

    def test_gnome_metadata_errors_do_not_close_the_health_issue(self):
        self.issues = [self.issue()]
        for suffix, broken in (('dakota-published-audit.yml/runs', {'total_count': 1, 'workflow_runs': []}),
                               ('/attempts/2/jobs', {'total_count': 2, 'jobs': [self.gnome_job]}),
                               ('/artifacts', {'total_count': 1, 'artifacts': []}),
                               ('/artifacts', {'total_count': 2, 'artifacts': [self.inventory] * 2})):
            def api(endpoint):
                return broken if endpoint.split('?')[0].endswith(suffix) else self.api(endpoint)
            with self.subTest(suffix=suffix), self.assertRaises(health.HealthError):
                health.inspect(REPO, BOT, api, NOW)
        self.assertEqual(self.writes, [])

    def test_native_failure_does_not_obscure_successful_siblings(self):
        latest = self.run_record(101, 'failure', 0)
        self.runs.insert(0, latest)
        self.jobs[101] = [self.job(latest, profile, conclusion='failure' if profile == 'finite-native' else 'success')
                          for profile in health.AUDIT_PROFILES]
        report, issues = self.inspect()
        self.assertFalse(report['healthy'])
        self.assertEqual(report['auditProfiles']['finite-native']['latestConclusion'], 'failure')
        self.assertEqual(report['auditProfiles']['finite-native']['latestSuccessfulRun'], 100)
        self.assertEqual(report['auditProfiles']['finite-native-dev']['latestSuccessfulRun'], 101)
        self.assertEqual([problem for problem in report['problems'] if problem.startswith('finite')],
                         ['finite-native audit in run #101 concluded failure.'])
        health.reconcile(REPO, report, issues, self.api)
        self.assertIn('/actions/runs/101/job/', self.writes[0][2]['body'])

    def test_older_two_channel_success_cannot_satisfy_native_freshness(self):
        self.jobs[100] = [self.job(self.runs[0], profile) for profile in ('finite', 'finite-dev')]
        report, _ = self.inspect()
        self.assertFalse(report['healthy'])
        self.assertEqual(report['auditProfiles']['finite']['latestSuccessfulRun'], 100)
        self.assertIsNone(report['auditProfiles']['finite-native']['latestSuccessfulRun'])

    def test_rerun_keeps_earlier_job_health_without_resetting_freshness(self):
        latest = self.run_record(101, 'success', 0, attempt=2)
        self.runs = [latest]
        original = (NOW - timedelta(hours=36)).isoformat()
        self.jobs[101] = [self.job(latest, profile, attempt=1, completed_at=original) for profile in health.AUDIT_PROFILES]
        self.jobs[101].append(self.job(latest, 'finite-native', attempt=2))
        report, _ = self.inspect()
        self.assertEqual(report['auditProfiles']['finite-native-dev']['lastSuccessfulAt'], original)
        self.assertEqual(report['auditProfiles']['finite-native']['lastSuccessfulAt'], NOW.isoformat())
        self.assertIn('finite-native-dev has a successful audit in run #101 that is at least 36 hours old.',
                      report['problems'])

    def test_audit_job_identity_mismatch_fails_without_issue_mutation(self):
        self.jobs[100] = [{**self.job(self.runs[0], 'finite'), 'head_sha': 'b' * 40}]
        with self.assertRaisesRegex(health.HealthError, 'Invalid or ambiguous published audit job'):
            self.inspect()
        self.assertEqual(self.writes, [])

    def test_foreign_or_untrusted_runs_do_not_satisfy_freshness(self):
        for changed in ({'head_branch': 'branch'}, {'event': 'pull_request'},
                        {'head_repository': {'full_name': 'fork/finite'}}):
            self.runs = [{**self.run_record(100, 'success', 1), **changed}]
            self.assertFalse(self.inspect()[0]['healthy'])

    def test_only_stale_configured_bot_decision_prs_alert(self):
        self.pulls = [self.pull(), self.pull(13, 1), self.pull(14, 73, 'other[bot]'), self.pull(15)]
        self.files = {12: [{'filename': 'automation/decisions/security/' + 'a' * 64 + '.json'}],
                      15: [{'filename': 'flake.lock'}]}
        report, _ = self.inspect()
        self.assertEqual(report['pendingDecisionPRs'], [12])
        self.assertFalse(report['healthy'])

    def test_stale_release_decision_and_72_hour_boundary(self):
        self.pulls = [self.pull(12, 72)]
        self.files = {12: [{'filename': 'automation/decisions/releases/' + 'b' * 64 + '.json'}]}
        self.assertEqual(self.inspect()[0]['pendingDecisionPRs'], [12])

    def test_repeated_unhealthy_report_does_not_create_or_update_issue(self):
        self.runs = []
        report, _ = self.inspect()
        health.reconcile(REPO, report, [], self.api)
        body = self.writes[0][2]['body']
        self.writes.clear()
        health.reconcile(REPO, report, [dict(self.issue(), body=body)], self.api)
        self.assertEqual(self.writes, [])

    def test_duplicate_owned_issues_are_closed_without_changing_decisions(self):
        self.runs = []
        report, _ = self.inspect()
        health.reconcile(REPO, report, [self.issue(), self.issue(10)], self.api)
        self.assertEqual([method for _, method, _ in self.writes], ['PATCH', 'PATCH'])
        self.assertEqual(self.writes[-1][2]['state'], 'closed')
        self.assertTrue(all('/issues/' in endpoint for endpoint, _, _ in self.writes))

    def test_api_errors_never_produce_healthy_status_or_mutations(self):
        for failing_suffix in ('/runs', '/jobs', '/pulls', '/issues', '/files'):
            self.pulls = [self.pull()]
            def broken(endpoint, method='GET', payload=None):
                if endpoint.split('?')[0].endswith(failing_suffix):
                    raise health.HealthError('unavailable')
                return self.api(endpoint, method, payload)
            with self.subTest(endpoint=failing_suffix), self.assertRaises(health.HealthError):
                health.inspect(REPO, BOT, broken, NOW)
            self.assertEqual(self.writes, [])

    def test_collection_paginates_and_exhaustion_is_fatal(self):
        api_calls = []
        def api(endpoint):
            api_calls.append(endpoint)
            return [{}] * 100 if len(api_calls) == 1 else []
        self.assertEqual(len(health.collection(api, 'endpoint?state=open')), 100)
        self.assertIn('&per_page=100&page=2', api_calls[-1])
        with self.assertRaises(health.HealthError):
            health.collection(lambda endpoint: [{}] * 100, 'endpoint')

    def test_malformed_api_and_future_timestamps_are_fatal(self):
        with self.assertRaises(health.HealthError):
            health.collection(lambda endpoint: {'unexpected': []}, 'endpoint')
        self.runs = [self.run_record(100, 'success', -1)]
        with self.assertRaises(health.HealthError): self.inspect()

    def test_context_requires_main_repository_and_explicit_bot(self):
        environment = {'GITHUB_ACTIONS': 'true', 'GITHUB_REF': 'refs/heads/main', 'GITHUB_REPOSITORY': REPO}
        with patch.dict(os.environ, environment, clear=True):
            health.context(REPO, BOT)
            with self.assertRaises(health.HealthError): health.context(REPO, None)
            with patch.dict(os.environ, {'GITHUB_REF': 'refs/heads/branch'}):
                with self.assertRaises(health.HealthError): health.context(REPO, BOT)

    def test_cli_logs_only_fixed_health_status(self):
        report = {'healthy': False, 'problems': ['fixture-sensitive-value'], 'futureMetadata': 'fixture-sensitive-value'}
        output = io.StringIO()
        with patch.object(health, 'context'), patch.object(health, 'inspect', return_value=(report, [])), \
                patch.object(health, 'reconcile'), patch.object(sys, 'argv', ['decision-health.py']), \
                contextlib.redirect_stdout(output):
            self.assertEqual(health.main(), 0)
        self.assertNotIn('fixture-sensitive-value', output.getvalue())
        self.assertIn('needs attention', output.getvalue())

    def test_github_api_failure_timeout_and_invalid_json_are_fatal(self):
        for result in (subprocess.CompletedProcess([], 1, '', 'secret error'),
                       subprocess.CompletedProcess([], 0, 'invalid', '')):
            with patch.object(health.subprocess, 'run', return_value=result), self.assertRaises(health.HealthError):
                health.github('endpoint')
        with patch.object(health.subprocess, 'run', side_effect=subprocess.TimeoutExpired([], 60)), self.assertRaises(health.HealthError):
            health.github('endpoint')


if __name__ == '__main__':
    unittest.main()
