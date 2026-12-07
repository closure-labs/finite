#!/usr/bin/env python3
"""Exercise protected Native producer discovery without network or credentials."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import native_resume_origin as origin


PROFILE = 'finite-native-dev'
SOURCE = 'a' * 40
RUN = 73
BASE = f'repos/{origin.REPOSITORY}/actions/runs/{RUN}'


def when(minute):
    return f'2026-12-07T03:{minute:02d}:00Z'


class Metadata:
    def __init__(self):
        self.attempts = {1: self.attempt(1, 0, 40), 2: self.attempt(2, 45, 59)}
        self.jobs = {attempt: [] for attempt in self.attempts}
        self.artifacts = []
        self.reads = []
        for role, time in (('root', 1), ('seal', 11), ('vm', 25)):
            self.produce(role, 1, time)
        for role in origin.ROLES:
            self.copy(role, 1, 2)

    def attempt(self, number, first, last):
        repository = {'id': origin.REPOSITORY_ID, 'full_name': origin.REPOSITORY}
        return {'id': RUN, 'run_attempt': number, 'workflow_id': origin.WORKFLOW_ID, 'path': origin.WORKFLOW,
                'head_branch': 'main', 'head_sha': SOURCE, 'status': 'completed', 'conclusion': 'failure',
                'event': 'workflow_dispatch', 'repository': repository.copy(), 'head_repository': repository.copy(),
                'run_started_at': when(first), 'updated_at': when(last)}

    def produce(self, role, attempt, start):
        name, prefix, required = origin.ROLES[role]
        steps = [{'name': step, 'number': index, 'status': 'completed', 'conclusion': 'success',
                  'started_at': when(start + index), 'completed_at': when(start + index + 1)}
                 for index, step in enumerate(required, 1)]
        self.jobs[attempt].append({'id': attempt * 100 + len(self.jobs[attempt]) + 1, 'run_id': RUN,
                                   'run_attempt': attempt, 'head_sha': SOURCE, 'name': name,
                                   'status': 'completed', 'conclusion': 'success', 'started_at': when(start),
                                   'completed_at': steps[-1]['completed_at'], 'steps': steps})
        self.artifacts.append({'id': 200 + len(self.artifacts), 'name': f'{prefix}-{PROFILE}-{RUN}-{attempt}',
                               'expired': False, 'digest': 'sha256:' + 'b' * 64, 'size_in_bytes': 120,
                               'created_at': steps[-1]['started_at'], 'workflow_run': {
                                   'id': RUN, 'repository_id': origin.REPOSITORY_ID,
                                   'head_repository_id': origin.REPOSITORY_ID, 'head_branch': 'main', 'head_sha': SOURCE,
                               }})

    def find(self, role, attempt):
        return next(job for job in self.jobs[attempt] if job['name'] == origin.ROLES[role][0])

    def copy(self, role, old, new):
        job = deepcopy(self.find(role, old))
        self.jobs[new].append({**job, 'id': new * 100 + len(self.jobs[new]) + 1, 'run_attempt': new})

    def read(self, endpoint):
        self.reads.append(endpoint)
        if not endpoint.startswith(BASE + '/attempts/'):
            raise AssertionError(endpoint)
        return self.attempts[int(endpoint.rsplit('/', 1)[1])]

    def pages(self, endpoint, collection, *, max_pages):
        self.reads.append(endpoint)
        if max_pages != 2:
            raise AssertionError('Native metadata must remain bounded')
        if endpoint == BASE + '/artifacts?per_page=100' and collection == 'artifacts':
            return [{'artifacts': self.artifacts}]
        prefix = BASE + '/attempts/'
        suffix = '/jobs?per_page=100'
        if collection == 'jobs' and endpoint.startswith(prefix) and endpoint.endswith(suffix):
            return [{'jobs': self.jobs[int(endpoint.removeprefix(prefix).removesuffix(suffix))]}]
        raise AssertionError(endpoint)


class NativeResumeOrigin(unittest.TestCase):
    def setUp(self):
        self.api = Metadata()

    def inspect(self, **options):
        defaults = {'profile': PROFILE, 'source': SOURCE, 'run_id': RUN, 'view_attempt': 2,
                    'root_attempt': 1, 'seal_attempt': 1, 'vm_attempt': 1, 'operation': self.api}
        return origin.inspect_origin(**(defaults | options))

    def test_copied_jobs_resolve_only_to_the_original_attempt_and_artifacts(self):
        result = self.inspect()
        self.assertEqual(result['viewAttempt'], 2)
        self.assertFalse(result['authorizesReuse'])
        self.assertFalse(result['authorizesPublication'])
        for offset, role in enumerate(origin.ROLES):
            self.assertEqual(result['origins'][role]['attempt'], 1)
            self.assertEqual(result['origins'][role]['jobId'], 101 + offset)
            self.assertEqual(result['origins'][role]['artifact']['id'], 200 + offset)
        self.assertEqual(len(self.api.reads), 5)

    def test_original_seal_can_be_observed_independently_of_vm(self):
        self.api.jobs[1].remove(self.api.find('vm', 1))
        self.api.jobs[2].remove(self.api.find('vm', 2))
        result = self.inspect(vm_attempt=None)
        self.assertEqual(set(result['origins']), {'root', 'seal'})

    def test_later_vm_attempt_can_consume_the_original_root_and_seal(self):
        self.api.jobs[2].remove(self.api.find('vm', 2))
        self.api.produce('vm', 2, 48)
        result = self.inspect(vm_attempt=2)
        self.assertEqual(result['origins']['vm']['attempt'], 2)
        self.assertEqual(result['origins']['seal']['attempt'], 1)
        self.assertEqual(result['origins']['vm']['artifact']['name'], f'native-production-evidence-{PROFILE}-{RUN}-2')

    def test_copied_job_is_not_a_new_original_execution(self):
        with self.assertRaisesRegex(ValueError, 'named original attempt'):
            self.inspect(root_attempt=2, seal_attempt=2, vm_attempt=2)

    def test_copied_job_must_preserve_the_exact_execution(self):
        self.api.find('seal', 2)['steps'][0]['started_at'] = when(11)
        with self.assertRaisesRegex(ValueError, 'replaced or differs'):
            self.inspect()

    def test_unrelated_workflow_or_fork_cannot_authorize_the_same_job_name(self):
        for fields in ({'path': '.github/workflows/native-production-validation.yml'},
                       {'workflow_id': 217}, {'event': 'pull_request'}, {'head_branch': 'topic'},
                       {'head_repository': {'id': 44, 'full_name': origin.REPOSITORY}}, {'head_sha': 'd' * 40}):
            with self.subTest(fields=fields):
                self.api = Metadata()
                self.api.attempts[1].update(fields)
                with self.assertRaisesRegex(ValueError, 'protected Build Finite attempt'):
                    self.inspect()

    def test_failed_original_qualification_cannot_supply_vm_evidence(self):
        self.api.find('vm', 1)['steps'][0]['conclusion'] = 'failure'
        with self.assertRaisesRegex(ValueError, 'requires one successful step'):
            self.inspect()

    def test_rejects_mutable_wrong_or_unbound_artifact_inventory(self):
        changes = ({'expired': True}, {'digest': 'latest'}, {'size_in_bytes': origin.MAX_ARCHIVE + 1},
                   {'created_at': when(10)}, {'workflow_run': None})
        for fields in changes:
            with self.subTest(fields=fields):
                self.api = Metadata()
                self.api.artifacts[1].update(fields)
                with self.assertRaisesRegex(ValueError, 'successful upload binding'):
                    self.inspect()
        self.api = Metadata()
        self.api.artifacts.append({**self.api.artifacts[1], 'id': 501})
        with self.assertRaisesRegex(ValueError, 'one exact Native seal artifact'):
            self.inspect()


if __name__ == '__main__':
    unittest.main()
