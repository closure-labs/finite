"""Read-only publisher correlation. Identity metadata conveys no approval authority."""
from datetime import datetime
import json
import re
import subprocess
import tempfile
import time
import zipfile

import archive_read
from release_readiness import CHANNELS, PREFIX, REPOSITORY
from release_versions import prerelease
from security_decisions import canonical_hash

IDENTITY_LIMIT = 64 * 1024
PUBLICATION_JOBS = ('Publish release / prepare', 'Publish release / sign', 'Publish release / publish')


def github_time(value):
    if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', value):
        return datetime.fromisoformat(value)
    raise ValueError('Missing or invalid GitHub timestamp')


def finished_before(run, merged_at):
    try:
        return run.get('status') == 'completed' and github_time(run.get('updated_at')) < github_time(merged_at)
    except ValueError:
        return False


def verified_phases(run, jobs, conclusion):
    phases = [job for job in jobs if job.get('name') in PUBLICATION_JOBS]
    return (run.get('status') == 'completed' and sorted(job['name'] for job in phases) == sorted(PUBLICATION_JOBS)
            and all(job.get('run_id') == run['id'] and job.get('run_attempt') == run['run_attempt']
                    and job.get('head_sha') == run['head_sha'] and job.get('status') == 'completed'
                    and job.get('conclusion') == conclusion for job in phases))


def publisher_inventory(response, field):
    items = response.get(field) if isinstance(response, dict) else None
    if (not isinstance(items, list) or type(response.get('total_count')) is not int
            or response['total_count'] != len(items) or len(items) > 100):
        raise ValueError(f'Publisher {field} inventory is incomplete')
    return items


def correlation_identity(artifacts, run, api):
    prefix = f'release-execution-identity-{run["id"]}-'
    current = [item for item in artifacts if item.get('name') == prefix + str(run['run_attempt'])]
    if current:
        if len(current) != 1:
            raise ValueError('Ambiguous current publisher identity')
        return current[0], run
    earlier = []
    for item in artifacts:
        match = re.fullmatch(re.escape(prefix) + r'([1-9][0-9]*)', item.get('name', ''))
        if match and int(match[1]) < run['run_attempt']:
            earlier.append((int(match[1]), item))
    if not earlier:
        raise ValueError('Missing identity; inspect this legacy or starting publisher run')
    attempt = max(value[0] for value in earlier)
    matches = [item for number, item in earlier if number == attempt]
    if len(matches) != 1:
        raise ValueError('Ambiguous earlier publisher identity')
    producer = api(PREFIX + f'/actions/runs/{run["id"]}/attempts/{attempt}')
    expected = {'id': run['id'], 'run_attempt': attempt, 'head_sha': run['head_sha'],
                'head_branch': 'main', 'path': run['path'], 'event': run['event'], 'status': 'completed'}
    if (not isinstance(producer, dict) or any(producer.get(k) != v for k, v in expected.items())
            or producer.get('head_repository', {}).get('full_name') != REPOSITORY):
        raise ValueError('Earlier identity differs from its native producing attempt')
    preparations = []
    for number in (run['run_attempt'], attempt):
        jobs = api(PREFIX + f'/actions/runs/{run["id"]}/attempts/{number}/jobs?per_page=100')
        name = 'Publish release / prepare' if run['path'] == '.github/workflows/build.yml' else 'prepare'
        prepared = [job for job in publisher_inventory(jobs, 'jobs') if job.get('name') == name]
        if (len(prepared) != 1 or prepared[0].get('status') != 'completed'
                or prepared[0].get('conclusion') != 'success'):
            raise ValueError('Earlier identity requires reused successful native preparation')
        times = tuple(prepared[0].get(field) for field in ('started_at', 'completed_at'))
        if (any(not isinstance(value, str) or not value.endswith('Z') for value in times)
                or datetime.fromisoformat(times[0]) >= datetime.fromisoformat(times[1])):
            raise ValueError('Native preparation timestamps are missing or invalid')
        preparations.append(times)
    if preparations[0] != preparations[1]:
        raise ValueError('Current attempt did not reuse the identity-producing preparation')
    return matches[0], producer


def read_identity(artifact, run):
    binding = artifact.get('workflow_run', {})
    if (artifact.get('name') != f'release-execution-identity-{run["id"]}-{run["run_attempt"]}'
            or artifact.get('expired') is not False
            or type(artifact.get('id')) is not int or artifact['id'] <= 0
            or binding.get('id') != run['id'] or binding.get('head_sha') != run['head_sha']
            or type(artifact.get('size_in_bytes')) is not int
            or not 0 < artifact['size_in_bytes'] <= 128 * 1024
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', artifact.get('digest', ''))):
        raise ValueError('Publisher identity lacks native artifact binding')
    with tempfile.TemporaryFile() as archive:
        subprocess.run(['gh', 'api', PREFIX + f'/actions/artifacts/{artifact["id"]}/zip'],
                       stdout=archive, stderr=subprocess.PIPE, check=True, timeout=30,
                       preexec_fn=lambda: archive_read.resource.setrlimit(archive_read.resource.RLIMIT_FSIZE,
                           (artifact['size_in_bytes'], artifact['size_in_bytes'])))
        archive_read.authenticate(archive, artifact)
        with zipfile.ZipFile(archive) as zipped:
            entries = list(archive_read.members(zipped))
            if (len(entries) != 1 or entries[0][0] != 'release-execution-identity.json'
                    or not 0 < entries[0][1].file_size <= IDENTITY_LIMIT):
                raise ValueError('Publisher identity JSON exceeds bounds or has unexpected members')
            return json.loads(b''.join(archive_read.chunks(zipped, entries[0][1])))


def publication_state(proposal, api):
    """Check public products independently of discovery metadata and job success."""
    identity = canonical_hash(proposal['payload'])
    published_at = {}
    for channel in CHANNELS:
        entry = proposal['payload']['channels'][channel]
        release = api(PREFIX + '/releases/tags/' + entry['tag'], missing=True)
        if release is None or release.get('draft') is not False:
            continue
        assets = release.get('assets', [])
        hashes = {item['name']: item.get('digest') for item in assets if item.get('state') == 'uploaded'}
        if (release.get('tag_name') != entry['tag']
                or release.get('prerelease') is not prerelease(proposal['payload']['version'])
                or (release.get('body') or '').count('<!-- finite-release-set:' + identity + ' -->') != 1
                or len({item['name'] for item in assets}) != len(assets)
                or any(hashes.get(name) != 'sha256:' + digest for name, digest in entry['assets'].items())
                or any(not re.fullmatch(r'sha256:[0-9a-f]{64}', hashes.get(name) or '')
                       for name in ('SHA256SUMS', 'SHA256SUMS.bundle.json'))):
            raise ValueError('Published products do not match the recorded payload; inspect immutable assets')
        reference = api(PREFIX + '/git/ref/tags/' + entry['tag'], missing=True)
        obj = reference.get('object', {}) if reference else {}
        for _ in range(5):
            if obj.get('type') != 'tag':
                break
            obj = api(PREFIX + '/git/tags/' + obj['sha'])['object']
        if obj.get('type') != 'commit' or obj.get('sha') != proposal['payload']['sourceRevision']:
            raise ValueError('Published source tag differs from recorded payload')
        published_at[channel] = release.get('published_at')
    state = 'published' if len(published_at) == len(CHANNELS) else 'partial' if published_at else None
    return state, published_at


def release_lead_time(revision, published_at, api):
    """Measure elapsed time only for a uniquely matched merged source PR."""
    try:
        published = [datetime.strptime(published_at[channel], '%Y-%m-%dT%H:%M:%SZ') for channel in CHANNELS]
        # Two rows suffice to detect ambiguity. This optional read has its own time budget.
        pulls = api(PREFIX + f'/commits/{revision}/pulls?per_page=2', deadline=time.monotonic() + 5)
        if not isinstance(pulls, list) or len(pulls) != 1:
            return None
        pull = pulls[0]
        if (pull['merge_commit_sha'] != revision or pull['state'] != 'closed'
                or pull['base']['ref'] != 'main' or pull['base']['repo']['full_name'] != REPOSITORY
                or type(pull['number']) is not int or pull['number'] <= 0):
            return None
        opened = datetime.strptime(pull['created_at'], '%Y-%m-%dT%H:%M:%SZ')
        merged = datetime.strptime(pull['merged_at'], '%Y-%m-%dT%H:%M:%SZ')
        if not opened <= merged <= min(published):
            return None
        end = max(published)
        return {'pullRequest': pull['number'], 'sourceRevision': revision, 'openedAt': pull['created_at'],
                'mergedAt': pull['merged_at'], 'publishedAt': end.strftime('%Y-%m-%dT%H:%M:%SZ'),
                'openToPublishSeconds': int((end - opened).total_seconds()),
                'mergeToPublishSeconds': int((end - merged).total_seconds())}
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, subprocess.SubprocessError):
        return None


def decision_merge_run(proposal_hash, api):
    """Locate the one push that merged this proposal, without paging through older builds."""
    branch = 'automation/decision-' + proposal_hash
    pulls = api(PREFIX + f'/pulls?state=closed&head=closure-labs:{branch}&base=main&per_page=2')
    if not isinstance(pulls, list) or len(pulls) != 1 or not isinstance(pulls[0], dict):
        raise ValueError('Missing or ambiguous merged release proposal')
    pull = pulls[0]
    merge = pull.get('merge_commit_sha')
    if (pull.get('state') != 'closed' or not isinstance(pull.get('merged_at'), str) or not pull['merged_at']
            or not isinstance(merge, str) or not re.fullmatch('[0-9a-f]{40}', merge)
            or any(pull.get(side, {}).get('ref') != ref
                   or (pull.get(side, {}).get('repo') or {}).get('full_name') != REPOSITORY
                   for side, ref in (('head', branch), ('base', 'main')))):
        raise ValueError('Release proposal does not identify a protected main merge')
    result = api(PREFIX + f'/actions/workflows/build.yml/runs?branch=main&event=push&head_sha={merge}&per_page=2')
    runs = publisher_inventory(result, 'workflow_runs')
    if len(runs) != 1 or not isinstance(runs[0], dict):
        raise ValueError('Missing or ambiguous release proposal push')
    run = runs[0]
    if (run.get('workflow_id') != 309269603 or run.get('path') != '.github/workflows/build.yml'
            or run.get('head_sha') != merge or run.get('head_branch') != 'main' or run.get('event') != 'push'
            or any(run.get(side, {}).get('full_name') != REPOSITORY for side in ('repository', 'head_repository'))
            or any(type(run.get(key)) is not int or run[key] <= 0 for key in ('id', 'run_attempt'))):
        raise ValueError('Publisher push differs from the merged release proposal')
    github_time(pull['merged_at'])
    return run, pull['merged_at']


def publisher_jobs(run, api):
    jobs = api(PREFIX + f'/actions/runs/{run["id"]}/attempts/{run["run_attempt"]}/jobs?per_page=100')
    return publisher_inventory(jobs, 'jobs')


def historical_publisher(expected, api, identity_reader):
    """Recover legacy merge publications or a subsequent explicit pair dispatch."""
    merge, merged_at = decision_merge_run(expected['proposalHash'], api)
    phases = publisher_jobs(merge, api)
    if not verified_phases(merge, phases, 'skipped'):
        attempt = matched_attempt(publisher_artifacts(merge, api), merge, expected, api, identity_reader)
        if attempt is None:
            raise ValueError('Publisher identity refers to another proposal')
        return merge, attempt, phases
    if merge.get('conclusion') != 'success':
        raise ValueError('Unsuccessful decision merge cannot establish a manual publication')
    result = api(PREFIX + '/actions/workflows/build.yml/runs?branch=main&event=workflow_dispatch'
                 + f'&created=%3E%3D{merged_at}&per_page=100')
    pairs = []
    for run in publisher_inventory(result, 'workflow_runs'):
        if (not isinstance(run, dict) or run.get('event') != 'workflow_dispatch'
                or run.get('workflow_id') != 309269603 or run.get('path') != '.github/workflows/build.yml'
                or run.get('head_branch') != 'main' or not re.fullmatch('[0-9a-f]{40}', run.get('head_sha') or '')
                or any((run.get(side) or {}).get('full_name') != REPOSITORY for side in ('repository', 'head_repository'))
                or any(type(run.get(key)) is not int or run[key] <= 0 for key in ('id', 'run_attempt'))
                or github_time(run.get('created_at')) < github_time(merged_at)):
            raise ValueError('Invalid protected manual dispatch inventory')
        if run.get('display_title') == 'Build Finite [target:finite-vintage-pair]':
            pairs.append(run)
    if len(pairs) > 10 or len({run['id'] for run in pairs}) != len(pairs):
        raise ValueError('Too many or duplicate historical pair dispatches')
    for run in sorted(pairs, key=lambda item: item['id'], reverse=True):
        phases = publisher_jobs(run, api)
        if verified_phases(run, phases, 'skipped'):
            continue  # A paired image build also uses this dispatch title.
        attempt = matched_attempt(publisher_artifacts(run, api), run, expected, api, identity_reader)
        if attempt is not None:
            return run, attempt, phases
    raise ValueError('No authenticated manual publisher for this decision')


def publisher_artifacts(run, api):
    inventory = api(PREFIX + f'/actions/runs/{run["id"]}/artifacts?per_page=100')
    return publisher_inventory(inventory, 'artifacts')


def matched_attempt(artifacts, run, expected, api, identity_reader):
    artifact, producer = correlation_identity(artifacts, run, api)
    identity = identity_reader(artifact, producer)
    if (not isinstance(identity, dict) or any(identity.get(k) != v for k, v in {
            'schema': 1, 'repository': REPOSITORY, 'workflow': 'publish-release-set.yml',
            'runId': run['id'], 'runAttempt': producer['run_attempt'], 'headSha': run['head_sha']}.items())):
        raise ValueError('Publisher identity differs from its native run')
    if identity.get('proposalHash') != expected['proposalHash']:
        return None
    if any(identity.get(k) != v for k, v in expected.items()):
        raise ValueError('Publisher identity differs from merged decision')
    return producer['run_attempt']


def inspect_publisher(proposal, api, identity_reader=read_identity, *, routed_runs=(), history_limited=False,
                      skipped_merges=()):
    proposal_hash = canonical_hash(proposal)
    expected = {'schema': 1, 'proposalHash': proposal_hash, 'payloadDigest': canonical_hash(proposal['payload']),
                'version': proposal['payload']['version'], 'repository': REPOSITORY,
                'workflow': 'publish-release-set.yml'}
    # Stable native ID for the retired direct publisher, including run 47222826239.
    legacy = api(PREFIX + '/actions/workflows/389737679/runs?branch=main&per_page=100', missing=True)
    runs = [] if legacy is None else legacy['workflow_runs']
    if not isinstance(runs, list) or len(runs) >= 100:
        raise ValueError('Publisher run inventory is incomplete')
    candidates, unknown, unresolved = [], [], []
    for run in [*runs, *routed_runs]:
        if (run.get('path') not in ('.github/workflows/build.yml', '.github/workflows/publish-release-set.yml')
                or run.get('head_branch') != 'main'
                or run.get('head_repository', {}).get('full_name') != REPOSITORY
                or run.get('event') not in ('push', 'workflow_dispatch')
                or type(run.get('id')) is not int or type(run.get('run_attempt')) is not int
                or not re.fullmatch('[0-9a-f]{40}', run.get('head_sha', ''))):
            continue
        artifacts = publisher_artifacts(run, api)
        link = f'https://github.com/{REPOSITORY}/actions/runs/{run["id"]}/attempts/{run["run_attempt"]}'
        try:
            attempt = matched_attempt(artifacts, run, expected, api, identity_reader)
        except (ValueError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
            unresolved.append(run)
            unknown.append({'runUrl': link, 'reason': str(error) + '; inspect identity and native producer.'})
            continue
        if attempt is not None:
            candidates.append((run, link, attempt))
    public, published_at = publication_state(proposal, api)
    # Source checks can displace the publisher from the bounded build history.
    # Never replace an observed routed execution with an older successful one.
    historical = history_limited and not routed_runs and not candidates and public == 'published'
    if historical:
        try:
            run, attempt, phases = historical_publisher(expected, api, identity_reader)
        except (ValueError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
            return {'state': 'unknown', 'reason': 'Cannot verify historical publisher: ' + str(error)}
        link = f'https://github.com/{REPOSITORY}/actions/runs/{run["id"]}/attempts/{run["run_attempt"]}'
        candidates.append((run, link, attempt))
    if not candidates:
        if not public and skipped_merges:
            merge, merged_at = decision_merge_run(proposal_hash, api)
            # An older publisher may have no identity. Never disregard an
            # unresolved attempt that could postdate the approved decision.
            if ((merge['id'], merge['run_attempt'], merge['head_sha']) in skipped_merges
                    and all(finished_before(run, merged_at) for run in unresolved)):
                return {'state': 'awaiting_dispatch', 'proposalHash': proposal_hash,
                        'reason': 'The merged Vintage pair requires manual publication with its proposal hash.'}
        if unknown:
            return {'state': 'unknown', **unknown[0], 'uncorrelatedRuns': unknown}
        if public == 'partial':
            return {'state': 'partial', 'reason': 'One channel is public without a correlated publisher. Inspect recovery.'}
        if public == 'published':
            return {'state': 'unknown', 'reason': 'Public products lack an authenticated publisher identity.'}
        return {'state': 'not_started', 'reason': 'No correlated publisher run; inspect the merged release decision.'}
    run, link, identity_attempt = max(candidates, key=lambda value: (value[0]['id'], value[0]['run_attempt']))
    if not historical:
        phases = publisher_jobs(run, api)
    if run['path'] == '.github/workflows/build.yml':
        phases = [job for job in phases if job.get('name') in PUBLICATION_JOBS]
        if historical and not verified_phases(run, phases, 'success'):
            return {'state': 'unknown', 'runUrl': link, 'reason': 'Incomplete or unsuccessful historical publisher phases'}
    failed = [job for job in phases if job.get('conclusion') in ('failure', 'cancelled', 'timed_out', 'action_required', 'startup_failure')]
    phase = None
    if failed:
        job = failed[0]
        steps = [step['name'] for step in job.get('steps', []) if step.get('conclusion') == 'failure']
        phase = job['name'] + (' / ' + steps[0] if steps else '')
    status = run.get('status')
    if public == 'partial':
        state, reason = 'partial', 'One channel is published; inspect and resume the original approved execution.'
    elif (status == 'completed' and run.get('conclusion') != 'success'
          and (run['path'] != '.github/workflows/build.yml' or failed)):
        state, reason = 'failed', 'Publisher failed; inspect the failing phase before explicit recovery.'
    elif public == 'published':
        state, reason = 'published', 'Both matching release inventories are public.'
    elif status == 'completed':
        state, reason = 'unknown', 'Publisher reported success without both matching public channels; inspect publication.'
    elif status in ('waiting', 'pending'):
        pending = api(PREFIX + f'/actions/runs/{run["id"]}/pending_deployments')
        if any(item.get('environment', {}).get('name') == 'release' for item in pending):
            state, reason, phase = 'waiting_approval', 'Publisher awaits native release environment approval.', 'sign'
        else:
            state, reason = 'queued', 'Publisher is waiting to start its next job.'
    elif status in ('queued', 'requested'):
        state, reason = 'queued', 'Publisher is queued.'
    elif status == 'in_progress':
        state, reason = 'running', 'Publisher is running.'
    else:
        state, reason = 'unknown', 'Unrecognized publisher status; inspect the native run.'
    report = {'state': state, 'reason': reason, 'runUrl': link, 'phase': phase,
              'proposalHash': proposal_hash, 'identityRunAttempt': identity_attempt, 'uncorrelatedRuns': unknown}
    if state == 'published':
        timing = release_lead_time(proposal['payload']['sourceRevision'], published_at, api)
        if timing:
            report['leadTime'] = timing
    return report
