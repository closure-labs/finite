#!/usr/bin/env python3
"""Publisher health authenticates discovery and never treats builds as publication."""
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import publisher_health as health
import release_readiness
from security_decisions import canonical_hash
spec = importlib.util.spec_from_file_location('delivery_health', ROOT / 'scripts/ci/delivery-health.py')
delivery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(delivery)


class PublisherHealth(unittest.TestCase):
    def setUp(self):
        self.proposal = {'kind': 'release-set', 'payload': {'version': '1.2.3', 'sourceRevision': 'a' * 40,
            'channels': {c: {'tag': c + '-1.2.3', 'assets': {'image.iso': 'b' * 64}} for c in health.CHANNELS}}}
        self.run = {'id': 99, 'run_attempt': 2, 'head_sha': 'c' * 40, 'head_branch': 'main',
                    'head_repository': {'full_name': health.REPOSITORY}, 'event': 'workflow_dispatch',
                    'path': '.github/workflows/publish-release-set.yml', 'status': 'completed', 'conclusion': 'failure'}
        self.identity = {'schema': 1, 'proposalHash': canonical_hash(self.proposal),
                         'payloadDigest': canonical_hash(self.proposal['payload']), 'version': '1.2.3',
                         'repository': health.REPOSITORY, 'workflow': 'publish-release-set.yml',
                         'runId': 99, 'runAttempt': 2, 'headSha': 'c' * 40}
        self.artifact = {'id': 10, 'name': 'release-execution-identity-99-2', 'expired': False,
                         'workflow_run': {'id': 99, 'head_sha': 'c' * 40}}
        self.artifacts = [self.artifact]
        self.jobs = [{'name': 'publish', 'conclusion': 'failure',
                      'steps': [{'name': 'stage-publication', 'conclusion': 'failure'}]}]
        self.runs = [self.run]
        self.public = []
        self.published_at = {}
        self.pulls = []
        self.requests = []
        self.producer = None
        self.producer_jobs = []
        self.zip_identity()

    def zip_identity(self, content=None):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('release-execution-identity.json', content or json.dumps(self.identity))
        self.raw = archive.getvalue()
        self.artifact.update(size_in_bytes=len(self.raw), digest='sha256:' + hashlib.sha256(self.raw).hexdigest())

    def api(self, endpoint, **kwargs):
        self.requests.append(endpoint)
        if '/workflows/389737679/' in endpoint: return {'workflow_runs': self.runs}
        if '/artifacts?' in endpoint: return {'total_count': len(self.artifacts), 'artifacts': self.artifacts}
        if endpoint.endswith('/attempts/2') and self.producer is not None: return self.producer
        if '/attempts/2/jobs?' in endpoint and self.producer is not None:
            return {'total_count': len(self.producer_jobs), 'jobs': self.producer_jobs}
        if '/jobs?' in endpoint: return {'total_count': len(self.jobs), 'jobs': self.jobs}
        if endpoint.endswith('/pending_deployments'): return [{'environment': {'name': 'release'}}]
        if '/releases/tags/' in endpoint:
            channel = endpoint.rsplit('/', 1)[1].removesuffix('-1.2.3')
            if channel not in self.public: return None
            return {'tag_name': channel + '-1.2.3', 'draft': False, 'prerelease': False,
                    'published_at': self.published_at.get(channel),
                    'body': '<!-- finite-release-set:' + canonical_hash(self.proposal['payload']) + ' -->',
                    'assets': [{'name': name, 'state': 'uploaded', 'digest': 'sha256:' + 'b' * 64}
                               for name in ('image.iso', 'SHA256SUMS', 'SHA256SUMS.bundle.json')]}
        if '/git/ref/tags/' in endpoint: return {'object': {'type': 'commit', 'sha': 'a' * 40}}
        if '/commits/' in endpoint:
            self.assertEqual(endpoint, health.PREFIX + '/commits/' + self.proposal['payload']['sourceRevision'] + '/pulls?per_page=2')
            self.assertGreater(kwargs['deadline'], health.time.monotonic())
            self.assertLessEqual(kwargs['deadline'], health.time.monotonic() + 5)
            if isinstance(self.pulls, Exception):
                raise self.pulls
            return self.pulls
        raise AssertionError(endpoint)

    def download(self, *args, **kwargs):
        kwargs['stdout'].write(self.raw)

    def inspect(self):
        with patch.object(health.subprocess, 'run', side_effect=self.download):
            return health.inspect_publisher(self.proposal, self.api)

    def test_retired_legacy_workflow_does_not_hide_routed_publisher(self):
        routed = {**self.run, 'path': '.github/workflows/build.yml'}
        self.jobs[0]['name'] = 'Publish release / publish'
        def api(endpoint, **kwargs):
            if '/workflows/389737679/' in endpoint:
                self.assertIs(kwargs.get('missing'), True)
                return None
            return self.api(endpoint, **kwargs)
        with patch.object(health.subprocess, 'run', side_effect=self.download):
            result = health.inspect_publisher(self.proposal, api, routed_runs=[routed])
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(result['phase'], 'Publish release / publish / stage-publication')

    def test_failed_publisher_reports_phase_and_link(self):
        result = self.inspect()
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(result['phase'], 'publish / stage-publication')
        self.assertIn('/99/attempts/2', result['runUrl'])

    def test_environment_wait_is_identified(self):
        self.run.update(status='waiting', conclusion=None)
        self.jobs = [{'name': 'sign', 'conclusion': None}]
        self.assertEqual(self.inspect()['state'], 'waiting_approval')

    def test_partial_and_complete_publication(self):
        self.public = ['finite']
        self.assertEqual(self.inspect()['state'], 'partial')
        self.public = list(health.CHANNELS)
        self.run.update(conclusion='success')
        self.assertEqual(self.inspect()['state'], 'published')

    def published_pair(self):
        self.public = list(health.CHANNELS)
        self.run.update(conclusion='success')
        self.published_at = {'finite': '2026-12-01T14:30:00Z', 'finite-dev': '2026-12-01T14:15:00Z'}
        self.pulls = [{'number': 12, 'state': 'closed', 'base': {'ref': 'main', 'repo': {'full_name': health.REPOSITORY}},
                       'merge_commit_sha': self.proposal['payload']['sourceRevision'],
                       'created_at': '2026-12-01T11:15:00Z', 'merged_at': '2026-12-01T12:30:00Z'}]

    def test_published_pair_reports_exact_source_open_and_merge_until_last_channel(self):
        self.published_pair()
        result = self.inspect()
        self.assertEqual(result['leadTime'], {'pullRequest': 12, 'sourceRevision': 'a' * 40,
                         'openedAt': self.pulls[0]['created_at'], 'mergedAt': self.pulls[0]['merged_at'],
                         'publishedAt': self.published_at['finite'], 'openToPublishSeconds': 3 * 3600 + 15 * 60,
                         'mergeToPublishSeconds': 2 * 3600})
        self.assertEqual(sum('/releases/tags/' in endpoint for endpoint in self.requests), 2)
        self.assertEqual(sum('/commits/' in endpoint for endpoint in self.requests), 1)
        rendered = delivery.summary({'channels': {}, 'release': result, 'problems': []})
        self.assertIn('3:15:00 after source PR [#12](https://github.com/closure-labs/finite/pull/12)', rendered)
        self.assertIn('2:00:00 after it merged', rendered)

    def test_missing_ambiguous_or_invalid_timing_leaves_publication_healthy(self):
        self.published_pair()
        pull = self.pulls[0]
        for pulls in ([], [pull, pull], [None], [dict(pull, merge_commit_sha='d' * 40)],
                      [dict(pull, state='open')], [dict(pull, base={'ref': 'other', 'repo': {'full_name': health.REPOSITORY}})],
                      [dict(pull, base={'ref': 'main', 'repo': {'full_name': 'other/repository'}})],
                      [dict(pull, number=False)], [dict(pull, merged_at=None)], [dict(pull, created_at='invalid')],
                      [dict(pull, merged_at='2026-12-01T11:00:00Z')], [dict(pull, merged_at='2026-12-01T14:20:00Z')],
                      RuntimeError('GitHub GET quota exhausted')):
            with self.subTest(pulls=pulls):
                self.pulls = pulls
                result = self.inspect()
                self.assertEqual(result['state'], 'published')
                self.assertNotIn('leadTime', result)
        self.pulls = [pull]
        self.requests.clear()
        self.published_at['finite'] = None
        result = self.inspect()
        self.assertEqual(result['state'], 'published')
        self.assertNotIn('leadTime', result)
        self.assertFalse(any('/commits/' in endpoint for endpoint in self.requests))
        self.published_pair()
        self.public.pop()
        self.assertEqual(self.inspect()['state'], 'partial')
        self.assertFalse(any('/commits/' in endpoint for endpoint in self.requests))

    def test_successful_job_without_public_products_is_unknown(self):
        self.run['conclusion'] = 'success'
        self.assertEqual(self.inspect()['state'], 'unknown')

    def test_routed_release_uses_its_own_jobs_and_immutable_public_products(self):
        self.runs = []
        self.run.update(path='.github/workflows/build.yml', event='push', conclusion='failure')
        self.public = list(health.CHANNELS)
        self.jobs = [{'name': 'Native production / seal', 'conclusion': 'failure'},
                     # Historical runs can include the retired version PR job.
                     {'name': 'Publish release / next-development', 'conclusion': 'failure'},
                     {'name': 'Publish release / publish', 'conclusion': 'success'}]
        with patch.object(health.subprocess, 'run', side_effect=self.download):
            result = health.inspect_publisher(self.proposal, self.api, routed_runs=[self.run])
            self.assertEqual(result['state'], 'published')
            self.public = []
            self.assertEqual(health.inspect_publisher(self.proposal, self.api, routed_runs=[self.run])['state'], 'unknown')
            self.jobs[-1].update(conclusion='failure', steps=[{'name': 'Commit both releases', 'conclusion': 'failure'}])
            result = health.inspect_publisher(self.proposal, self.api, routed_runs=[self.run])
            self.assertEqual(result['state'], 'failed')
            self.assertEqual(result['phase'], 'Publish release / publish / Commit both releases')

    def test_missing_identity_and_no_runs_are_distinguished(self):
        self.artifacts = []
        self.assertEqual(self.inspect()['state'], 'unknown')
        self.runs = []
        self.assertEqual(self.inspect()['state'], 'not_started')

    def historical_pair(self):
        self.published_pair()
        self.runs = []
        self.run.update(path='.github/workflows/build.yml', workflow_id=309269603, event='push',
                        repository={'full_name': health.REPOSITORY})
        self.branch = 'automation/decision-' + canonical_hash(self.proposal)
        self.decisions = [{'state': 'closed', 'merged_at': '2026-12-01T13:00:00Z',
                           'merge_commit_sha': 'c' * 40,
                           'head': {'ref': self.branch, 'repo': {'full_name': health.REPOSITORY}},
                           'base': {'ref': 'main', 'repo': {'full_name': health.REPOSITORY}}}]
        self.pushes = {'total_count': 1, 'workflow_runs': [self.run]}
        self.jobs = [{'name': 'Publish release / ' + name, 'run_id': 99, 'run_attempt': 2, 'head_sha': 'c' * 40,
                      'status': 'completed', 'conclusion': 'success'} for name in ('prepare', 'sign', 'publish')]

    def inspect_history(self, **kwargs):
        def api(endpoint, **options):
            if endpoint == health.PREFIX + f'/pulls?state=closed&head=closure-labs:{self.branch}&base=main&per_page=2':
                self.requests.append(endpoint)
                return self.decisions
            if endpoint == health.PREFIX + '/actions/workflows/build.yml/runs?branch=main&event=push&head_sha=' + 'c' * 40 + '&per_page=2':
                self.requests.append(endpoint)
                return self.pushes
            if endpoint == health.PREFIX + '/actions/workflows/build.yml/runs?branch=main&event=workflow_dispatch&created=%3E%3D2026-12-01T13:00:00Z&per_page=100':
                self.requests.append(endpoint)
                return self.dispatches
            if '/runs/98/attempts/2/jobs?' in endpoint:
                return {'total_count': 3, 'jobs': [dict(job, run_id=98, conclusion='skipped') for job in self.merge_jobs]}
            return self.api(endpoint, **options)
        with patch.object(health.subprocess, 'run', side_effect=self.download):
            return health.inspect_publisher(self.proposal, api, history_limited=True, **kwargs)

    def test_limited_history_recovers_authenticated_merge_push_after_source_builds_displace_it(self):
        self.historical_pair()
        # A retired direct publisher has no identity and cannot explain this pair.
        self.runs = [dict(self.run, id=12, path='.github/workflows/publish-release-set.yml')]
        result = self.inspect_history()
        self.assertEqual(result['state'], 'published')
        self.assertTrue(result['runUrl'].endswith('/99/attempts/2'))
        self.assertEqual(result['identityRunAttempt'], 2)
        self.assertEqual(len(result['uncorrelatedRuns']), 1)
        self.assertEqual(sum('/pulls?' in endpoint and 'state=closed' in endpoint for endpoint in self.requests), 1)
        self.assertEqual(sum('/workflows/build.yml/' in endpoint for endpoint in self.requests), 1)

    def test_discovery_requires_a_complete_pair_and_no_observed_routed_publisher(self):
        self.historical_pair()
        self.assertEqual(self.inspect()['state'], 'unknown')
        self.public.pop()
        self.assertEqual(self.inspect_history()['state'], 'partial')
        self.public = list(health.CHANNELS)
        self.assertEqual(self.inspect_history(routed_runs=[dict(self.run, id=123)])['state'], 'unknown')
        self.assertFalse(any('state=closed' in endpoint for endpoint in self.requests))

    def historical_dispatch(self):
        self.historical_pair()
        self.pushes['workflow_runs'] = [dict(self.run, id=98)]
        self.merge_jobs = [dict(job) for job in self.jobs]
        self.run.update(event='workflow_dispatch', created_at='2026-12-01T13:01:00Z',
                        display_title='Build Finite [target:finite-vintage-pair]')
        self.dispatches = {'total_count': 1, 'workflow_runs': [self.run]}

    def test_limited_history_recovers_manual_dispatch_with_identity_and_all_phases(self):
        self.historical_dispatch()
        result = self.inspect_history()
        self.assertEqual(result['state'], 'published')
        self.assertTrue(result['runUrl'].endswith('/99/attempts/2'))
        self.assertEqual(sum('event=workflow_dispatch' in endpoint for endpoint in self.requests), 1)
        for field, value in (('event', 'push'), ('head_branch', 'other'), ('workflow_id', 3),
                             ('head_repository', {'full_name': 'other/repo'}), ('repository', {}),
                             ('created_at', '2026-12-01T12:59:59Z'), ('created_at', None),
                             ('display_title', 'Build Finite [target:checks-only]'), ('run_attempt', 1)):
            with self.subTest(field=field), patch.dict(self.run, {field: value}):
                self.assertEqual(self.inspect_history()['state'], 'unknown')
        with patch.dict(self.dispatches, total_count=2):
            self.assertEqual(self.inspect_history()['state'], 'unknown')
            with patch.dict(self.dispatches, workflow_runs=[self.run, self.run]):
                self.assertEqual(self.inspect_history()['state'], 'unknown')
        with patch.dict(self.jobs[1], conclusion='failure'):
            self.assertEqual(self.inspect_history()['state'], 'unknown')
        with patch.dict(self.artifact, expired=True):
            self.assertEqual(self.inspect_history()['state'], 'unknown')
        with patch.dict(self.pushes['workflow_runs'][0], conclusion='failure'):
            self.assertEqual(self.inspect_history()['state'], 'unknown')

    def test_publisher_discovery_rejects_truncated_or_unbounded_inventories(self):
        for key in ('workflow_runs', 'artifacts', 'jobs'):
            for total, items in ((1, []), (0, [{}]), (True, [{}]), (101, [{}] * 101)):
                with self.subTest(key=key, total=total), self.assertRaisesRegex(ValueError, 'incomplete'):
                    health.publisher_inventory({'total_count': total, key: items}, key)

    def test_historical_pair_never_substitutes_public_assets_for_native_evidence(self):
        for case in ('missing-pr', 'duplicate-pr', 'foreign-head', 'unmerged', 'wrong-merge', 'partial-runs',
                     'wrong-workflow', 'dispatch', 'identity-expired', 'digest', 'proposal', 'missing-job',
                     'duplicate-job', 'wrong-attempt', 'skipped'):
            with self.subTest(case=case):
                self.setUp()
                self.historical_pair()
                if case == 'missing-pr': self.decisions.clear()
                if case == 'duplicate-pr': self.decisions *= 2
                if case == 'foreign-head': self.decisions[0]['head']['repo']['full_name'] = 'other/repository'
                if case == 'unmerged': self.decisions[0]['merged_at'] = None
                if case == 'wrong-merge': self.run['head_sha'] = 'd' * 40
                if case == 'partial-runs': self.pushes['total_count'] = 2
                if case == 'wrong-workflow': self.run['workflow_id'] += 1
                if case == 'dispatch': self.run['event'] = 'workflow_dispatch'
                if case == 'identity-expired': self.artifact['expired'] = True
                if case == 'digest': self.artifact['digest'] = 'sha256:' + 'd' * 64
                if case == 'proposal':
                    self.identity['proposalHash'] = 'f' * 64
                    self.zip_identity()
                if case == 'missing-job': self.jobs.pop()
                if case == 'duplicate-job': self.jobs.append(self.jobs[0])
                if case == 'wrong-attempt': self.jobs[0]['run_attempt'] += 1
                if case == 'skipped': self.jobs[1]['conclusion'] = 'skipped'
                self.assertEqual(self.inspect_history()['state'], 'unknown')

    def test_forged_binding_digest_and_identity_cannot_correlate(self):
        for kind in ('binding', 'digest', 'attempt', 'payload', 'oversized'):
            self.setUp()
            if kind == 'binding': self.artifact['workflow_run']['head_sha'] = 'd' * 40
            if kind == 'digest': self.artifact['digest'] = 'sha256:' + 'd' * 64
            if kind == 'attempt': self.identity['runAttempt'] = 1; self.zip_identity()
            if kind == 'payload': self.identity['payloadDigest'] = 'd' * 64; self.zip_identity()
            if kind == 'oversized': self.zip_identity(' ' * (health.IDENTITY_LIMIT + 1))
            with self.subTest(kind=kind): self.assertEqual(self.inspect()['state'], 'unknown')

    def test_queued_and_running_states(self):
        for status, expected in [('queued', 'queued'), ('in_progress', 'running')]:
            self.run.update(status=status, conclusion=None)
            self.assertEqual(self.inspect()['state'], expected)

    def reused_preparation(self):
        self.producer = dict(self.run)
        self.run = {**self.run, 'run_attempt': 3, 'status': 'in_progress', 'conclusion': None}
        self.runs = [self.run]
        prepare = {'name': 'prepare', 'conclusion': 'success', 'status': 'completed',
                   'started_at': '2026-10-22T15:29:34Z', 'completed_at': '2026-10-22T15:44:43Z'}
        self.producer_jobs = [dict(prepare)]
        self.jobs = [dict(prepare), {'name': 'publish', 'conclusion': None}]

    def test_publication_retry_authenticates_reused_identity_and_current_state(self):
        self.reused_preparation()
        result = self.inspect()
        self.assertEqual(result['state'], 'running')
        self.assertIn('/attempts/3', result['runUrl'])
        self.assertEqual(result['identityRunAttempt'], 2)
        self.run.update(status='completed', conclusion='success')
        self.public = list(health.CHANNELS)
        self.assertEqual(self.inspect()['state'], 'published')

    def test_reused_identity_preserves_current_failure_phase(self):
        self.reused_preparation()
        self.run.update(status='completed', conclusion='failure')
        self.jobs[1].update(conclusion='failure', steps=[{'name': 'commit-publication', 'conclusion': 'failure'}])
        result = self.inspect()
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(result['phase'], 'publish / commit-publication')

    def test_prior_identity_requires_native_reuse_and_producer_binding(self):
        for kind in ('new-preparation', 'failed-producer', 'missing-times', 'foreign-head', 'wrong-attempt', 'forged-digest', 'duplicate'):
            self.setUp()
            self.reused_preparation()
            if kind == 'new-preparation': self.jobs[0]['started_at'] = '2026-10-22T16:00:00Z'
            if kind == 'failed-producer': self.producer_jobs[0]['conclusion'] = 'failure'
            if kind == 'missing-times': self.jobs[0].pop('completed_at')
            if kind == 'foreign-head': self.producer['head_sha'] = 'd' * 40
            if kind == 'wrong-attempt': self.producer['run_attempt'] = 1
            if kind == 'forged-digest': self.artifact['digest'] = 'sha256:' + 'd' * 64
            if kind == 'duplicate': self.artifacts.append(dict(self.artifact, id=11))
            with self.subTest(kind=kind): self.assertEqual(self.inspect()['state'], 'unknown')

    def test_invalid_current_identity_never_falls_back_to_older_identity(self):
        self.reused_preparation()
        self.artifact = dict(self.artifact, id=11, name='release-execution-identity-99-3')
        self.artifacts.append(self.artifact)
        self.assertEqual(self.inspect()['state'], 'unknown')

    def test_dispatch_wait_requires_a_matching_skipped_merge_and_no_products(self):
        self.historical_pair()
        self.public = []
        for job in self.jobs:
            job['conclusion'] = 'skipped'
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            decisions = root / 'automation/decisions/releases'
            decisions.mkdir(parents=True)
            (decisions / (canonical_hash(self.proposal) + '.json')).write_text(json.dumps(self.proposal))

            def api(endpoint, **kwargs):
                if '/pulls?state=closed' in endpoint:
                    return self.decisions
                if '/workflows/build.yml/' in endpoint:
                    if 'event=push' in endpoint:
                        return self.pushes
                    return {'workflow_runs': [self.run]}
                if '/git/ref/tags/' in endpoint:
                    return None
                return self.api(endpoint, **kwargs)

            with patch.object(delivery, '__file__', str(root / 'scripts/ci/delivery-health.py')), \
                    patch.object(release_readiness, '__file__', str(root / 'scripts/ci/release_readiness.py')):
                def report():
                    return delivery.inspect('a' * 40, '1.2.3', None, api, datetime.now(timezone.utc))

                waiting = report()
                self.assertTrue(waiting['healthy'])
                self.assertEqual(waiting['release']['state'], 'awaiting_dispatch')
                self.assertIn('manual publication', waiting['blockers'][-1])
                earlier = dict(self.run, id=12, path='.github/workflows/publish-release-set.yml',
                               updated_at='2026-12-01T12:59:59Z')
                with patch.object(self, 'runs', [earlier]):
                    self.assertEqual(report()['release']['state'], 'awaiting_dispatch')
                    for stamp in (None, 'malformed', '2026-12-01T13:00:00Z', '2026-12-02T13:00:00Z'):
                        with self.subTest(stamp=stamp), patch.dict(earlier, updated_at=stamp):
                            self.assertFalse(report()['healthy'])
                    with patch.dict(earlier, status='in_progress'):
                        self.assertFalse(report()['healthy'])
                for key, value in (('run_id', 2), ('run_attempt', 1), ('head_sha', 'd' * 40), ('status', 'queued')):
                    with self.subTest(key=key), patch.dict(self.jobs[0], {key: value}):
                        self.assertFalse(report()['healthy'])
                with patch.object(self, 'jobs', self.jobs[:2]):
                    self.assertFalse(report()['healthy'])
                with patch.object(self, 'jobs', self.jobs + [self.jobs[1]]):
                    self.assertFalse(report()['healthy'])
                with patch.object(self, 'pushes', {**self.pushes, 'workflow_runs': [dict(self.run, id=17)]}):
                    self.assertFalse(report()['healthy'])
                with patch.object(delivery, 'release_status', return_value={'state': 'recovery'}):
                    self.assertFalse(report()['healthy'])
                self.artifacts = []
                self.jobs[0]['conclusion'] = 'failure'
                self.assertFalse(report()['healthy'])

    def test_healthy_builds_do_not_hide_failed_publisher_and_wait_is_informational(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            decisions = root / 'automation/decisions/releases'
            decisions.mkdir(parents=True)
            (decisions / (canonical_hash(self.proposal) + '.json')).write_text(json.dumps(self.proposal))
            now = datetime.now(timezone.utc)
            build = {**self.run, 'id': 8, 'head_sha': 'a' * 40, 'path': '.github/workflows/build.yml',
                     'conclusion': 'success', 'updated_at': now.isoformat()}
            jobs = [{'name': f'Publish ({channel}) / {suffix}', 'conclusion': 'success', 'completed_at': now.isoformat()}
                    for channel in health.CHANNELS for suffix in ('qualification / aggregate', 'promote')]
            def api(endpoint, **kwargs):
                if '/workflows/build.yml/' in endpoint: return {'workflow_runs': [build]}
                if '/runs/8/attempts/' in endpoint: return {'total_count': len(jobs), 'jobs': jobs}
                if '/runs/8/artifacts?' in endpoint: return {'total_count': 0, 'artifacts': []}
                if '/git/ref/tags/' in endpoint: return None
                return self.api(endpoint, **kwargs)
            with patch.object(delivery, '__file__', str(root / 'scripts/ci/delivery-health.py')), \
                    patch.object(health.subprocess, 'run', side_effect=self.download):
                report = delivery.inspect('a' * 40, '1.2.3', None, api, now)
                self.assertFalse(report['healthy'])
                self.assertEqual(report['release']['state'], 'failed')
                self.assertIn('stage-publication', delivery.summary(report))
                self.run.update(status='waiting', conclusion=None)
                report = delivery.inspect('a' * 40, '1.2.3', None, api, now)
                self.assertTrue(report['healthy'])
                self.assertTrue(report['blockers'])


if __name__ == '__main__':
    unittest.main()
