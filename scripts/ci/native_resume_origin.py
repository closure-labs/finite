#!/usr/bin/env python3
"""Authenticate Native producer metadata without admitting reuse or publication."""
import argparse
from datetime import datetime
import json
import re
import sys

from github_api import metadata_operation


REPOSITORY = 'closure-labs/finite'
# Match the server's resource IDs as well as human-readable names and paths.
REPOSITORY_ID = 1293375784
WORKFLOW = '.github/workflows/build.yml'
WORKFLOW_ID = 309269603
PROFILES = ('finite-native', 'finite-native-dev')
EVENTS = ('push', 'schedule', 'workflow_dispatch')
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
ROLES = {
    'root': ('Native production / root / build', 'root-image',
             ('Prepare candidate publication', 'Build with BlueBuild', 'Verify assembled image', 'Save build evidence')),
    'seal': ('Native production / Seal the exact native root in the protected environment', 'image',
             ('Bind unsigned native root', 'Seal native archive with scoped production key',
              'Upload verified sealed candidate without signing credentials', 'Verify assembled native image',
              'Bind sealed image evidence', 'Save sealed build evidence')),
    'vm': ('Native production / Verify exact production image and boot its ISO', 'native-production-evidence',
           ('Independently verify the same-run seal and qualify its exact ISO', 'Retain production candidate and VM evidence')),
}
STEP_IDENTITY = ('number', 'name', 'status', 'conclusion', 'started_at', 'completed_at')
MAX_ARCHIVE = 64 * 1024**2


def positive_id(value):
    return type(value) is int and 0 < value < 10**20


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', value):
        raise ValueError('Missing exact GitHub Actions timestamp')
    return datetime.fromisoformat(value)


def trusted_attempt(run, run_id, attempt, source):
    expected = {'id': run_id, 'run_attempt': attempt, 'workflow_id': WORKFLOW_ID, 'path': WORKFLOW,
                'head_branch': 'main', 'head_sha': source, 'status': 'completed'}
    if (not isinstance(run, dict) or any(run.get(key) != value for key, value in expected.items())
            or not positive_id(run.get('id')) or not positive_id(run.get('run_attempt'))
            or run.get('event') not in EVENTS or run.get('conclusion') not in ('success', 'failure', 'cancelled')
            or any(not isinstance(repo, dict) or repo.get('id') != REPOSITORY_ID or repo.get('full_name') != REPOSITORY
                   for repo in (run.get('repository'), run.get('head_repository')))):
        raise ValueError('Native origin requires a completed protected Build Finite attempt')
    started, completed = (timestamp(run.get(key)) for key in ('run_started_at', 'updated_at'))
    if completed < started:
        raise ValueError('Native origin attempt has an invalid time window')
    return started, completed


def job_evidence(jobs, role, run_id, attempt, source):
    name, _, required_steps = ROLES[role]
    matches = [job for job in jobs if job.get('name') == name]
    if len(matches) != 1:
        raise ValueError(f'Expected one exact Native {role} job')
    job = matches[0]
    if (not positive_id(job.get('id')) or job.get('run_id') != run_id or job.get('run_attempt') != attempt
            or job.get('head_sha') != source or job.get('status') != 'completed' or job.get('conclusion') != 'success'
            or not isinstance(job.get('steps'), list) or not 0 < len(job['steps']) <= 100):
        raise ValueError(f'Native {role} job did not succeed at the selected run, source and attempt')
    started, completed = (timestamp(job.get(key)) for key in ('started_at', 'completed_at'))
    previous_number, previous_end = 0, started
    for step in required_steps:
        selected = [item for item in job['steps'] if item.get('name') == step]
        if len(selected) != 1 or selected[0].get('status') != 'completed' or selected[0].get('conclusion') != 'success':
            raise ValueError(f'Native {role} requires one successful step: {step}')
        item = selected[0]
        start, end = (timestamp(item.get(key)) for key in ('started_at', 'completed_at'))
        number = item.get('number')
        if not positive_id(number) or number <= previous_number or not previous_end <= start <= end <= completed:
            raise ValueError(f'Native {role} has out-of-order execution evidence')
        previous_number, previous_end = number, end
    return {'id': job['id'], 'started': started, 'completed': completed, 'upload': (start, end),
            'execution': (started, completed, tuple(tuple(step.get(key) for key in STEP_IDENTITY) for step in job['steps']))}


def exact_artifact(artifacts, role, profile, run_id, attempt, source, window):
    _, prefix, _ = ROLES[role]
    name = f'{prefix}-{profile}-{run_id}-{attempt}'
    matching = [artifact for artifact in artifacts if artifact.get('name') == name]
    if len(matching) != 1:
        raise ValueError(f'Expected one exact Native {role} artifact')
    artifact = matching[0]
    binding = {'id': run_id, 'head_sha': source, 'head_branch': 'main',
               'repository_id': REPOSITORY_ID, 'head_repository_id': REPOSITORY_ID}
    observed = artifact.get('workflow_run')
    if (artifact.get('expired') is not False or not positive_id(artifact.get('id'))
            or not DIGEST.fullmatch(artifact.get('digest') or '')
            or type(artifact.get('size_in_bytes')) is not int or not 0 < artifact['size_in_bytes'] <= MAX_ARCHIVE
            or not isinstance(observed, dict) or any(observed.get(key) != value for key, value in binding.items())
            or not window[0] <= timestamp(artifact.get('created_at')) <= window[1]):
        raise ValueError(f'Native {role} artifact lacks its original successful upload binding')
    return {key: artifact[key] for key in ('id', 'name', 'digest', 'size_in_bytes')}


def inspect_origin(profile, source, run_id, view_attempt, root_attempt, seal_attempt, vm_attempt=None, *, operation=None):
    """Resolve exact historical artifacts using bounded metadata reads only."""
    selected = {'root': root_attempt, 'seal': seal_attempt}
    if vm_attempt is not None:
        selected['vm'] = vm_attempt
    attempts = [*selected.values(), view_attempt]
    if (profile not in PROFILES or not SHA.fullmatch(source or '') or not positive_id(run_id)
            or not all(positive_id(value) for value in attempts) or attempts != sorted(attempts)):
        raise ValueError('Specify an exact Native profile, source, run and ordered original attempts')
    if operation is None:
        with metadata_operation(total=90, max_reads=20) as bounded:
            return inspect_origin(profile, source, run_id, view_attempt, root_attempt, seal_attempt,
                                  vm_attempt, operation=bounded)

    base = f'repos/{REPOSITORY}/actions/runs/{run_id}'
    windows, jobs = {}, {}
    for attempt in sorted(set(attempts)):
        url = f'{base}/attempts/{attempt}'
        windows[attempt] = trusted_attempt(operation.read(url), run_id, attempt, source)
        jobs[attempt] = [item for page in operation.pages(url + '/jobs?per_page=100', 'jobs', max_pages=2)
                         for item in page['jobs']]

    artifacts = [item for page in operation.pages(base + '/artifacts?per_page=100', 'artifacts', max_pages=2)
                 for item in page['artifacts']]
    origins = {}
    previous_end = None
    for role, attempt in selected.items():
        original = job_evidence(jobs[attempt], role, run_id, attempt, source)
        started, completed = windows[attempt]
        if (not started <= original['started'] <= original['completed'] <= completed
                or (previous_end and original['started'] < previous_end)):
            raise ValueError(f'Native {role} did not execute in its named original attempt and dependency order')
        previous_end = original['completed']
        # GitHub copies successful jobs under new IDs. Each later consuming
        # attempt and the requested view must preserve the same execution.
        for later in sorted({value for value in attempts if value > attempt}):
            projection = job_evidence(jobs[later], role, run_id, later, source)
            if projection['execution'] != original['execution']:
                raise ValueError(f'Native {role} was replaced or differs in attempt {later}')
        origins[role] = {'attempt': attempt, 'jobId': original['id'],
                         'artifact': exact_artifact(artifacts, role, profile, run_id, attempt, source, original['upload'])}
    return {'schema': 1, 'repository': REPOSITORY, 'workflow': WORKFLOW, 'profile': profile,
            'sourceRevision': source, 'runId': run_id, 'viewAttempt': view_attempt, 'origins': origins,
            'authorizesReuse': False, 'authorizesPublication': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=PROFILES, required=True)
    parser.add_argument('--source', required=True)
    for argument in ('run-id', 'view-attempt', 'root-attempt', 'seal-attempt', 'vm-attempt'):
        parser.add_argument('--' + argument, type=int, required=argument != 'vm-attempt')
    try:
        print(json.dumps(inspect_origin(**vars(parser.parse_args())), indent=2))
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as error:
        sys.exit(f'Native producer inspection failed: {error}')


if __name__ == '__main__':
    main()
