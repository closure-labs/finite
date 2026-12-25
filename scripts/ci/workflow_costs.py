"""Read-only native workflow measurements. Reports never grant release authority."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import math
import os
import re
import statistics
import subprocess
from threading import Lock
from zipfile import BadZipFile

from github_api import GitHubReadError, get_json

REPOSITORY = 'closure-labs/finite'
QUALIFICATION = '.github/workflows/dakota-pilot.yml'
ORIGIN = '.github/workflows/dakota-native-origin.yml'
ISO = '.github/workflows/dakota-iso-reconciliation.yml'
DELIVERY = '.github/workflows/finite-delivery.yml'
READY = '.github/workflows/dakota-ready.yml'
# GitHub returns display names, including matrix substitutions. Bind each to
# its own workflow so a generic job called "activate" cannot imply a release.
DAKOTA_ROLES = {
    QUALIFICATION: {
        'Prepare shared Nix validation inputs': 'qualification-prepare',
        **{f'Qualify stock Dakota with {p} Nix': f'stock-{p}' for p in ('community', 'determinate')},
        **{f'Qualify the Foundation UKI with {p} Nix': f'uki-{p}' for p in ('community', 'determinate')},
        'Package the qualified Nix providers': 'qualification-package',
    },
    READY: {'verify': 'verify-candidate', 'ready': 'request-review', 'queue': 'enqueue'},
    DELIVERY: {'start': 'delivery-dispatch', 'signoff': 'hardware-signoff'},
    ORIGIN: {
        'Verify protected merge, four provider receipts and ISO digest': 'verify-qualification',
        'Rebuild, sign and promote the exact qualified native manifest': 'sign-origin',
        'deliver': 'dispatch-iso',
    },
    ISO: {
        'Publish the exact qualified Dakota ISO': 'publish-iso',
        'inspect': 'inspect-iso',
        'activate': 'activate-stable',
        'Open the exact cutover RC hardware issue': 'request-hardware',
        'Request withdrawal of one exact published ISO': 'propose-withdrawal',
        'Withdraw the approved exact Finite release': 'withdraw',
    },
    '.github/workflows/dakota-published-audit.yml': {'audit': 'audit-publication'},
}
PROFILES = ('finite', 'finite-dev', 'finite-native', 'finite-native-dev')
NATIVE_WORKFLOWS = ('.github/workflows/build.yml', '.github/workflows/native-production-validation.yml')
NATIVE_PREFIX = 'Native production / '
NATIVE_ROLES = {
    'root': 'build',
    'Seal the exact native root in the protected environment': 'boot-signing',
    'Verify exact production image and boot its ISO': 'qualification',
    'Scan the exact sealed native stable image': 'security',
    'Scan the exact sealed native developer image': 'security',
    'attest': 'attest',
    'Sign the qualified native stable digest for bootc': 'sign',
    'Sign the qualified native developer digest for bootc': 'sign',
    'Publish the verified native stable update channel': 'promote',
    'Publish the verified native developer update channel': 'promote',
}
OBSERVATION_ENDPOINT = '2026-10-30T05:01:17Z'
RUN_SEARCH_LIMIT = 1000
RUN_SEARCH_WINDOWS_PER_DAY = 64
# Leave headroom in the audit App's hourly allowance for retries and other readers.
METADATA_READ_LIMIT = 4000
RECEIPT_ARCHIVE_LIMIT = 40
# Above the retained 159-run census: unrelated callbacks must not consume a
# smaller metadata cap before its older production run. Still bound the search
# independently of archives; do not hard-code a fragile producer allowlist.
RECEIPT_INVENTORY_LIMIT = 256


class ReceiptInventoryBudgetReached(Exception):
    """Stop receipt-only metadata reads without losing native job accounting."""


class MetadataExhausted(Exception):
    """The observer cannot read any more run or job metadata."""


class CappedRunSearch(Exception):
    """The first page of a filtered run search reached GitHub's search cap."""

    def __init__(self, count, run_ids):
        super().__init__(count)
        self.count = count
        self.run_ids = run_ids


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Missing native timestamp')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Native timestamps require timezone')
    return parsed.astimezone(timezone.utc)


def seconds(start, end):
    value = (timestamp(end) - timestamp(start)).total_seconds()
    if value < 0:
        raise ValueError('Native timing is reversed')
    return value


def inventory(api, endpoint, key, limit=10000, *, split_run_search=False):
    items, total = [], None
    run_ids = set()
    for page in range(1, limit // 100 + 1):
        document = api(endpoint + ('&' if '?' in endpoint else '?') + f'per_page=100&page={page}')
        if not isinstance(document, dict):
            raise ValueError('Invalid native ' + key + ' inventory')
        count, values = document.get('total_count'), document.get(key)
        if type(count) is not int or not isinstance(values, list) or len(values) > 100 or count < 0:
            raise ValueError('Incomplete or oversized native ' + key + ' inventory')
        if total is not None and count != total:
            raise ValueError('Native inventory changed while collecting; repeat observation')
        if split_run_search:
            for run in values:
                run_id = run.get('id') if isinstance(run, dict) else None
                if type(run_id) is not int or run_id < 1 or run_id in run_ids:
                    raise ValueError('Invalid or duplicate native workflow run identity')
                timestamp(run.get('created_at'))
                run_ids.add(run_id)
            if count >= limit:
                if page == 1 and len(values) == 100:
                    raise CappedRunSearch(count, run_ids)
                raise ValueError('Incomplete or oversized native ' + key + ' inventory')
        if count > limit:
            raise ValueError('Incomplete or oversized native ' + key + ' inventory')
        total = count
        items.extend(values)
        if len(items) == total:
            return items
        if len(items) > total or len(values) < 100:
            break
    raise ValueError('Incomplete native ' + key + ' pagination')


def workflow_runs_in_window(api, start, end):
    """Partition only capped searches, keeping every complete native run."""
    remaining = RUN_SEARCH_WINDOWS_PER_DAY

    def search(left, right):
        nonlocal remaining
        if not remaining:
            raise ValueError('Workflow run search exhausted its daily partition budget')
        remaining -= 1
        query = left.strftime('%Y-%m-%dT%H:%M:%SZ') + '..' + right.strftime('%Y-%m-%dT%H:%M:%SZ')
        endpoint = f'repos/{REPOSITORY}/actions/runs?created={query}'
        try:
            rows = inventory(api, endpoint, 'workflow_runs', limit=RUN_SEARCH_LIMIT, split_run_search=True)
        except CappedRunSearch as cap:
            midpoint = (left + (right - left) / 2).replace(microsecond=0)
            if not left < midpoint < right:
                raise ValueError('Workflow run search reached the GitHub cap at timestamp resolution') from cap
            # GitHub's range ends are inclusive. Preserve the shared second
            # across searches, then deduplicate only that boundary.
            earlier, later = search(left, midpoint), search(midpoint, right)
            for run_id in earlier.keys() & later.keys():
                if any(timestamp(partition[run_id]['created_at']) != midpoint for partition in (earlier, later)):
                    raise ValueError('Workflow run appeared in both partitions outside their shared boundary') from cap
            combined = later | earlier
            if len(combined) < cap.count or not cap.run_ids <= combined.keys():
                raise ValueError('Workflow run partitions do not cover the capped search') from cap
            return combined
        return {row['id']: row for row in rows}

    return search(start.replace(microsecond=0), end.replace(microsecond=0)).values()


def category(run, jobs):
    if run['event'] == 'pull_request':
        return 'pull_request'
    if run['event'] == 'merge_group':
        return 'merge_queue'
    if any(step.get('name') == 'Validate and resume immutable candidate' and step.get('conclusion') == 'success'
           for job in jobs for step in job.get('steps', [])) or 'recovery' in run['path']:
        return 'recovery'
    if run['event'] == 'schedule':
        return 'scheduled'
    path = run['path']
    if path == '.github/workflows/build.yml':
        return 'review' if run['event'] == 'pull_request_review' else 'source'
    if path == QUALIFICATION:
        return 'qualification'
    if path == READY:
        return 'review'
    if path == DELIVERY:
        return 'delivery'
    if (path in (ORIGIN, ISO) and run.get('head_branch') == 'main'
            and (run.get('head_repository') or {}).get('full_name') == REPOSITORY):
        executed = {job['role'] for job in jobs if job['conclusion'] != 'skipped'}
        if executed & {'propose-withdrawal', 'withdraw'}:
            return 'withdrawal'
        if run['event'] == 'workflow_dispatch':
            if path == ORIGIN or executed & {'publish-iso', 'activate-stable'}:
                return 'publication'
            if executed & {'inspect-iso', 'request-hardware'}:
                return 'hardware'
    return 'other'


def profile(name):
    matches = [p for p in PROFILES if re.search(r'\(' + re.escape(p) + r'\)', name)]
    return matches[0] if len(matches) == 1 else 'shared_or_unknown'


def native_stage(name, workflow):
    if workflow not in NATIVE_WORKFLOWS:
        return None
    if workflow == NATIVE_WORKFLOWS[0] and not name.startswith(NATIVE_PREFIX):
        return None
    stage = name.removeprefix(NATIVE_PREFIX)
    return stage if stage in NATIVE_ROLES else None


def attribute_native_jobs(workflow, jobs):
    stages = [(job, native_stage(job['name'], workflow)) for job in jobs]
    lanes = set()
    for job, stage in stages:
        if stage is None or job['conclusion'] == 'skipped':
            continue
        if ' native stable ' in stage:
            job['profile'] = 'finite-native'
            lanes.add(job['profile'])
        elif ' native developer ' in stage:
            job['profile'] = 'finite-native-dev'
            lanes.add(job['profile'])
    if len(lanes) == 1:
        lane = lanes.pop()
        for job, stage in stages:
            if stage is not None and job['conclusion'] != 'skipped':
                job['profile'] = lane


def job_role(name, workflow=None):
    if workflow in DAKOTA_ROLES:
        return DAKOTA_ROLES[workflow].get(name, 'unknown')
    # Generic collector/discovery names need the native workflow binding.
    if workflow == '.github/workflows/build.yml' and name in ('Incoming secret scan', 'Incoming secret scan / Repository security audit'):
        return 'secret-scan'
    if workflow == '.github/workflows/decision-proposals.yml' and name == 'reconcile':
        return 'decision-reconciliation'
    if workflow == '.github/workflows/decision-authority.yml':
        if name == 'discover':
            return 'authority-discovery'
        if name == 'authority' or re.fullmatch(r'authority \([1-9][0-9]*, [a-f0-9]{40}, [a-f0-9]{40}\)', name):
            return 'maintainer-authority'
    if (workflow, name) in (('.github/workflows/decision-events.yml', 'collect'),
                            ('.github/workflows/build.yml', 'Review event')):
        return 'decision-event-collection'
    # Keep the native phase comparable on both sides of workflow consolidation.
    stage = native_stage(name, workflow)
    if stage is not None:
        return NATIVE_ROLES[stage]
    # Resolve exact native display names before reusable job suffixes.
    source_roles = {'Nix and runtime contracts': 'checks', 'Documentation checks': 'docs',
                    'Select checks': 'selection', 'CI gate': 'gate',
                    'Stage shared image payload': 'payload'}
    if name in source_roles:
        return source_roles[name]
    if re.fullmatch(r'Publish \([a-z0-9-]+\) / build / seal / seal', name):
        return 'boot-signing'
    for role in ('fresh', 'upgrade'):
        if f'phase ({role})' in name:
            return 'qualification-' + role
    # Historical monolithic qualification is distinct from today's VM phases.
    if re.fullmatch(r'Publish \([a-z0-9-]+\) / qualification / qualify', name):
        return 'qualification'
    for role in ('build', 'security', 'attest', 'sign', 'promote', 'aggregate', 'prepare', 'checks', 'docs', 'gate'):
        if re.search(r'(?:^| / )' + role + r'$', name, re.I):
            return role
    return 'unknown'


def execution_key(job):
    """Exact completed runner execution, independent of copied check-run IDs."""
    if (job.get('status') != 'completed' or type(job.get('runner_id')) is not int
            or job['runner_id'] <= 0 or not job.get('runner_name')
            or not job.get('started_at') or not job.get('completed_at')):
        return None
    try:
        if seconds(job['started_at'], job['completed_at']) <= 0:
            return None
    except ValueError:
        return None
    return (job['run_id'], job['head_sha'], job['name'], job['runner_id'], job['runner_name'],
            job['started_at'], job['completed_at'], job.get('conclusion'),
            json.dumps(job.get('steps', []), sort_keys=True, allow_nan=False))


def observe(run, api, now):
    if (type(run.get('id')) is not int or type(run.get('run_attempt')) is not int
            or not 1 <= run['run_attempt'] <= 100
            or not re.fullmatch('[0-9a-f]{40}', run.get('head_sha', ''))
            or run.get('repository', {}).get('full_name') != REPOSITORY):
        raise ValueError('Invalid native workflow identity')
    attempts, jobs, seen, executions = [], [], set(), {}
    # A skipped retry can still have paid work in an earlier attempt.
    all_skipped = run['run_attempt'] == 1 and run['status'] == 'completed' and run.get('conclusion') == 'skipped'
    # Retry inventories can copy completed work under a new check-run ID.
    # Retain its original producing attempt and all authenticated native aliases.
    for attempt in range(1, run['run_attempt'] + 1):
        native = (run if attempt == run['run_attempt'] else
                  api(f'repos/{REPOSITORY}/actions/runs/{run["id"]}/attempts/{attempt}'))
        if (native.get('id') != run['id'] or native.get('run_attempt') != attempt
                or native.get('head_sha') != run['head_sha'] or native.get('path') != run['path']):
            raise ValueError('Run attempt differs from native source binding')
        values = [] if all_skipped else inventory(
            api, f'repos/{REPOSITORY}/actions/runs/{run["id"]}/attempts/{attempt}/jobs', 'jobs')
        attempts.append({'attempt': attempt, 'status': native['status'], 'conclusion': native.get('conclusion')})
        for job in values:
            if (type(job.get('id')) is not int or job.get('run_id') != run['id']
                    or job.get('head_sha') != run['head_sha'] or type(job.get('run_attempt')) is not int
                    or not 1 <= job['run_attempt'] <= attempt):
                raise ValueError('Job differs from its native run/attempt/source')
            if job['id'] in seen:
                continue
            seen.add(job['id'])
            started, completed = job.get('started_at'), job.get('completed_at')
            key = execution_key(job)
            prior = executions.get(key, []) if key is not None else []
            if len(prior) == 1 and prior[0]['runAttempt'] < attempt and job['run_attempt'] == attempt:
                try:
                    carried = timestamp(completed) < timestamp(native.get('run_started_at'))
                except ValueError:
                    carried = False
                if carried:
                    prior[0].setdefault('nativeAliases', []).append(
                        {'jobId': job['id'], 'runAttempt': job['run_attempt']})
                    continue
            active = job.get('status') == 'in_progress'
            end = completed or (now.isoformat() if active else None)
            # Skipped jobs can have reversed synthetic timestamps and used no runner.
            skipped = job.get('conclusion') == 'skipped'
            anomalies = []
            def duration(start, finish, label):
                if not start or not finish:
                    return None
                try:
                    return seconds(start, finish)
                except ValueError:
                    anomalies.append(label + ': invalid or reversed native timestamps')
                    return None
            elapsed = 0 if skipped else duration(started, end, 'runner')
            queue = duration(job.get('created_at'), started, 'queue') if not skipped else None
            phases = []
            for step in job.get('steps', []):
                if step.get('conclusion') == 'skipped':
                    continue
                elapsed_step = duration(step.get('started_at'), step.get('completed_at'), step['name'])
                phases.append({'name': step['name'], 'seconds': elapsed_step, 'conclusion': step.get('conclusion')})
            # A successful reuse-check command alone cannot prove a hit. This
            # upload runs only after exact qualification reuse was accepted.
            reuse = [s for s in job.get('steps', []) if s.get('name') == 'Save authenticated reusable qualification']
            # The new lookup is explicitly workflow-gated and provisions tools
            # lazily. Older lookups also ran a successful no-op when disabled,
            # so retain their separate setup marker rather than inferring an
            # attempt from the old lookup's success alone.
            eligibility = any((s.get('name') == 'Install context tools for the reuse pilot'
                               and s.get('conclusion') == 'success')
                              or (s.get('name') == 'Check enabled exact qualification reuse'
                                  and s.get('conclusion') in ('success', 'failure'))
                              for s in job.get('steps', []))
            jobs.append({'jobId': job['id'], 'runAttempt': job['run_attempt'], 'name': job['name'],
                         'profile': 'dakota' if run['path'] in DAKOTA_ROLES else profile(job['name']),
                         'role': job_role(job['name'], run['path']),
                         'candidateDigest': None, 'stages': [],
                         'predecessorReuse': {'eligible': None, 'hit': None, 'missReason': None},
                         'predecessorReuseDiagnostics': None,
                         'foundationTimings': None,
                         'inventoryReuse': {'eligible': None, 'hit': None, 'missReason': None, 'observedReused': None}, 'status': job['status'], 'conclusion': job.get('conclusion'),
                         'runnerSeconds': elapsed, 'queueSeconds': queue, 'steps': phases,
                         'startedAt': started, 'completedAt': completed, 'timingAnomalies': anomalies,
                         'runner': {'labels': job.get('labels', []), 'name': job.get('runner_name'),
                                    'imageVersion': None, 'toolCohort': None},
                         'qualificationReuseEligible': eligibility if reuse else None,
                         'qualificationReuseHit': (any(s.get('conclusion') == 'success' for s in reuse)
                             if eligibility and any(s.get('name') in ('Check exact qualification reuse', 'Check enabled exact qualification reuse')
                             and s.get('conclusion') == 'success' for s in job.get('steps', [])) else None)})
            if key is not None:
                executions.setdefault(key, []).append(jobs[-1])
    attribute_native_jobs(run['path'], jobs)
    end = max((job['completed_at'] for job in values if job.get('completed_at')), default=None) if run['status'] == 'completed' else None
    elapsed = seconds(run['created_at'], end or (run.get('updated_at') if run['status'] == 'completed' else None) or now.isoformat())
    return {'repository': REPOSITORY, 'runId': run['id'], 'runAttempt': run['run_attempt'],
            'sourceRevision': run['head_sha'], 'workflow': run['path'], 'event': run['event'],
            'headBranch': run.get('head_branch'),
            'url': run['html_url'], 'createdAt': run['created_at'], 'status': run['status'],
            'conclusion': run.get('conclusion'), 'category': category(run, jobs), 'allSkipped': all_skipped,
            'decisionRequest': (re.search(r'\[decision:([0-9a-f]{64})\]', run.get('display_title', '')) or [None, None])[1],
            'candidateDigest': None, 'retryAttempts': run['run_attempt'] - 1, 'downloadRetries': None, 'elapsedSeconds': elapsed, 'attempts': attempts, 'jobs': jobs}


def exclusive_occupancy(run):
    """Measure sole-runner intervals as a lower bound on workflow blocking time."""
    jobs = run['jobs']
    measured = run['status'] == 'completed' and all(
        j['runnerSeconds'] == 0 or j['runnerSeconds'] is not None and j['startedAt'] and j['completedAt']
        for j in jobs)
    for job in jobs:
        job['exclusiveRunnerSeconds'] = 0.0 if measured else None
        job['exclusiveRunnerIntervals'] = [] if measured else None
    if not measured:
        return
    events = defaultdict(list)
    by_id = {job['jobId']: job for job in jobs}
    for job in jobs:
        if not job['runnerSeconds']:
            continue
        events[timestamp(job['startedAt'])].append((job['jobId'], True))
        events[timestamp(job['completedAt'])].append((job['jobId'], False))
    active, previous = set(), None
    for current, changes in sorted(events.items()):
        if previous is not None and len(active) == 1:
            job = by_id[next(iter(active))]
            job['exclusiveRunnerSeconds'] += (current - previous).total_seconds()
            job['exclusiveRunnerIntervals'].append([previous.isoformat(), current.isoformat()])
        for job_id, starting in changes:
            if starting:
                active.add(job_id)
            else:
                active.discard(job_id)
        previous = current


def aggregate(runs):
    groups = defaultdict(list)
    for run in runs:
        for job in run['jobs']:
            groups[(run['category'], job['profile'], run['workflow'], run['event'], job.get('role', 'unknown'), run['sourceRevision'])].append((run, job))
    rows = []
    for (kind, lane, workflow, event, role, revision), entries in sorted(groups.items()):
        samples = [job['runnerSeconds'] for _, job in entries if job['runnerSeconds'] is not None]
        queue = [job['queueSeconds'] for _, job in entries if job['queueSeconds'] is not None]
        eligible = [job for _, job in entries if job['qualificationReuseEligible'] is True]
        rows.append({'category': kind, 'profile': lane, 'workflow': workflow, 'event': event,
                     'role': role, 'rolloutRevision': revision, 'runs': len({r['runId'] for r, _ in entries}),
                     'jobs': len(entries), 'timedJobs': len(samples), 'runnerSeconds': sum(samples),
                     'medianJobSeconds': statistics.median(samples) if samples else None,
                     'queueSeconds': sum(queue), 'timedQueues': len(queue),
                     'conclusions': dict(Counter(job['conclusion'] or 'active' for _, job in entries)),
                     'qualificationReuseEligible': len(eligible),
                     'qualificationReuseHits': sum(job['qualificationReuseHit'] is True for job in eligible),
                     'qualificationReuseUnknown': sum(job['qualificationReuseHit'] is None for _, job in entries),
                     'candidateDigests': sorted({j['candidateDigest'] for _, j in entries if j.get('candidateDigest')}),
                     'criticalPathJobs': sum(job.get('onObservedCriticalPath') is True for _, job in entries),
                     'exclusiveRunnerSeconds': (sum(job.get('exclusiveRunnerSeconds') or 0 for _, job in entries)
                         if any(job.get('exclusiveRunnerSeconds') is not None for _, job in entries) else None),
                     'exclusiveOccupancyUnknownJobs': sum(job.get('exclusiveRunnerSeconds') is None for _, job in entries)})
    return rows


def stage_exclusive_seconds(job, stage):
    """Intersect a bounded stage with measured sole-runner intervals, not a DAG."""
    intervals = job.get('exclusiveRunnerIntervals')
    elapsed = stage.get('seconds')
    if (intervals is None or type(elapsed) not in (int, float)
            or not math.isfinite(elapsed) or not 0 <= elapsed <= 86400):
        return None
    try:
        begin = timestamp(stage.get('startedAt'))
        end = begin + timedelta(seconds=elapsed)
        job_start, job_end = timestamp(job.get('startedAt')), timestamp(job.get('completedAt'))
        # Native Actions timestamps have second precision. Clip that tolerance
        # at the job boundary; do not invent placement for relative guest times.
        if begin < job_start - timedelta(seconds=1) or end > job_end + timedelta(seconds=1):
            return None
        return sum(max(0, (min(end, job_end, timestamp(finish))
                           - max(begin, job_start, timestamp(start))).total_seconds())
                   for start, finish in intervals)
    except (ValueError, TypeError, OverflowError):
        return None


def stage_opportunities(runs):
    groups = defaultdict(list)
    for run in runs:
        for job in run['jobs']:
            for stage in job.get('stages', []):
                key = (run['workflow'], run['event'], job['profile'], job['role'], run['sourceRevision'], stage['stage'])
                groups[key].append((run, job, stage))
    rows = []
    for (workflow, event, lane, role, revision, stage), entries in groups.items():
        measured = [s['seconds'] for _, _, s in entries if s.get('seconds') is not None]
        exclusive = [stage_exclusive_seconds(job, item) for _, job, item in entries]
        rows.append({'workflow': workflow, 'event': event, 'profile': lane, 'role': role,
                     'rolloutRevision': revision, 'stage': stage, 'samples': len(entries),
                     'timedSamples': len(measured), 'unknownDurationSamples': len(entries) - len(measured),
                     'runs': len({r['runId'] for r, _, _ in entries}),
                     'seconds': sum(measured) if measured else None,
                     'medianSeconds': statistics.median(measured) if measured else None,
                     'failedSamples': sum((type(s.get('status')) is int and s['status'] != 0)
                         or s.get('status') in ('failure', 'cancelled') or s.get('outcome') in ('failure', 'error')
                         for _, _, s in entries),
                     'unknownStatusSamples': sum(s.get('status') is None for _, _, s in entries),
                     'exclusiveRunnerSeconds': (sum(value for value in exclusive if value is not None)
                                                if any(value is not None for value in exclusive) else None),
                     'exclusiveOccupancyUnknownSamples': sum(value is None for value in exclusive),
                     'criticalPathContribution': None})
    return sorted(rows, key=lambda r: (r['seconds'] is not None, r['seconds'] or 0), reverse=True)


def source_proof_rollout(runs):
    """Summarize authenticated consumer receipts without inferring activation."""
    rows, seen = [], {}
    for run in runs:
        if (run['repository'] != REPOSITORY or run['workflow'] != '.github/workflows/build.yml'
                or run['event'] != 'push' or run.get('headBranch') != 'main'):
            continue
        for job in run['jobs']:
            if job['role'] != 'checks':
                continue
            projection = (run['runId'], run['sourceRevision'], job)
            if job['jobId'] in seen:
                if seen[job['jobId']] != projection:
                    raise ValueError('Conflicting native source-job projections')
                continue
            seen[job['jobId']] = projection
            receipt = job.get('sourceReuse') or {}
            rows.append({'runId': run['runId'], 'jobId': job['jobId'], 'runAttempt': job['runAttempt'],
                         'sourceRevision': run['sourceRevision'], 'status': job['status'],
                         'conclusion': job['conclusion'],
                         'workflowStatus': run['status'], 'workflowConclusion': run['conclusion'],
                         'runnerSeconds': job.get('runnerSeconds'),
                         'exclusiveRunnerSeconds': job.get('exclusiveRunnerSeconds'),
                         **{key: receipt.get(key) for key in ('mode', 'eligible', 'hit', 'reason',
                                                            'producer', 'shadowMatch', 'lookupSeconds')}})
    dimensions = ('sourceRevision', 'mode', 'eligible', 'hit', 'reason', 'status', 'conclusion',
                  'workflowStatus', 'workflowConclusion')
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[key] for key in dimensions)].append(row)
    cohorts = []
    for key, entries in groups.items():
        measured = [row['runnerSeconds'] for row in entries if row['runnerSeconds'] is not None]
        completed = [row['runnerSeconds'] for row in entries
                     if row['status'] == 'completed' and row['runnerSeconds'] is not None]
        cohorts.append({**dict(zip(dimensions, key)), 'jobs': len(entries),
                        'knownRunnerSeconds': sum(measured) if measured else None,
                        'unknownDurationJobs': len(entries) - len(measured),
                        'completedJobMedianSeconds': statistics.median(completed) if completed else None})
    return {'authorizesPublication': False, 'activationDecision': None,
            'shadowMatches': sum(row['mode'] == 'shadow' and row['shadowMatch'] is True
                                 and row['status'] == 'completed' and row['conclusion'] == 'success'
                                 and row['workflowStatus'] == 'completed'
                                 and row['workflowConclusion'] == 'success' for row in rows),
            'shadowMismatches': sum(row['shadowMatch'] is False for row in rows),
            'enabledHits': sum(row['hit'] is True for row in rows),
            'unknownJobs': sum(row['eligible'] is None for row in rows), 'rows': rows, 'costCohorts': cohorts}


def source_repetition(runs):
    """Measure repeated recorded inputs; never decide whether checks may be skipped."""
    proofs, targets, seen = [], [], {}
    for run in runs:
        if run['repository'] != REPOSITORY or run['workflow'] != '.github/workflows/build.yml':
            continue
        proof_completed = None
        if (run['event'] == 'merge_group' and run['status'] == 'completed'
                and run['conclusion'] == 'success'
                and isinstance(run.get('headBranch'), str)
                and run['headBranch'].startswith('gh-readonly-queue/main/')):
            try:
                proof_completed = max(timestamp(job['completedAt']) for job in run['jobs']
                                      if job['conclusion'] != 'skipped')
            except (ValueError, TypeError):
                pass
        for job in run['jobs']:
            if job['role'] != 'checks':
                continue
            projection = (run['runId'], run['sourceRevision'], job)
            if job['jobId'] in seen:
                if seen[job['jobId']] != projection:
                    raise ValueError('Conflicting native source-job projections')
                continue
            seen[job['jobId']] = projection
            row = {'runId': run['runId'], 'jobId': job['jobId'], 'runAttempt': job['runAttempt'],
                   'sourceRevision': run['sourceRevision'], 'checkoutRevision': job.get('checkoutRevision'),
                   'aggregateDerivation': job.get('nixAggregateDerivation'),
                   'runnerSeconds': job['runnerSeconds'], 'exclusiveRunnerSeconds': job.get('exclusiveRunnerSeconds'),
                   'state': 'unknown', 'missing': [], 'queueProof': None, 'nestedPhaseSeconds': None,
                   'reuseEligible': None, 'reuseHit': None, 'nativeRunnerImage': None}
            if run['event'] in ('push', 'schedule', 'workflow_dispatch') and run.get('headBranch') != 'main':
                row['missing'].append('native-main-branch')
            if job['status'] != 'completed' or job['conclusion'] != 'success':
                row['missing'].append('successful-source-job')
            if row['checkoutRevision'] != run['sourceRevision']:
                row['missing'].append('exact-checkout-revision')
            if not isinstance(row['aggregateDerivation'], str) or not re.fullmatch(
                    r'/nix/store/[a-z0-9]{32}-finite-ci-checks\.drv', row['aggregateDerivation']):
                row['missing'].append('aggregate-derivation')
            cohort = job['runner'].get('toolCohort')
            if (not isinstance(cohort, dict) or not isinstance(cohort.get('lockSha256'), dict)
                    or any(not isinstance(cohort['lockSha256'].get(lock), str)
                           or not re.fullmatch('[0-9a-f]{64}', cohort['lockSha256'][lock])
                           for lock in ('flake.lock', 'devenv.lock'))
                    or any(not isinstance(cohort.get(key), str) or not cohort[key].startswith('/')
                           for key in ('nixExecutable', 'pythonExecutable'))):
                row['missing'].append('recorded-tool-cohort')
            try:
                cohort_key = json.dumps(cohort, sort_keys=True, allow_nan=False)
            except (ValueError, TypeError):
                cohort_key = None
                row['missing'].append('serializable-tool-cohort')
            phases = [s for s in job['stages'] if s['stage'] in ('Evaluate aggregate', 'Build aggregate')]
            if (len(phases) != 2 or {s['stage'] for s in phases} != {'Evaluate aggregate', 'Build aggregate'}
                    or any(s.get('outcome') != 'success' or type(s.get('status')) is not int or s['status'] != 0
                           or type(s.get('seconds')) not in (int, float) or not math.isfinite(s['seconds'])
                           or not 0 <= s['seconds'] <= 86400 for s in phases)):
                row['missing'].append('successful-aggregate-phases')
            else:
                row['nestedPhaseSeconds'] = sum(s['seconds'] for s in phases)
                if (job['runnerSeconds'] is not None and row['nestedPhaseSeconds'] > job['runnerSeconds'] + 1):
                    row['missing'].append('phases-within-native-occupancy')
            try:
                started, completed = timestamp(job['startedAt']), timestamp(job['completedAt'])
                if completed < started:
                    raise ValueError('Reversed source-job interval')
            except (ValueError, TypeError):
                started = completed = None
                row['missing'].append('native-job-interval')
            if started is not None and row['nestedPhaseSeconds'] is not None:
                try:
                    intervals = {s['stage']: (timestamp(s['startedAt']),
                                 timestamp(s['startedAt']) + timedelta(seconds=s['seconds'])) for s in phases}
                    tolerance = timedelta(seconds=1)
                    if any(begin < started - tolerance or end > completed + tolerance
                           for begin, end in intervals.values()):
                        row['missing'].append('phase-native-interval')
                    if intervals['Build aggregate'][0] < intervals['Evaluate aggregate'][1] - tolerance:
                        row['missing'].append('serial-aggregate-phases')
                except (KeyError, ValueError, TypeError, OverflowError):
                    row['missing'].append('aggregate-phase-intervals')
            key = (run['sourceRevision'], row['checkoutRevision'], row['aggregateDerivation'], cohort_key)
            if proof_completed is not None and not row['missing']:
                proofs.append((key, proof_completed, row))
            if run['event'] in ('push', 'schedule', 'workflow_dispatch'):
                targets.append((key, started, row))
    rows = []
    for key, started, row in targets:
        if not row['missing']:
            earlier = [(completed, proof) for candidate, completed, proof in proofs
                       if candidate == key and completed <= started and proof['runId'] != row['runId']]
            if earlier:
                _, proof = max(earlier, key=lambda item: (item[0], item[1]['jobId']))
                row['state'] = 'repeated-recorded-inputs'
                row['queueProof'] = {field: proof[field] for field in ('runId', 'jobId', 'runAttempt')}
            else:
                row['state'] = 'no-earlier-matching-queue-proof-observed'
        rows.append(row)
    repeated = [row for row in rows if row['state'] == 'repeated-recorded-inputs']
    return {'authorizesPublication': False, 'productionReuseEnabled': False,
            'eligibilityEvaluated': False, 'observedQueueProofs': len(proofs),
            'repeatedJobs': len(repeated), 'unknownJobs': sum(row['state'] == 'unknown' for row in rows),
            'repeatedKnownRunnerSeconds': sum(row['runnerSeconds'] or 0 for row in repeated),
            'repeatedRunnerTimeUnknownJobs': sum(row['runnerSeconds'] is None for row in repeated),
            'repeatedNestedPhaseSeconds': sum(row['nestedPhaseSeconds'] for row in repeated),
            'repeatedKnownExclusiveRunnerSeconds': sum(row['exclusiveRunnerSeconds'] or 0 for row in repeated),
            'repeatedExclusiveTimeUnknownJobs': sum(row['exclusiveRunnerSeconds'] is None for row in repeated),
            'rows': sorted(rows, key=lambda row: (row['state'] != 'repeated-recorded-inputs',
                                                -(row['runnerSeconds'] or 0), row['jobId']))}


def delivery_observations(runs):
    """Count only actual publisher work. Activation latency starts at ISO dispatch."""
    jobs = [(run, job) for run in runs
            if run.get('category') == 'publication' and run['workflow'] in (ORIGIN, ISO)
            for job in run['jobs'] if job['conclusion'] != 'skipped']
    if not jobs:
        return []
    activations = [(run, job) for run, job in jobs
                   if run['workflow'] == ISO and job['role'] == 'activate-stable'
                   and job['status'] == 'completed' and job['conclusion'] == 'success']
    latency = []
    for run, job in activations:
        if job['completedAt'] and not job['timingAnomalies']:
            try:
                latency.append(seconds(run['createdAt'], job['completedAt']))
            except ValueError:
                continue
    latency.sort()
    return [{'profile': 'dakota', 'runnerSeconds': sum(job['runnerSeconds'] or 0 for _, job in jobs),
             'unknownRunnerDurations': sum(job['runnerSeconds'] is None for _, job in jobs),
             'successfulStableActivations': len(activations), 'latencySamples': len(latency),
             'medianRunToActivationSeconds': statistics.median(latency) if latency else None,
             'p95RunToActivationSeconds': latency[math.ceil(0.95 * len(latency)) - 1]
             if len(latency) >= 20 else None}]


def receipt_collection_coverage(runs, enabled):
    coverages = [run['receiptCoverage'] for run in runs] if enabled else []
    complete = sum(coverage['selected'] == coverage['read'] and not coverage['unavailable']
                   and not coverage['unmatched'] for coverage in coverages)
    reasons = Counter(reason for coverage in coverages for reason in set(coverage['unavailable']))
    return {'status': ('complete' if complete == len(coverages) else 'degraded') if enabled else 'disabled',
            'runSets': len(coverages), 'completeRunSets': complete,
            'knownSelectedArchives': sum(coverage['selected'] or 0 for coverage in coverages),
            'joinedArchives': sum(coverage['read'] for coverage in coverages),
            'unknownInventoryRuns': sum(coverage['selected'] is None for coverage in coverages),
            'unmatchedReceipts': sum(coverage['unmatched'] for coverage in coverages),
            'affectedRunsByReason': dict(sorted(reasons.items()))}


def collect(api=None, now=None, rollout=None, *, receipts=False):
    # The audit App can read public run metadata. Artifact listing and
    # downloads use the workflow token with its explicit Actions read scope.
    artifacts_api = api or get_json
    if api is None:
        token = os.environ.get('FINITE_COST_METADATA_TOKEN')
        api = partial(get_json, environment={**os.environ, 'GH_TOKEN': token}) if token else get_json
    now = now or datetime.now(timezone.utc)
    anchor = rollout or now
    if anchor > now:
        raise ValueError('Rollout cannot be in the future')
    start, finish = anchor - timedelta(days=14 if rollout else 7), min(now, anchor + timedelta(days=7))
    metadata_reads, stop_reason = 0, None
    lock = Lock()

    def metadata_api(endpoint):
        nonlocal metadata_reads, stop_reason
        with lock:
            if metadata_reads >= METADATA_READ_LIMIT and not stop_reason:
                stop_reason = 'metadata-read-budget'
            if stop_reason:
                raise MetadataExhausted(stop_reason)
            metadata_reads += 1
        try:
            return api(endpoint)
        except GitHubReadError as error:
            if not error.rate_limited:
                raise
            with lock:
                stop_reason = 'github-rate-limit'
            raise MetadataExhausted(stop_reason) from error

    # Complete the much cheaper run inventory first. Without it we cannot
    # identify missing jobs or distinguish an empty window from a partial one.
    selected = {}
    day = start
    while day < finish:
        end = min(day + timedelta(days=1), finish)
        for run in workflow_runs_in_window(metadata_api, day, end):
            created = timestamp(run['created_at'])
            if start <= created < finish:
                selected.setdefault(run['id'], run)
        day = end

    def read_jobs(run):
        try:
            return observe(run, metadata_api, now)
        except MetadataExhausted:
            # Discard all attempts for this run if any page is unavailable.
            return None

    newest = sorted(selected.values(), key=lambda r: (timestamp(r['created_at']), r['id']), reverse=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = [run for run in pool.map(read_jobs, newest) if run is not None]
    runs.reverse()
    unavailable = sorted(selected.keys() - {run['runId'] for run in runs})
    metadata_coverage = {'status': 'incomplete' if unavailable else 'complete', 'reason': stop_reason,
                         'listedRuns': len(selected), 'unavailableRunIds': unavailable,
                         'skippedRuns': sum(bool(run.get('allSkipped')) for run in runs),
                         'reads': metadata_reads, 'readLimit': METADATA_READ_LIMIT}
    receipt_budget = RECEIPT_ARCHIVE_LIMIT
    receipt_inventories = 0
    receipt_inventory_rate_limited = False
    def receipt_api(endpoint):
        nonlocal receipt_inventories
        if receipt_inventories >= RECEIPT_INVENTORY_LIMIT:
            raise ReceiptInventoryBudgetReached
        receipt_inventories += 1
        return artifacts_api(endpoint)
    for run in reversed(runs):
        exclusive_occupancy(run)
        # This is observed tail occupancy, not a reconstructed dependency DAG.
        tail = max((j['completedAt'] for j in run['jobs'] if j.get('completedAt')), default=None)
        for job in run['jobs']:
            job['onObservedCriticalPath'] = bool(tail and job['completedAt'] == tail and job['runnerSeconds'])
        if receipts:
            from cost_receipts import join, select, MAX_RECEIPTS, PayloadTimingOutsideJob
            coverage = {'selected': None, 'read': 0, 'unavailable': [], 'unmatched': 0}
            run['receiptCoverage'] = coverage
            if run.get('allSkipped'):
                coverage['selected'] = 0
                continue
            if receipt_budget == 0:
                coverage['unavailable'].append('collection-receipt-budget')
                continue
            if receipt_inventories >= RECEIPT_INVENTORY_LIMIT:
                coverage['unavailable'].append('collection-receipt-inventory-budget')
                continue
            if receipt_inventory_rate_limited:
                coverage['unavailable'].append('receipt-inventory-rate-limited')
                continue
            try:
                artifacts = inventory(receipt_api, f'repos/{REPOSITORY}/actions/runs/{run["runId"]}/artifacts', 'artifacts')
                count = len(select(run, artifacts))
            except ReceiptInventoryBudgetReached:
                coverage['unavailable'].append('collection-receipt-inventory-budget')
                continue
            except GitHubReadError as error:
                receipt_inventory_rate_limited = error.rate_limited
                coverage['unavailable'].append('receipt-inventory-rate-limited' if error.rate_limited else 'receipt-inventory-read-failure')
                continue
            except (OSError, subprocess.SubprocessError):
                coverage['unavailable'].append('receipt-inventory-read-failure')
                continue
            except ValueError:
                coverage['unavailable'].append('invalid-receipt-inventory')
                continue
            coverage['selected'] = count
            if count > MAX_RECEIPTS:
                coverage['unavailable'].append('receipt-count-bound')
                continue
            if count > receipt_budget:
                coverage['unavailable'].append('collection-receipt-budget')
                continue
            # Reserve the entire set before I/O, including unavailable archives
            # and failed transfers. Never hide conflicts by selecting a subset.
            receipt_budget -= count
            # Join only into a copy. A conflict or a later invalid receipt must
            # not leave an earlier projection attached to the native job set.
            joined = deepcopy(run)
            try:
                join(joined, artifacts)
            except (subprocess.SubprocessError, OSError):
                coverage['unavailable'].append('transport-failure')
            except PayloadTimingOutsideJob:
                coverage['unavailable'].append('payload-timing-outside-native-job')
            except (AttributeError, BadZipFile, EOFError, KeyError, NotImplementedError, OverflowError, TypeError, ValueError):
                coverage['unavailable'].append('invalid-receipt-set')
            else:
                run.update(joined)
    baseline = [r for r in runs if timestamp(r['createdAt']) < anchor]
    observation = [r for r in runs if timestamp(r['createdAt']) >= anchor]
    measured_runs = observation or baseline
    payload_jobs = [job for run in measured_runs for job in run['jobs']
                    if job['role'] == 'payload' and job['conclusion'] != 'skipped']
    payload_observations = Counter(job.get('payloadCache', {}).get('reused') for job in payload_jobs)
    return {'schema': 1, 'kind': 'finite-workflow-costs', 'repository': REPOSITORY,
            'observedAt': now.isoformat(), 'originalObservationEndpoint': OBSERVATION_ENDPOINT,
            'windowMode': 'rollout' if rollout else 'rolling',
            'window': {'start': start.isoformat(), 'end': finish.isoformat()},
            'metadataCoverage': metadata_coverage,
            'receiptCollectionEnabled': receipts, 'receiptArchiveLimit': RECEIPT_ARCHIVE_LIMIT,
            'receiptInventoryReadLimit': RECEIPT_INVENTORY_LIMIT, 'receiptInventoryReads': receipt_inventories,
            'receiptArchivesReserved': RECEIPT_ARCHIVE_LIMIT - receipt_budget, 'authorizesPublication': False,
            'receiptCollectionCoverage': receipt_collection_coverage(runs, receipts),
            'baseline': {'start': start.isoformat(), 'end': anchor.isoformat(), 'cohorts': aggregate(baseline)},
            'observation': {'start': anchor.isoformat() if rollout else None, 'end': finish.isoformat() if rollout else None,
                            'complete': bool(rollout and not unavailable and now >= anchor + timedelta(days=7)),
                            'cohorts': aggregate(observation)}, 'runs': runs,
            'rankedStages': stage_opportunities(observation or baseline),
            'rankedRecurringWork': sorted(aggregate(observation or baseline), key=lambda row: row['runnerSeconds'], reverse=True),
            'sourceRepetition': source_repetition(runs),
            'sourceProofRollout': source_proof_rollout(runs),
            'deliveryByProfile': delivery_observations(measured_runs),
            'sharedPayloadCache': {'reusedJobs': payload_observations[True],
                                  'jobsWithNoReuseRecorded': payload_observations[False],
                                  'unknownJobs': payload_observations[None]},
            'limitations': ['Runner seconds are elapsed occupancy, not billed cost; active work is right-censored.',
                           'Shared jobs are reported separately; skipped jobs count with zero runner time.',
                           'Native step times include setup and post-job handling; composite cache restore/save substeps are not exposed.',
                           'Internal download retries, inventory eligibility/hits, candidate digests and exact runner/tool versions require retained producer receipts; unknown values are not zero or cache misses.',
                           'Unknown receipt coverage, candidate identities, cohorts and reuse are explicit; unavailable is a miss reason, not an inferred context mismatch.',
                           'Rollout revisions are exact producer source revisions; later changes are separate cohorts, with no causal savings attribution.',
                           'Exclusive runner seconds measure sole-job intervals as a lower bound on blocking time; final-job counts mark the workflow tail. Exact dependency DAG contribution remains unknown.',
                           'Source repetition matches recorded checkout, aggregate and tool inputs to an earlier successful queue job; it does not evaluate reuse eligibility, verify native runner image identity or establish savings. Missing receipts and unseen queue proofs are not cache misses.',
                           'Activation latency starts at ISO dispatch and includes queue and retry time. Successful activation jobs may include idempotent retries.',
                           'Activation p95 uses the nearest rank and requires 20 samples. Reports grant no approval authority.']}


def markdown(report):
    lines = ['# Workflow cost observation', '', 'Observed at ' + report['observedAt'] + '.', '']
    if report.get('windowMode') == 'rolling':
        lines += ['', 'Rolling 7-day operational window from ' + report['window']['start'] + ' to '
                  + report['window']['end'] + ' (end excluded).', '']
    else:
        lines += ['', 'Seven-day observation complete: ' + str(report['observation']['complete']).lower() + '.', '']
    if metadata := report.get('metadataCoverage'):
        missing = len(metadata['unavailableRunIds'])
        if missing:
            lines += [f'**Incomplete job coverage** for {missing} of {metadata["listedRuns"]} runs '
                      f'due to `{metadata["reason"]}`. All timings, counts and rankings below exclude those runs. '
                      'See `metadataCoverage.unavailableRunIds` in the JSON report.', '']
        lines += [f'The collector used {metadata["reads"]} of {metadata["readLimit"]} metadata reads '
                  f'for {metadata["listedRuns"]} runs. GitHub marked {metadata["skippedRuns"]} single-attempt '
                  'runs skipped, so they needed no job or receipt requests.', '']
    if coverage := report.get('receiptCollectionCoverage'):
        lines += [f'Optional receipt coverage is **{coverage["status"]}**. Native job and publication timings '
                  'are collected independently.', '']
        if coverage['status'] != 'disabled':
            lines += [f'Joined {coverage["joinedArchives"]} of {coverage["knownSelectedArchives"]} known selected archives. '
                      f'{coverage["completeRunSets"]} of {coverage["runSets"]} run sets are complete. '
                      f'{coverage["unknownInventoryRuns"]} inventories remain unknown and '
                      f'{coverage["unmatchedReceipts"]} receipts could not be matched to a job.', '']
            for reason, affected in coverage['affectedRunsByReason'].items():
                lines.append(f'- `{reason}` affected {affected} run sets.')
            lines += ['']
    if report.get('deliveryByProfile'):
        lines += ['Publication jobs and stable activations', '',
                  '| Profile | Runner seconds | Unknown durations | Successful stable activations | Timed activations | Median ISO run to activation seconds | P95 ISO run to activation seconds |',
                  '| --- | ---: | ---: | ---: | ---: | ---: | ---: |']
        for row in report['deliveryByProfile']:
            median = row['medianRunToActivationSeconds']
            p95 = row['p95RunToActivationSeconds']
            lines.append(f'| {row["profile"]} | {row["runnerSeconds"]:.1f} | {row["unknownRunnerDurations"]} | '
                         f'{row["successfulStableActivations"]} | {row["latencySamples"]} | '
                         f'{median if median is not None else "unknown"} | {p95 if p95 is not None else "unknown"} |')
        lines += ['']
    if (cache := report.get('sharedPayloadCache')) and any(cache.values()):
        lines += [f'Shared payload cache across profiles. Reused by {cache["reusedJobs"]} jobs, '
                  f'no reuse recorded for {cache["jobsWithNoReuseRecorded"]}, and '
                  f'unknown for {cache["unknownJobs"]}.', '']
    lines += ['| Window | Category | Workflow | Event | Role | Revision | Profile | Runs | Jobs | Runner seconds | Median job seconds | Queue seconds |',
              '| --- | --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |']
    for window in ('baseline', 'observation'):
        for row in report[window]['cohorts']:
            median = row['medianJobSeconds']
            lines.append(f'| {window} | {row["category"]} | {row["workflow"]} | {row["event"]} | {row["role"]} | {row["rolloutRevision"][:12]} | {row["profile"]} | {row["runs"]} | {row["jobs"]} | '
                         f'{row["runnerSeconds"]:.1f} | {median if median is not None else "unknown"} | {row["queueSeconds"]:.1f} |')
    lines += ['', 'Recurring work ranked by measured runner occupancy (frequency and final-job counts retained in JSON):', '']
    for row in report.get('rankedRecurringWork', [])[:20]:
        exclusive = 'unknown' if row['exclusiveRunnerSeconds'] is None else f"{row['exclusiveRunnerSeconds']:.1f}s"
        lines.append(f'- {row["workflow"]}, {row["event"]}, {row["role"]}, {row["profile"]}, {row["rolloutRevision"][:12]}: {row["runnerSeconds"]:.1f}s across {row["jobs"]} jobs; {exclusive} sole-runner occupancy; final job in {row["criticalPathJobs"]}.')
    lines += ['']
    if report.get('rankedStages'):
        lines += ['Measured stages ranked by elapsed time; nested stages overlap and must not be added:', '',
                  '| Stage | Workflow | Event | Role | Profile | Revision | Runs | Samples | Seconds | Sole-runner seconds | Unknown placement |',
                  '| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |']
        for row in report['rankedStages'][:20]:
            elapsed = 'unknown' if row['seconds'] is None else f"{row['seconds']:.1f}"
            exclusive = row.get('exclusiveRunnerSeconds')
            sole = 'unknown' if exclusive is None else f'{exclusive:.1f}'
            lines.append(f'| {row["stage"]} | {row["workflow"]} | {row["event"]} | {row["role"]} | {row["profile"]} | {row["rolloutRevision"][:12]} | {row["runs"]} | {row["samples"]} | {elapsed} | {sole} | {row.get("exclusiveOccupancyUnknownSamples", row["samples"])} |')
        lines += ['', 'Sole-runner stage time is a blocking lower bound, not exact dependency DAG contribution. '
                  'Missing absolute timestamps and incomplete native intervals remain unknown.', '']
    repetition = report.get('sourceRepetition')
    if repetition:
        lines += ['Repeated source work after an observed matching queue proof: '
                  f'{repetition["repeatedJobs"]} jobs, {repetition["repeatedKnownRunnerSeconds"]:.1f} known native runner seconds, '
                  f'{repetition["repeatedNestedPhaseSeconds"]:.1f} nested evaluation/build seconds. '
                  'These measurements overlap; no check reuse or savings is inferred.',
                  f'Unknown source coverage: {repetition["unknownJobs"]} jobs. Unseen queue proofs are not cache misses.', '']
    rollout = report.get('sourceProofRollout')
    if rollout:
        lines += [f'Authenticated source-proof rollout: {rollout["shadowMatches"]} successful shadow matches, '
                  f'{rollout["shadowMismatches"]} mismatches, {rollout["enabledHits"]} enabled hits and '
                  f'{rollout["unknownJobs"]} jobs with unknown eligibility. No activation decision is inferred.', '']
        if rollout.get('costCohorts'):
            def shown(value):
                return 'unknown' if value is None else str(value)
            lines += ['Source-proof complete-job costs, separated by revision, mode and outcome:', '',
                      '| Revision | Mode | Eligible | Hit | Reason | Job / workflow outcome | Jobs | Known runner seconds | Unknown durations | Completed job median seconds |',
                      '| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: |']
            for row in rollout['costCohorts']:
                lines.append(f'| {row["sourceRevision"][:12]} | {shown(row["mode"])} | {shown(row["eligible"])} | {shown(row["hit"])} | {shown(row["reason"])} | '
                             f'{shown(row["conclusion"])}/{shown(row["workflowConclusion"])} | {row["jobs"]} | '
                             f'{shown(row["knownRunnerSeconds"])} | {row["unknownDurationJobs"]} | {shown(row["completedJobMedianSeconds"])} |')
            lines += ['', 'Whole-job occupancy includes setup, lookup, retention and cleanup. '
                      'Active elapsed time remains censored and is excluded from completed medians. '
                      'Lookup and other nested stages must not be added to job cost. '
                      'Different revisions are separate cohorts; these observations do not establish causal savings.', '']
    lines.extend('- ' + item for item in report['limitations'])
    return '\n'.join(lines) + '\n'
