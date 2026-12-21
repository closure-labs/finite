#!/usr/bin/env python3
"""Paired preparation is idempotent; incomplete products require recovery."""
import base64
import copy
import contextlib
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import release_readiness as ready
import release_versions as versions
spec = importlib.util.spec_from_file_location('delivery', ROOT / 'scripts/ci/delivery-health.py')
delivery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(delivery)
SHA = 'a' * 40
BOT = 'cl-decider[bot]'


class Readiness(unittest.TestCase):
    def setUp(self):
        self.releases = {}
        self.tags = {}
        self.proposals = []
        self.version = '1.2.3'
        self.proposal = {'kind': 'release-set', 'payload': {'version': self.version, 'sourceRevision': SHA}}

    def api(self, endpoint, missing=False):
        if '/releases/tags/' in endpoint: return self.releases.get(endpoint.rsplit('/', 1)[-1])
        if '/releases?' in endpoint: return list(self.releases.values())
        if '/git/matching-refs/tags/' in endpoint:
            prefix = endpoint.rsplit('/', 1)[-1]
            return [{'ref': 'refs/tags/' + tag} for tag in self.tags if tag.startswith(prefix)]
        if '/git/ref/tags/' in endpoint: return self.tags.get(endpoint.rsplit('/', 1)[-1])
        if '/pulls?' in endpoint: return copy.deepcopy(self.proposals)
        if endpoint.endswith('/pulls/5'):
            return {**copy.deepcopy(self.proposals[0]), 'changed_files': 1, 'state': 'open', 'base': {'ref': 'main'}}
        if '/pulls/5/files?' in endpoint:
            return [{'filename': 'automation/decisions/releases/' + 'b' * 64 + '.json'}]
        if '/contents/' in endpoint:
            raw = json.dumps(self.proposal).encode()
            return {'encoding': 'base64', 'size': len(raw), 'content': base64.b64encode(raw).decode()}
        raise AssertionError(endpoint)

    def status(self):
        return ready.release_status(self.version, self.api, BOT)

    def test_canonical_versions_and_tags(self):
        self.assertEqual(versions.previous_stable('0.8.2-dev'), '0.8.1')
        self.assertIsNone(versions.previous_stable('1.2.0-dev'))
        self.assertEqual(versions.canonical_tag('finite-dev', '0.8.2-dev'), 'finite-dev-0.8.2-dev')
        self.assertEqual(versions.canonical_tag('finite', '0.8.1'), 'finite-0.8.1')
        self.assertFalse(versions.stable_version('0.8.2-dev'))
        for version in ('01.2.3', 'v1.2.3', '1.2.3\n', '1.2.3-rc.1', '1.2.3-dev+meta', '../1.2.3'):
            with self.subTest(version=version):
                self.assertFalse(versions.release_version(version))
                with self.assertRaises(ValueError):
                    versions.canonical_tag('finite', version)

    def test_development_version_skips_without_any_network(self):
        for version in ('01.2.3', '1.2', '1.2.3-rc1', '1.2.3-dev.1', '1.2.3-dev\n'):
            self.assertEqual(ready.release_status(version, lambda *_: self.fail('Unexpected network'))['state'], 'development')

    def stable_pair(self, version='1.2.2'):
        for channel in ready.CHANNELS:
            tag = channel + '-' + version
            self.releases[tag] = {'tag_name': tag, 'draft': False, 'prerelease': False,
                                  'published_at': '2026-10-21T00:00:00Z',
                                  'assets': [{'name': 'SHA256SUMS'}, {'name': 'SHA256SUMS.bundle.json'}]}
            self.tags[tag] = {'object': {'type': 'commit', 'sha': SHA}}

    def test_prerelease_waits_for_complete_stable_pair_at_one_revision(self):
        self.version = '1.2.3-dev'
        self.assertEqual(self.status()['state'], 'waiting-stable')
        self.stable_pair()
        self.releases['finite-dev-1.2.2']['draft'] = True
        self.assertEqual(self.status()['state'], 'waiting-stable')
        self.releases['finite-dev-1.2.2']['draft'] = False
        self.releases['finite-dev-1.2.2']['prerelease'] = True
        self.assertEqual(self.status()['state'], 'waiting-stable')
        self.releases['finite-dev-1.2.2']['prerelease'] = False
        self.assertEqual(self.status()['state'], 'unprepared')
        self.tags['finite-dev-1.2.2']['object']['sha'] = 'b' * 40
        with self.assertRaisesRegex(ValueError, 'different source'):
            self.status()

    def test_skipped_development_version_uses_last_stable_and_preserves_reservations(self):
        self.version = '1.2.4-dev'
        self.stable_pair()
        self.releases['finite-1.2.3-dev'] = {'tag_name': 'finite-1.2.3-dev', 'draft': True}
        self.tags['finite-1.2.3-dev'] = {'object': {'type': 'commit', 'sha': SHA}}
        before = copy.deepcopy((self.releases, self.tags))
        self.assertEqual(ready.prerelease_base(self.version, self.api), '1.2.2')
        self.assertEqual(self.status()['state'], 'unprepared')
        self.assertEqual((self.releases, self.tags), before)

    def test_latest_stable_claim_cannot_fall_back_to_an_older_complete_pair(self):
        self.version = '1.2.11-dev'
        self.stable_pair('1.2.9')
        self.stable_pair('1.2.10')
        self.assertEqual(ready.prerelease_base(self.version, self.api), '1.2.10')
        del self.releases['finite-dev-1.2.10']
        self.assertEqual(self.status()['state'], 'waiting-stable')
        self.stable_pair('1.2.10')
        self.releases['finite-dev-1.2.10']['draft'] = True
        self.assertEqual(self.status()['state'], 'waiting-stable')
        # A read-only token can miss a draft but still sees its reserved tag.
        del self.releases['finite-1.2.10'], self.releases['finite-dev-1.2.10']
        self.assertEqual(self.status()['state'], 'waiting-stable')

    def test_stable_discovery_is_bounded_and_filters_other_cycles(self):
        self.stable_pair('1.1.9')
        self.stable_pair('1.2.4')
        self.stable_pair('2.2.1')
        self.assertIsNone(ready.prerelease_base('1.2.4-dev', self.api))
        self.stable_pair('1.2.2')
        entries = list(self.releases.values())
        calls = []
        def paged(endpoint, **kwargs):
            if '/releases?' in endpoint:
                calls.append(endpoint)
                return [{'tag_name': 'irrelevant'}] * 100 if endpoint.endswith('page=1') else entries
            return self.api(endpoint, **kwargs)
        self.assertEqual(ready.prerelease_base('1.2.4-dev', paged), '1.2.2')
        self.assertEqual(len(calls), 2)
        with self.assertRaisesRegex(ValueError, 'bounded pagination'):
            ready.prerelease_base('1.2.4-dev', lambda endpoint:
                [] if '/git/' in endpoint else [{'tag_name': 'irrelevant'}] * 100)
        for invalid in ({}, [{}], [{'tag_name': 1}]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'Invalid stable release inventory'):
                ready.prerelease_base('1.2.4-dev', lambda endpoint: [] if '/git/' in endpoint else invalid)
        for invalid in ({}, [{}], [{'ref': 'refs/heads/main'}], [{'ref': 'refs/tags/demo'}] * 1001):
            with self.subTest(invalid=str(invalid)[:60]), self.assertRaisesRegex(ValueError, 'stable tag inventory'):
                ready.prerelease_base('1.2.4-dev', lambda _: invalid)
        with self.assertRaisesRegex(RuntimeError, 'authorization'):
            ready.prerelease_base('1.2.4-dev', lambda _: (_ for _ in ()).throw(RuntimeError('authorization')))

    def test_prerelease_is_one_immutable_pair_and_existing_flags_must_match(self):
        self.version = '1.2.3-dev'
        for channel in ready.CHANNELS:
            self.releases[channel + '-' + self.version] = {'draft': False, 'prerelease': True}
        self.assertEqual(self.status()['state'], 'published')
        self.releases['finite-1.2.3-dev']['prerelease'] = False
        self.assertEqual(self.status()['state'], 'recovery')

    def test_stable_pair_requires_assets_and_resolves_bounded_annotated_tags(self):
        self.stable_pair()
        self.releases['finite-1.2.2']['assets'] = []
        self.assertFalse(ready.published_stable_pair('1.2.2', self.api))
        self.stable_pair()
        self.tags['finite-1.2.2']['object'] = {'type': 'tag', 'sha': 'b' * 40}
        def annotated(endpoint, **kwargs):
            if '/git/tags/' in endpoint:
                return {'object': {'type': 'commit', 'sha': SHA}}
            return self.api(endpoint, **kwargs)
        self.assertTrue(ready.published_stable_pair('1.2.2', annotated))
        def loop(endpoint, **kwargs):
            if '/git/tags/' in endpoint:
                return {'object': {'type': 'tag', 'sha': 'b' * 40}}
            return self.api(endpoint, **kwargs)
        with self.assertRaisesRegex(ValueError, 'does not resolve'):
            ready.published_stable_pair('1.2.2', loop)

    def test_both_published_versions_skip_and_partial_requires_recovery(self):
        self.assertEqual(self.status()['state'], 'unprepared')
        self.releases['finite-1.2.3'] = {'draft': False}
        self.assertEqual(self.status()['state'], 'recovery')
        self.releases['finite-dev-1.2.3'] = {'draft': False}
        self.assertEqual(self.status()['state'], 'published')
        self.releases['finite-dev-1.2.3']['draft'] = True
        self.assertEqual(self.status()['state'], 'recovery')
        self.releases.clear()
        self.tags['finite-1.2.3'] = {'object': {'sha': SHA}}
        self.assertEqual(self.status()['state'], 'recovery')

    def test_pending_bot_proposal_prevents_repeated_preparation(self):
        pull = {'number': 5, 'title': 'Review release-set abc', 'user': {'type': 'Bot', 'login': BOT},
                'head': {'sha': SHA}}
        self.proposals = [pull]
        self.assertEqual(self.status()['pullRequest'], 5)
        self.proposals = [{**pull, 'user': {'type': 'User', 'login': 'someone'}}]
        self.assertEqual(self.status()['state'], 'unprepared')

    def test_proposal_head_change_and_incomplete_live_inventory_fail_closed(self):
        self.proposals = [{'number': 5, 'title': 'Review release-set abc',
                           'user': {'type': 'Bot', 'login': BOT}, 'head': {'sha': SHA}}]
        for changed in ({'head': {'sha': 'c' * 40}}, {'changed_files': 2}, {'changed_files': None}):
            def api(endpoint, **kwargs):
                value = self.api(endpoint, **kwargs)
                return {**value, **changed} if endpoint.endswith('/pulls/5') else value
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                ready.release_status(self.version, api, BOT)

    def test_eligible_build_requires_same_revision_both_phases_and_preserved_bytes(self):
        run = {'id': 5, 'run_attempt': 2, 'path': '.github/workflows/build.yml', 'head_sha': SHA,
               'head_branch': 'main', 'status': 'completed', 'conclusion': 'success', 'event': 'push',
               'head_repository': {'full_name': ready.REPOSITORY}}
        jobs = [{'name': f'Publish ({channel}) / {suffix}', 'conclusion': 'success'}
                for channel in ready.CHANNELS for suffix in ('qualification / aggregate', 'promote')]
        artifacts = [{'name': f'finite-qualified-iso-{channel}-5-2', 'expired': False} for channel in ready.CHANNELS]
        self.assertTrue(ready.eligible_build(run, jobs, artifacts, SHA))
        for changed in ({'head_sha': 'c' * 40}, {'conclusion': 'failure'}, {'event': 'pull_request'}):
            self.assertFalse(ready.eligible_build({**run, **changed}, jobs, artifacts, SHA))
        self.assertFalse(ready.eligible_build(run, jobs[:-1], artifacts, SHA))
        self.assertFalse(ready.eligible_build(run, jobs, artifacts[:-1], SHA))
        active = dict(run, status='in_progress', conclusion=None)
        origin = {'run_id': 5, 'run_attempt': 2, 'head_sha': SHA}
        worker = {**origin, 'name': 'Prepare release / prepare', 'status': 'in_progress'}
        completed = [{**job, **origin, 'status': 'completed'}
                     for job in [*jobs, {'name': 'CI gate', 'conclusion': 'success'}]]
        self.assertTrue(ready.eligible_build(active, [*completed, worker], artifacts, SHA, active_run=('5', '2')))
        self.assertFalse(ready.eligible_build(active, [*completed, worker], artifacts, SHA))
        for changed in ({'run_id': 6}, {'run_attempt': 1}, {'head_sha': 'b' * 40},
                        {'status': 'queued'}, {'name': 'prepare'}):
            self.assertFalse(ready.eligible_build(active, [*completed, {**worker, **changed}],
                                                  artifacts, SHA, active_run=('5', '2')))
        self.assertFalse(ready.eligible_build(active, [*completed, worker], artifacts, SHA, active_run=('5', '1')))
        self.assertFalse(ready.eligible_build(active, [*completed[:-1], worker], artifacts, SHA, active_run=('5', '2')))
        self.assertFalse(ready.eligible_build(active, [*completed[:-1], {**completed[-1], 'run_attempt': 1}, worker],
                                              artifacts, SHA, active_run=('5', '2')))
        failed = dict(run, conclusion='failure')
        downstream = {**origin, 'name': 'Prepare release / prepare', 'conclusion': 'failure', 'status': 'completed'}
        for lane in ('Prepare release / prepare', 'Native production / exact-media', 'Build native tools / runtime'):
            self.assertTrue(ready.eligible_build(failed, [*completed, {**downstream, 'name': lane}], artifacts, SHA))
        self.assertFalse(ready.eligible_build(failed, completed, artifacts, SHA))
        self.assertFalse(ready.eligible_build(failed, [*completed, {**downstream, 'name': 'checks'}], artifacts, SHA))
        self.assertFalse(ready.eligible_build(failed, [*completed[:-1], downstream], artifacts, SHA))
        self.assertFalse(ready.eligible_build(failed, [*completed[:-1], {**completed[-1], 'run_attempt': 1},
                                                      downstream], artifacts, SHA))
        artifacts[0]['expired'] = True
        self.assertFalse(ready.eligible_build(run, jobs, artifacts, SHA))

    def test_explicit_producer_attempt_is_fetched_by_native_id(self):
        seen = []
        def api(path):
            seen.append(path)
            return {'id': 17, 'run_attempt': 2}
        self.assertEqual(ready.read_build_run('17/2', api)['id'], 17)
        self.assertEqual(seen, [ready.PREFIX + '/actions/runs/17/attempts/2'])
        with self.assertRaises(ValueError):
            ready.read_build_run('17/1', api)
        for value in ('0', '17/0', '17/2/3', '../17', '17/01'):
            with self.assertRaises(ValueError):
                ready.read_build_run(value, api)

    def test_preparation_finds_required_jobs_and_isos_on_a_later_page(self):
        cli_spec = importlib.util.spec_from_file_location('readiness_cli', ROOT / 'scripts/ci/release-readiness.py')
        cli = importlib.util.module_from_spec(cli_spec)
        cli_spec.loader.exec_module(cli)
        run = {'id': 5, 'run_attempt': 2, 'status': 'completed', 'conclusion': 'success', 'event': 'push',
               'path': '.github/workflows/build.yml', 'head_sha': SHA, 'head_branch': 'main',
               'head_repository': {'full_name': ready.REPOSITORY}}
        jobs = [{'name': f'Publish ({channel}) / {suffix}', 'conclusion': 'success'}
                for channel in ready.CHANNELS for suffix in ('qualification / aggregate', 'promote')]
        artifacts = [{'name': f'finite-qualified-iso-{channel}-5-2', 'expired': False} for channel in ready.CHANNELS]
        def pages(path, *, collection):
            suffix = 'attempts/2/jobs' if collection == 'jobs' else 'artifacts'
            self.assertEqual(path, f'{ready.PREFIX}/actions/runs/5/{suffix}?per_page=100')
            return [{collection: [{'name': str(i)} for i in range(100)]},
                    {collection: jobs if collection == 'jobs' else artifacts}]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'outputs'
            env = {'GITHUB_OUTPUT': str(output), 'GITHUB_STEP_SUMMARY': str(Path(directory) / 'summary'), 'GITHUB_SHA': SHA}
            with patch.dict(os.environ, env, clear=True), patch.object(sys, 'argv', ['readiness', '--build-run', '5/2']), \
                    patch.object(cli, 'release_status', return_value={'state': 'unprepared', 'reason': 'eligible'}), \
                    patch.object(cli, 'read_build_run', return_value=run), patch.object(cli, 'get_metadata', side_effect=pages):
                cli.main()
            self.assertEqual(output.read_text(), 'ready=true\nproducer=5/2\n')

    def test_health_reports_each_channel_and_exact_failed_stage(self):
        now = datetime(2026, 10, 21, tzinfo=timezone.utc)
        def run(number, sha, conclusion):
            return {'id': number, 'run_attempt': 1, 'head_sha': sha, 'head_branch': 'main',
                    'head_repository': {'full_name': ready.REPOSITORY}, 'event': 'push',
                    'status': 'completed', 'conclusion': conclusion,
                    'updated_at': (now - timedelta(hours=1)).isoformat()}
        def api(endpoint, **kwargs):
            if '/workflows/build.yml/runs?' in endpoint:
                return {'workflow_runs': [run(8, SHA, 'failure'), run(7, 'b' * 40, 'success')]}
            if '/runs/8/' in endpoint:
                return {'total_count': 1, 'jobs': [{'name': 'Publish (finite) / qualification / phase (fresh)', 'conclusion': 'failure'}]}
            if '/runs/7/' in endpoint:
                jobs = [{'name': f'Publish ({channel}) / {suffix}', 'conclusion': 'success', 'completed_at': now.isoformat()}
                        for channel in ready.CHANNELS for suffix in ('qualification / aggregate', 'promote')]
                return {'total_count': len(jobs), 'jobs': jobs}
            return self.api(endpoint, **kwargs)
        report = delivery.inspect(SHA, self.version, BOT, api, now)
        self.assertFalse(report['healthy'])
        self.assertIn('phase (fresh)', report['problems'][0])
        self.assertIn('Waiting for both', report['release']['reason'])
        for channel in ready.CHANNELS:
            self.assertEqual(report['channels'][channel]['promoted']['runId'], 7)
        self.assertIn('/actions/runs/7', delivery.summary(report))

    def active_health(self, status, active_jobs, identity=SHA, total_count=None):
        now = datetime(2026, 10, 21, tzinfo=timezone.utc)
        active = {'id': 8, 'run_attempt': 1, 'head_sha': identity, 'head_branch': 'main',
                  'head_repository': {'full_name': ready.REPOSITORY}, 'event': 'push',
                  'status': status, 'conclusion': None, 'updated_at': now.isoformat()}
        previous = {**active, 'id': 7, 'head_sha': 'b' * 40, 'status': 'completed', 'conclusion': 'success'}
        def api(endpoint, **kwargs):
            if '/workflows/build.yml/runs?' in endpoint:
                self.assertNotIn('status=completed', endpoint)
                return {'workflow_runs': [active, previous]}
            if '/runs/8/' in endpoint:
                return {'total_count': len(active_jobs) if total_count is None else total_count, 'jobs': active_jobs}
            if '/runs/7/' in endpoint:
                jobs = [{'name': f'Publish ({channel}) / {suffix}', 'conclusion': 'success', 'completed_at': now.isoformat()}
                        for channel in ready.CHANNELS for suffix in ('qualification / aggregate', 'promote')]
                return {'total_count': len(jobs), 'jobs': jobs}
            return self.api(endpoint, **kwargs)
        return delivery.inspect(SHA, 'development', BOT, api, now)

    def test_active_profile_failure_is_visible_before_other_profile_completes(self):
        jobs = [{'name': 'Publish (finite) / build / build', 'status': 'completed', 'conclusion': 'failure',
                 'steps': [{'name': 'Prepare candidate publication', 'conclusion': 'failure'}]},
                {'name': 'Publish (finite-dev) / qualification / phase (fresh)', 'status': 'in_progress'}]
        report = self.active_health('in_progress', jobs)
        self.assertFalse(report['healthy'])
        self.assertIn('Prepare candidate publication', report['problems'][0])
        self.assertIn('finite-dev', report['activeBuilds'][0]['runningPhases'][0])
        for channel in ready.CHANNELS:
            self.assertEqual(report['channels'][channel]['promoted']['runId'], 7)
        self.assertIn('/actions/runs/8', delivery.summary(report))
        self.assertIsNone(report['buildRun'])

    def test_queued_running_and_approval_waiting_builds_do_not_replace_successful_channels(self):
        for status in ('queued', 'in_progress', 'waiting'):
            report = self.active_health(status, [])
            self.assertTrue(report['healthy'])
            self.assertEqual(bool(report['blockers']), status == 'waiting')
            self.assertEqual(report['channels']['finite']['promoted']['runId'], 7)
        with self.assertRaisesRegex(ValueError, 'Invalid active build identity'):
            self.active_health('in_progress', [], identity='unknown')
        with self.assertRaisesRegex(ValueError, 'Unknown active build status'):
            self.active_health('unknown', [])
        for count in (1, 101):
            with self.assertRaisesRegex(ValueError, 'Active build job inventory is incomplete'):
                self.active_health('in_progress', [], total_count=count)

    def test_monitor_is_read_only_and_retains_health_evidence(self):
        report = {'healthy': True, 'problems': [], 'channels': {},
                  'release': {'state': 'unprepared', 'reason': 'Ready to prepare'}}
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary:
            try:
                os.chdir(temporary)
                summary = Path(temporary) / 'summary.md'
                with patch.dict(os.environ, {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': ready.REPOSITORY,
                                            'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': SHA,
                                            'GITHUB_RUN_ID': '1', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_JOB': 'reconcile',
                                            'GITHUB_STEP_SUMMARY': str(summary)}), \
                        patch.object(delivery, 'root_version', return_value=self.version), \
                        patch.object(delivery, 'inspect', return_value=report):
                    self.assertEqual(delivery.main(), 0)
                retained = json.loads(Path('.bluebuild/delivery-health.json').read_text())
                self.assertTrue(retained['healthy'])
                self.assertEqual(retained['problems'], [])
                self.assertIn('Ready to prepare', summary.read_text())
            finally:
                os.chdir(previous)


class DeliveryHistory(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 29, tzinfo=timezone.utc)
        self.runs = []
        self.jobs = {}
        self.requests = []
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.file = str(Path(self.root.name) / 'scripts/ci/delivery-health.py')

    def add_run(self, number, channels=(), age=1, conclusion='success'):
        self.runs.append({'id': number, 'run_attempt': 1, 'head_sha': 'b' * 40,
                          'head_branch': 'main', 'head_repository': {'full_name': ready.REPOSITORY},
                          'event': 'push', 'status': 'completed', 'conclusion': conclusion,
                          # Updated metadata is not evidence of a fresh promotion.
                          'updated_at': self.now.isoformat(),
                          'created_at': (self.now - timedelta(days=10)).isoformat()})
        self.jobs[number] = [{'name': f'Publish ({channel}) / {suffix}', 'conclusion': 'success',
                             'completed_at': (self.now - timedelta(hours=age)).isoformat()}
                            for channel in channels for suffix in ('qualification / aggregate', 'promote')]
        return self.runs[-1]

    def add_native_job(self, run, name, conclusion='success', *, age=1, status='completed'):
        jobs = self.jobs[run['id']]
        job = {'name': f'Native production / {name}', 'id': run['id'] * 100 + len(jobs) + 1,
               'status': status, 'conclusion': conclusion, 'head_sha': run['head_sha'],
               'run_id': run['id'], 'run_attempt': run['run_attempt'],
               'completed_at': (self.now - timedelta(hours=age)).isoformat()}
        jobs.append(job)
        return job

    def api(self, endpoint):
        self.requests.append(endpoint)
        if '/workflows/build.yml/runs?' in endpoint:
            page = int(endpoint.split('&page=')[-1]) if '&page=' in endpoint else 1
            start = (page - 1) * delivery.HISTORY_PAGE_SIZE
            return {'workflow_runs': self.runs[start:start + delivery.HISTORY_PAGE_SIZE]}
        if '/jobs?' in endpoint:
            number = int(endpoint.split('/runs/')[1].split('/')[0])
            return {'total_count': len(self.jobs[number]), 'jobs': self.jobs[number]}
        raise AssertionError(endpoint)

    def inspect(self, api=None):
        with patch.object(delivery, '__file__', self.file), \
                patch.object(delivery, 'release_status', return_value={'state': 'development', 'reason': 'No release'}):
            return delivery.inspect(SHA, 'development', BOT, api or self.api, self.now)

    def test_finds_both_promotions_after_more_than_thirty_source_only_builds(self):
        for number in range(50, 10, -1):
            self.add_run(number)
        self.add_run(10, ready.CHANNELS)
        report = self.inspect()
        self.assertTrue(report['healthy'])
        self.assertEqual(report['buildHistory'], {'state': 'exhausted', 'pages': 2, 'runs': 41})
        self.assertEqual(report['channels']['finite']['promoted']['runId'], 10)
        self.assertEqual(report['channels']['finite-dev']['promoted']['runId'], 10)
        # Old creation timestamps cannot truncate a recently retried promotion.
        self.assertIn('&page=2', ' '.join(self.requests))

    def test_older_created_run_with_recent_retry_supersedes_stale_promotion(self):
        self.add_run(2, ready.CHANNELS, age=40)
        self.add_run(1, ready.CHANNELS, age=1)
        report = self.inspect()
        self.assertTrue(report['healthy'])
        for channel in ready.CHANNELS:
            self.assertEqual(report['channels'][channel]['promoted']['runId'], 1)

    def test_records_native_attempts_for_both_profiles_and_keeps_legacy_healthy(self):
        stable = self.add_run(3)
        stable.update(path='.github/workflows/build.yml', repository={'full_name': ready.REPOSITORY},
                      event='workflow_dispatch', display_title='Build Finite', run_attempt=2)
        self.add_native_job(stable, 'Verify exact production image and boot its ISO', age=80)
        stable_promotion = self.add_native_job(stable, 'Publish the verified native stable update channel', age=79)
        self.add_native_job(stable, 'Publish the verified native developer update channel', conclusion='skipped')
        dev = self.add_run(2, ready.CHANNELS)
        dev.update(path=stable['path'], repository=stable['repository'], event='schedule')
        dev_qualification = self.add_native_job(dev, 'Verify exact production image and boot its ISO')
        self.add_native_job(dev, 'Publish the verified native developer update channel')

        report = self.inspect()
        self.assertTrue(report['healthy'])
        self.assertEqual(report['channels']['finite']['promoted']['runId'], 2)
        self.assertEqual(report['channels']['finite-native']['promoted'], {
            'runId': 3, 'runAttempt': 2, 'revision': stable['head_sha'],
            'completedAt': stable_promotion['completed_at'], 'jobId': stable_promotion['id']})
        self.assertEqual(report['channels']['finite-native-dev']['qualified']['jobId'], dev_qualification['id'])
        self.assertIn('/actions/runs/3/attempts/2', delivery.summary(report))
        self.assertIn('Current public tag digests are verified separately', delivery.summary(report))
        self.assertEqual(len(self.requests), 3)

    def test_failed_new_source_attempt_and_skipped_jobs_preserve_older_native_evidence(self):
        newer = self.add_run(3, ready.CHANNELS, conclusion='failure')
        newer.update(path='.github/workflows/build.yml', repository={'full_name': ready.REPOSITORY},
                     event='workflow_dispatch', display_title='Build Finite [target:finite-native-dev]', head_sha='c' * 40)
        seal = self.add_native_job(newer, 'Seal the exact native root in the protected environment', conclusion='failure')
        seal['steps'] = [{'name': 'Upload verified sealed candidate without signing credentials', 'conclusion': 'failure'}]
        self.add_native_job(newer, 'Verify exact production image and boot its ISO', conclusion='skipped')
        self.add_native_job(newer, 'Publish the verified native developer update channel', conclusion='skipped')
        older = self.add_run(2)
        older.update(path=newer['path'], repository=newer['repository'], event='schedule', run_attempt=4)
        self.add_native_job(older, 'Verify exact production image and boot its ISO', age=22)
        self.add_native_job(older, 'Publish the verified native developer update channel', age=20)
        irrelevant = self.add_run(1)
        irrelevant.update(path=newer['path'], repository=newer['repository'])
        self.add_native_job(irrelevant, 'Verify exact production image and boot its ISO', conclusion='skipped')

        report = self.inspect()
        dev = report['channels']['finite-native-dev']
        self.assertEqual(dev['latestAttempt'], {'runId': 3, 'runAttempt': 1, 'revision': 'c' * 40,
                                               'state': 'failure', 'qualified': 'skipped', 'promoted': 'skipped'})
        self.assertEqual(dev['promoted']['runAttempt'], 4)
        self.assertEqual(dev['qualified']['runId'], 2)
        self.assertEqual(report['channels']['finite-native'], {'qualified': None, 'promoted': None, 'latestAttempt': None})
        self.assertIn('source differs from this health run', delivery.summary({**report, 'snapshot': {'revision': SHA}}))
        self.assertIn('qualification skipped, promotion skipped', delivery.summary(report))

    def test_conflicting_channel_and_wrong_attempt_cannot_claim_native_receipts(self):
        wrong_channel = self.add_run(3, ready.CHANNELS)
        wrong_channel.update(path='.github/workflows/build.yml', repository={'full_name': ready.REPOSITORY},
                             event='workflow_dispatch', display_title='Build Finite [target:finite-native]')
        self.add_native_job(wrong_channel, 'Verify exact production image and boot its ISO')
        self.add_native_job(wrong_channel, 'Publish the verified native developer update channel')
        wrong_attempt = self.add_run(2)
        wrong_attempt.update(path=wrong_channel['path'], repository=wrong_channel['repository'],
                             event='workflow_dispatch', display_title='Build Finite [target:finite-native]', run_attempt=2)
        qualification = self.add_native_job(wrong_attempt, 'Verify exact production image and boot its ISO')
        qualification['run_attempt'] = 1
        promotion = self.add_native_job(wrong_attempt, 'Publish the verified native stable update channel')
        promotion['head_sha'] = 'a' * 40
        wrong_workflow = self.add_run(1)
        wrong_workflow.update(path='.github/workflows/unrelated.yml', repository=wrong_channel['repository'])
        self.add_native_job(wrong_workflow, 'Verify exact production image and boot its ISO')

        report = self.inspect()
        self.assertTrue(report['healthy'])
        self.assertIsNone(report['channels']['finite-native-dev']['latestAttempt'])
        stable = report['channels']['finite-native']
        self.assertIsNone(stable['promoted'])
        self.assertIsNone(stable['qualified'])
        self.assertEqual(stable['latestAttempt']['runId'], 2)
        self.assertEqual(stable['latestAttempt']['promoted'], 'unobserved')

    def test_manual_promotions_remain_visible_without_an_age_deadline(self):
        self.add_run(1, ready.CHANNELS, age=24 * 30)
        report = self.inspect()
        self.assertTrue(report['healthy'])
        self.assertEqual(report['manualChannels'], ['finite', 'finite-dev', 'finite-native'])
        self.assertIn('Native Dev production has ended', delivery.summary(report))
        self.assertIn('Manual delivery has no promotion deadline', delivery.summary(report))
        for channel in ready.CHANNELS:
            self.assertEqual(report['channels'][channel]['promoted']['runId'], 1)

    def test_only_explicitly_manual_channels_are_exempt_from_the_deadline(self):
        for hours, healthy in ((35.999, True), (36, False), (37, False)):
            self.runs.clear()
            self.jobs.clear()
            self.add_run(1, ready.CHANNELS, age=hours)
            with self.subTest(hours=hours), patch.object(delivery, 'MANUAL_CHANNELS', frozenset({'finite-dev'})):
                report = self.inspect()
                self.assertEqual(report['healthy'], healthy)
                if not healthy:
                    self.assertEqual(report['problems'], ['finite: latest recorded promotion is at least 36 hours old.'])

    def test_unprepared_manual_pair_is_informational_but_partial_release_still_fails(self):
        def status(state):
            with patch.object(delivery, '__file__', self.file), \
                    patch.object(delivery, 'release_status', return_value={'state': state, 'reason': 'Partial release'}):
                return delivery.inspect(SHA, '1.2.3', BOT, self.api, self.now)
        report = status('unprepared')
        self.assertTrue(report['healthy'])
        self.assertIsNone(report['buildRun'])
        self.assertEqual(report['release']['state'], 'unprepared')
        self.assertIn('Waiting for both', report['release']['reason'])
        self.assertEqual(report['blockers'], ['Release 1.2.3 requires a manual paired qualification.'])
        self.assertEqual(status('recovery')['problems'], ['Partial release'])

    def test_partial_channels_and_bounded_unknown_are_not_failed_publication(self):
        for number in range(delivery.HISTORY_PAGE_SIZE * delivery.HISTORY_MAX_PAGES, 0, -1):
            self.add_run(number, ('finite',) if number == 1 else ())
        report = self.inspect()
        self.assertEqual(report['buildHistory']['state'], 'limited')
        self.assertTrue(report['healthy'])
        self.assertEqual(report['channels']['finite']['promoted']['runId'], 1)
        self.assertIsNone(report['channels']['finite-dev']['promoted'])
        self.assertEqual(sum('/workflows/build.yml/' in endpoint for endpoint in self.requests), 5)
        with patch.object(delivery, 'MANUAL_CHANNELS', frozenset({'finite'})):
            automatic = self.inspect()
        self.assertIn('finite-dev: promotion evidence unavailable', automatic['problems'][0])
        self.assertIn('does not establish a failed publication', automatic['problems'][0])

    def test_absent_history_does_not_claim_publication_failed(self):
        report = self.inspect()
        self.assertEqual(report['buildHistory']['state'], 'exhausted')
        self.assertTrue(report['healthy'])
        self.assertEqual(report['problems'], [])
        self.assertTrue(all(channel['promoted'] is None for channel in report['channels'].values()))
        self.assertIn('Unobserved in available history', delivery.summary(report))

    def test_true_latest_failure_is_preserved_alongside_older_promotions(self):
        self.add_run(2, conclusion='failure')
        self.runs[0]['event'] = 'workflow_dispatch'
        self.jobs[2] = [{'name': 'Publish (finite-dev) / promote', 'conclusion': 'failure'}]
        self.add_run(1, ready.CHANNELS)
        report = self.inspect()
        self.assertFalse(report['healthy'])
        self.assertIn('Latest main build failed: Publish (finite-dev) / promote', report['problems'])
        self.assertEqual(report['latestFailedBuild']['runId'], 2)
        self.assertEqual(report['latestFailedBuild']['event'], 'workflow_dispatch')
        self.assertIn('/actions/runs/2/attempts/1', delivery.summary(report))
        self.assertIn('`workflow_dispatch`', delivery.summary(report))

    def test_missing_native_completion_cannot_invent_freshness(self):
        self.add_run(1, ready.CHANNELS)
        del self.jobs[1][0]['completed_at']
        with self.assertRaisesRegex(ValueError, 'evidence unavailable'):
            self.inspect()

    def test_unavailable_page_and_duplicate_inventory_fail_closed(self):
        for number in range(31, 0, -1): self.add_run(number)
        from github_api import GitHubReadError
        def unavailable(endpoint):
            if '&page=2' in endpoint: raise GitHubReadError('Unavailable metadata')
            return self.api(endpoint)
        # Transport errors propagate; no healthy snapshot is fabricated.
        with self.assertRaisesRegex(GitHubReadError, 'Unavailable metadata'):
            self.inspect(unavailable)
        def duplicate(endpoint):
            result = self.api(endpoint)
            if '&page=2' in endpoint: result['workflow_runs'][0] = self.runs[0]
            return result
        with self.assertRaisesRegex(ValueError, 'repeated run identity'):
            self.inspect(duplicate)

    def test_incomplete_jobs_and_artifacts_cannot_authorize_preparation(self):
        self.add_run(1, ready.CHANNELS)
        def incomplete(endpoint):
            result = self.api(endpoint)
            if '/jobs?' in endpoint: result['total_count'] += 1
            return result
        with self.assertRaisesRegex(ValueError, 'job inventory is incomplete'):
            self.inspect(incomplete)
        self.runs[0]['head_sha'] = SHA
        def artifacts(endpoint):
            if '/artifacts?' in endpoint: return {'total_count': 1, 'artifacts': []}
            return self.api(endpoint)
        with self.assertRaisesRegex(ValueError, 'artifact inventory is incomplete'):
            self.inspect(artifacts)

    def test_time_budget_exhaustion_never_produces_a_healthy_snapshot(self):
        with patch.object(delivery.time, 'monotonic', side_effect=[0, delivery.HISTORY_SECONDS]):
            with self.assertRaisesRegex(ValueError, 'observation time budget exhausted'):
                self.inspect()

    def test_budget_crossing_during_last_read_rejects_late_result(self):
        with patch.object(delivery.time, 'monotonic', side_effect=[0, 0, delivery.HISTORY_SECONDS]):
            with self.assertRaisesRegex(ValueError, 'observation time budget exhausted'):
                self.inspect()


class DeliveryHistoryConcurrency(unittest.TestCase):
    def runs(self, count=8):
        return [{'id': number, 'run_attempt': 1} for number in range(1, count + 1)]

    def test_job_reads_are_four_way_bounded_and_preserve_all_results(self):
        from threading import Barrier
        barrier = Barrier(delivery.HISTORY_WORKERS)
        def api(endpoint):
            barrier.wait(timeout=3)
            return {'total_count': 0, 'jobs': []}
        reader = delivery.HistoryReader(api)
        result = list(delivery.job_inventories(self.runs(), reader))
        self.assertEqual({run['id'] for run, jobs in result}, set(range(1, 9)))
        observed = reader.observation()
        self.assertEqual(observed['readCalls'], 8)
        self.assertEqual(observed['completed'], 8)
        self.assertEqual(observed['peakConcurrentReads'], 4)
        self.assertEqual(observed['failed'], 0)
        self.assertGreaterEqual(observed['readSeconds'], 0)
        self.assertGreaterEqual(observed['wallSeconds'], 0)

    def test_failed_batch_does_not_read_later_batches(self):
        from threading import Barrier
        barrier = Barrier(delivery.HISTORY_WORKERS)
        def api(endpoint):
            barrier.wait(timeout=3)
            raise ValueError('Unavailable metadata')
        reader = delivery.HistoryReader(api)
        with self.assertRaisesRegex(ValueError, 'Unavailable metadata'):
            list(delivery.job_inventories(self.runs(150), reader))
        self.assertEqual(reader.read_calls, 4)
        self.assertEqual(reader.failed, 4)
        self.assertEqual(reader.active, 0)

    def test_malformed_first_batch_does_not_read_later_batches(self):
        reader = delivery.HistoryReader(lambda endpoint: {'total_count': 1, 'jobs': []})
        with self.assertRaisesRegex(ValueError, 'incomplete or invalid'):
            list(delivery.job_inventories(self.runs(150), reader))
        self.assertEqual(reader.read_calls, 4)
        self.assertEqual(reader.active, 0)

    def test_partial_and_invalid_inventory_shapes_fail_before_later_batches(self):
        documents = [None, {}, {'total_count': True, 'jobs': []},
                     {'total_count': -1, 'jobs': []}, {'total_count': 101, 'jobs': []},
                     {'total_count': 1, 'jobs': [None]},
                     {'total_count': 1, 'jobs': [{'name': 'phase', 'steps': None}]},
                     {'total_count': 1, 'jobs': [{'name': 'phase', 'steps': [None]}]}]
        for document in documents:
            with self.subTest(document=document):
                reader = delivery.HistoryReader(lambda endpoint: document)
                with self.assertRaisesRegex(ValueError, 'incomplete or invalid'):
                    list(delivery.job_inventories(self.runs(150), reader))
                self.assertEqual(reader.read_calls, 4)

    def test_transport_timeout_rate_limit_and_recovery_keep_bounds(self):
        import github_api
        import subprocess
        from threading import Lock
        from io import StringIO
        for scenario in ('timeout', 'rate-limit', 'recover'):
            with self.subTest(scenario=scenario):
                attempts, lock = {}, Lock()
                def transport(command, **kwargs):
                    self.assertEqual(command[2:4], ['--method', 'GET'])
                    self.assertEqual(kwargs['timeout'], 30)
                    endpoint = command[-1]
                    with lock:
                        attempts[endpoint] = attempts.get(endpoint, 0) + 1
                        attempt = attempts[endpoint]
                    if scenario == 'timeout':
                        raise subprocess.TimeoutExpired(command, 30)
                    limited = scenario == 'rate-limit' or attempt == 1
                    headers = ('HTTP/2 429 Limited\nRetry-After: 3600\n' if scenario == 'rate-limit'
                               else 'HTTP/2 429 Limited\nRetry-After: 2\n' if limited
                               else 'HTTP/2 200 OK\n')
                    body = json.dumps({'total_count': 0, 'jobs': []})
                    return subprocess.CompletedProcess(command, int(limited), headers + '\n' + body, '')
                reader = delivery.HistoryReader(github_api.get_json)
                with patch.object(github_api.subprocess, 'run', side_effect=transport), \
                        patch.object(github_api.time, 'sleep') as sleep, \
                        contextlib.redirect_stderr(StringIO()):
                    if scenario == 'recover':
                        self.assertEqual(len(list(delivery.job_inventories(self.runs(4), reader))), 4)
                        self.assertEqual(set(attempts.values()), {2})
                        self.assertEqual(reader.failed, 0)
                    else:
                        with self.assertRaises(github_api.GitHubReadError):
                            list(delivery.job_inventories(self.runs(150), reader))
                        self.assertEqual(set(attempts.values()), {3 if scenario == 'timeout' else 1})
                        self.assertEqual(reader.failed, 4)
                    self.assertEqual(len(attempts), 4)
                    self.assertEqual(reader.read_calls, 4)
                    self.assertLessEqual(reader.peak, 4)
                    self.assertEqual(reader.active, 0)
                    if scenario == 'rate-limit':
                        sleep.assert_not_called()

    def test_window_releases_full_response_bodies(self):
        import weakref
        class Inventory(dict):
            pass
        references = []
        def api(endpoint):
            result = Inventory(total_count=0, jobs=[], unused='x' * 100000)
            references.append(weakref.ref(result))
            return result
        reader = delivery.HistoryReader(api)
        inventories = delivery.job_inventories(self.runs(150), reader)
        for index, (run, jobs) in enumerate(inventories):
            # Eight admitted-unconsumed results plus the consumer's previous
            # response, never the entire observed history.
            self.assertLessEqual(sum(ref() is not None for ref in references), 9)
            self.assertEqual(run['id'], index + 1)
        self.assertEqual(reader.read_calls, 150)
        self.assertLessEqual(sum(ref() is not None for ref in references), 1)

    def test_mixed_latency_refills_before_oldest_finishes_and_preserves_order(self):
        from threading import Event
        fifth_started = Event()
        def api(endpoint):
            number = int(endpoint.split('/runs/')[1].split('/')[0])
            if number == 1:
                # A fixed four-read batch cannot start run five until run one
                # completes. This dependency tests scheduling, not wall speed.
                self.assertTrue(fifth_started.wait(timeout=3))
            if number == 5:
                fifth_started.set()
            return {'total_count': 0, 'jobs': []}
        reader = delivery.HistoryReader(api)
        results = list(delivery.job_inventories(self.runs(20), reader))
        self.assertEqual([run['id'] for run, jobs in results], list(range(1, 21)))
        self.assertLessEqual(reader.peak, 4)

    def test_reversed_completion_preserves_input_order(self):
        from threading import Event
        events = [Event() for _ in range(4)]
        def api(endpoint):
            number = int(endpoint.split('/runs/')[1].split('/')[0])
            if number < 4:
                self.assertTrue(events[number].wait(timeout=3))
            events[number - 1].set()
            return {'total_count': 0, 'jobs': []}
        results = list(delivery.job_inventories(self.runs(4), delivery.HistoryReader(api)))
        self.assertEqual([run['id'] for run, jobs in results], [1, 2, 3, 4])

    def test_out_of_order_malformed_result_aborts_before_refill(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        release, observed, scheduler_waiting = Event(), Event(), Event()
        real_wait = delivery.wait
        def wait(*args, **kwargs):
            scheduler_waiting.set()
            result = real_wait(*args, **kwargs)
            observed.set()
            return result
        def api(endpoint):
            number = int(endpoint.split('/runs/')[1].split('/')[0])
            if number == 2:
                self.assertTrue(scheduler_waiting.wait(timeout=3))
                return {'total_count': 1, 'jobs': []}
            self.assertTrue(release.wait(timeout=3))
            return {'total_count': 0, 'jobs': []}
        reader = delivery.HistoryReader(api)
        with ThreadPoolExecutor(max_workers=1) as consumer, patch.object(delivery, 'wait', side_effect=wait):
            result = consumer.submit(lambda: list(delivery.job_inventories(self.runs(150), reader)))
            self.assertTrue(observed.wait(timeout=3))
            release.set()
            with self.assertRaisesRegex(ValueError, 'incomplete or invalid'):
                result.result(timeout=3)
        self.assertEqual(reader.read_calls, 4)

    def test_slow_oldest_applies_backpressure_at_eight_inventories(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        release, full = Event(), Event()
        real_wait = delivery.wait
        reader = None
        def wait(pending, **kwargs):
            if len(pending) == 1 and reader.read_calls == delivery.HISTORY_WINDOW:
                full.set()
            return real_wait(pending, **kwargs)
        def api(endpoint):
            number = int(endpoint.split('/runs/')[1].split('/')[0])
            if number == 1:
                self.assertTrue(release.wait(timeout=3))
            return {'total_count': 0, 'jobs': []}
        reader = delivery.HistoryReader(api)
        with ThreadPoolExecutor(max_workers=1) as consumer, patch.object(delivery, 'wait', side_effect=wait):
            result = consumer.submit(lambda: list(delivery.job_inventories(self.runs(20), reader)))
            self.assertTrue(full.wait(timeout=3))
            self.assertEqual(reader.read_calls, 8)
            release.set()
            self.assertEqual(len(result.result(timeout=3)), 20)

    def test_foreground_artifact_and_background_jobs_share_four_slots(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier, Event
        entered, release, waiting = Barrier(5), Event(), Event()
        def api(endpoint):
            if endpoint != 'artifact':
                entered.wait(timeout=3)
                self.assertTrue(release.wait(timeout=3))
            return {}
        reader = delivery.HistoryReader(api)
        original = reader.slots.acquire
        def acquire(*args, **kwargs):
            waiting.set()
            return original(*args, **kwargs)
        with ThreadPoolExecutor(max_workers=5) as pool:
            jobs = [pool.submit(reader, 'job') for _ in range(4)]
            entered.wait(timeout=3)
            with patch.object(reader.slots, 'acquire', side_effect=acquire):
                artifact = pool.submit(reader, 'artifact')
                self.assertTrue(waiting.wait(timeout=3))
                self.assertEqual(reader.read_calls, 4)
                release.set()
                artifact.result(timeout=3)
            for job in jobs:
                job.result(timeout=3)
        self.assertEqual(reader.peak, 4)
        self.assertEqual(reader.read_calls, 5)

    def test_slot_wait_deadline_never_admits_api_call(self):
        for acquired in (False, True):
            clock = [0]
            with patch.object(delivery.time, 'monotonic', side_effect=lambda: clock[0]):
                api = unittest.mock.Mock()
                reader = delivery.HistoryReader(api)
                def acquire(**kwargs):
                    self.assertEqual(kwargs['timeout'], delivery.HISTORY_SECONDS)
                    clock[0] = delivery.HISTORY_SECONDS
                    return acquired
                with patch.object(reader.slots, 'acquire', side_effect=acquire), \
                        patch.object(reader.slots, 'release') as release:
                    with self.assertRaisesRegex(ValueError, 'budget exhausted'):
                        reader('artifact')
                    self.assertEqual(release.call_count, int(acquired))
                api.assert_not_called()
                self.assertEqual(reader.read_calls, 0)
                self.assertEqual(reader.observation()['admissionRejections'], 1)

    def test_late_result_and_queued_reads_respect_unchanged_deadline(self):
        clock = [0]
        def api(endpoint):
            clock[0] = delivery.HISTORY_SECONDS
            return {'jobs': []}
        with patch.object(delivery.time, 'monotonic', side_effect=lambda: clock[0]):
            reader = delivery.HistoryReader(api)
            with self.assertRaisesRegex(ValueError, 'budget exhausted'):
                reader('native-jobs')
            self.assertEqual(reader.read_calls, 1)
            self.assertEqual(reader.failed, 1)
            self.assertEqual(reader.completed, 0)
            with self.assertRaisesRegex(ValueError, 'budget exhausted'):
                reader('next-jobs')
            self.assertEqual(reader.read_calls, 1)
            self.assertEqual(reader.observation()['wallSeconds'], delivery.HISTORY_SECONDS)
            self.assertEqual(reader.observation()['maxReadSeconds'], delivery.HISTORY_SECONDS)
            self.assertEqual(reader.observation()['failureReasons'], {'readError': 0, 'resultDeadline': 1})
            self.assertEqual(reader.observation()['admissionRejections'], 1)

    def test_failed_inspection_emits_counts_without_metadata_or_credentials(self):
        from io import StringIO
        output = StringIO()
        def api(endpoint):
            raise ValueError('Unavailable metadata')
        with contextlib.redirect_stdout(output), self.assertRaisesRegex(ValueError, 'Unavailable metadata'):
            delivery.inspect(SHA, 'development', BOT, api)
        observation = json.loads(output.getvalue().split('Delivery history reads: ')[1])
        self.assertEqual(observation['readCalls'], 1)
        self.assertEqual(observation['failed'], 1)
        self.assertEqual(observation['completed'], 0)
        self.assertEqual(set(observation), {'schema', 'readCalls', 'completed', 'failed',
                         'peakConcurrentReads', 'readSeconds', 'wallSeconds', 'workers', 'budgetSeconds',
                         'admissionRejections', 'failureReasons', 'maxReadSeconds'})


class DeliverySnapshots(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(contextlib.chdir(self.root))
        self.enterContext(patch.dict(os.environ, {'GITHUB_ACTIONS': 'true',
            'GITHUB_REPOSITORY': ready.REPOSITORY, 'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': SHA,
            'GITHUB_RUN_ID': '12', 'GITHUB_RUN_ATTEMPT': '2', 'GITHUB_JOB': 'reconcile',
            'GITHUB_OUTPUT': str(self.root / 'output'), 'GITHUB_STEP_SUMMARY': str(self.root / 'summary')}))
        self.report = {'healthy': True, 'problems': [], 'channels': {}, 'buildRun': 5,
                       'release': {'state': 'unprepared', 'reason': 'Ready to prepare'}}
        self.path = Path('.bluebuild/delivery-health.json')

    def produce(self, healthy=True):
        self.report['healthy'] = healthy
        with patch.object(delivery, 'root_version', return_value='1.2.3'), \
                patch.object(delivery, 'inspect', return_value=self.report) as inspect:
            self.assertEqual(delivery.main(), 0 if healthy else 1)
        return inspect

    def test_failed_inspection_removes_stale_snapshot(self):
        self.produce()
        with patch.object(delivery, 'inspect', side_effect=ValueError('Unavailable inventory')), \
                self.assertRaisesRegex(ValueError, 'Unavailable inventory'):
            delivery.main()
        self.assertFalse(self.path.exists())


if __name__ == '__main__':
    unittest.main()
