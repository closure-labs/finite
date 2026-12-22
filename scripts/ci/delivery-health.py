#!/usr/bin/env python3
"""Read-only delivery blockers and authenticated publisher state."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
from threading import BoundedSemaphore, Lock

from publisher_health import PUBLICATION_JOBS, decision_merge_run, inspect_publisher
from security_decisions import canonical_hash, load_json
from github_api import get_json
from release_readiness import CHANNELS, PREFIX, REPOSITORY, eligible_build, release_status, root_version


NATIVE_PREFIX = 'Native production / '
NATIVE_QUALIFICATION = NATIVE_PREFIX + 'Verify exact production image and boot its ISO'
NATIVE_PHASES = {
    'finite-native': ('Scan the exact sealed native stable image',
                      'Sign the qualified native stable digest for bootc',
                      'Publish the verified native stable update channel'),
    'finite-native-dev': ('Scan the exact sealed native developer image',
                          'Sign the qualified native developer digest for bootc',
                          'Publish the verified native developer update channel'),
}
NATIVE_DISPATCH = re.compile(r'Build Finite \[target:(finite(?:-native)?(?:-dev)?)\]')
# These channels publish on request. Their signed public digests still have
# an independent freshness requirement in decision-health.py.
MANUAL_CHANNELS = frozenset({'finite', 'finite-dev'})
ACTIVE_BUILD_STATES = ('queued', 'in_progress', 'waiting', 'pending', 'requested')
JOB_CONCLUSIONS = ('success', 'failure', 'skipped', 'cancelled', 'timed_out', 'action_required', 'startup_failure')


def snapshot_identity(env=os.environ):
    identity = {'schema': 1, 'repository': env.get('GITHUB_REPOSITORY'),
                'revision': env.get('GITHUB_SHA'), 'runId': env.get('GITHUB_RUN_ID'),
                'runAttempt': env.get('GITHUB_RUN_ATTEMPT'), 'jobName': env.get('GITHUB_JOB')}
    if (identity['repository'] != 'closure-labs/finite'
            or not isinstance(identity['revision'], str) or not re.fullmatch('[a-f0-9]{40}', identity['revision'])
            or any(not isinstance(identity[key], str) or not re.fullmatch('[1-9][0-9]*', identity[key])
                   for key in ('runId', 'runAttempt'))
            or not isinstance(identity['jobName'], str) or not re.fullmatch('[A-Za-z0-9_-]{1,100}', identity['jobName'])):
        raise ValueError('Delivery snapshot requires the exact native job identity')
    return identity


def failed_phases(jobs):
    phases = []
    for job in jobs:
        if job.get('conclusion') in ('failure', 'timed_out', 'cancelled', 'action_required', 'startup_failure'):
            steps = [step['name'] for step in job.get('steps', [])
                     if step.get('conclusion') in ('failure', 'timed_out', 'cancelled')]
            phases.append(job['name'] + (': ' + ', '.join(steps) if steps else ''))
    return phases


# Bound discovery independently of source-only build volume. Do not stop at an
# old creation date: an old run can have a recently completed retry/promotion.
HISTORY_PAGE_SIZE = 30
HISTORY_MAX_PAGES = 5
# Request-admission budget; an admitted metadata GET retains its own bounded
# transport timeout/retries. This is not a hard wall-clock cancellation.
HISTORY_SECONDS = 120


HISTORY_WORKERS = 4
HISTORY_WINDOW = 8


class HistoryReader:
    """Bound parallel metadata reads and retain counts, never response bodies."""
    def __init__(self, api):
        self.api = api
        self.started = time.monotonic()
        self.deadline = self.started + HISTORY_SECONDS
        self.lock = Lock()
        self.slots = BoundedSemaphore(HISTORY_WORKERS)
        self.admission_rejections = 0
        self.failure_reasons = {'readError': 0, 'resultDeadline': 0}
        self.max_read_seconds = 0.0
        self.read_calls = self.completed = self.failed = self.active = self.peak = 0
        self.read_seconds = 0.0
        self.last_finished = self.started

    def __call__(self, endpoint):
        remaining = self.deadline - time.monotonic()
        acquired = remaining > 0 and self.slots.acquire(timeout=remaining)
        if not acquired:
            with self.lock:
                self.admission_rejections += 1
            raise ValueError('Build history unavailable: observation time budget exhausted')
        with self.lock:
            if time.monotonic() >= self.deadline:
                self.slots.release()
                self.admission_rejections += 1
                raise ValueError('Build history unavailable: observation time budget exhausted')
            self.read_calls += 1
            self.active += 1
            self.peak = max(self.peak, self.active)
        started = time.monotonic()
        successful, reason = False, 'readError'
        try:
            result = self.api(endpoint)
            if time.monotonic() >= self.deadline:
                reason = 'resultDeadline'
                raise ValueError('Build history unavailable: observation time budget exhausted')
            successful = True
            return result
        finally:
            finished = time.monotonic()
            with self.lock:
                self.active -= 1
                self.completed += int(successful)
                self.failed += int(not successful)
                if not successful:
                    self.failure_reasons[reason] += 1
                elapsed = max(0, finished - started)
                self.read_seconds += elapsed
                self.max_read_seconds = max(self.max_read_seconds, elapsed)
                self.last_finished = max(self.last_finished, finished)
            self.slots.release()

    def observation(self):
        return {'schema': 1, 'readCalls': self.read_calls, 'completed': self.completed,
                'failed': self.failed, 'peakConcurrentReads': self.peak,
                'admissionRejections': self.admission_rejections,
                'failureReasons': dict(self.failure_reasons),
                'maxReadSeconds': round(self.max_read_seconds, 3),
                'readSeconds': round(self.read_seconds, 3),
                'wallSeconds': round(max(0, self.last_finished - self.started), 3),
                'workers': HISTORY_WORKERS, 'budgetSeconds': HISTORY_SECONDS}


def job_inventories(runs, observe):
    # Refill on completion, with bounded reordering and global read slots.
    def read(run):
        run_id, attempt = run.get('id'), run.get('run_attempt')
        if type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0:
            raise ValueError('Invalid build job inventory identity')
        jobs = observe(PREFIX + f'/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100')
        if (not isinstance(jobs, dict) or type(jobs.get('total_count')) is not int
                or not 0 <= jobs['total_count'] <= 100 or not isinstance(jobs.get('jobs'), list)
                or len(jobs['jobs']) != jobs['total_count']
                or any(not isinstance(job, dict) or not isinstance(job.get('name'), str)
                       or not isinstance(job.get('steps', []), list)
                       or any(not isinstance(step, dict) or not isinstance(step.get('name'), str)
                              for step in job.get('steps', [])) for job in jobs['jobs'])):
            prefix = 'Active build' if run.get('status') != 'completed' else 'Build'
            raise ValueError(prefix + ' job inventory is incomplete or invalid')
        return run, jobs
    with ThreadPoolExecutor(max_workers=HISTORY_WORKERS) as pool:
        pending, ready = {}, {}
        submitted = consumed = 0
        while consumed < len(runs):
            # Observe every currently completed failure before admitting work.
            done = {future for future in pending if future.done()}
            for future in done:
                ready[pending.pop(future)] = future.result()
            if done:
                del future
            done.clear()
            while (submitted < len(runs) and len(pending) < HISTORY_WORKERS
                   and len(pending) + len(ready) < HISTORY_WINDOW):
                pending[pool.submit(read, runs[submitted])] = submitted
                submitted += 1
            if consumed in ready:
                yield ready.pop(consumed)
                consumed += 1
            elif pending:
                # A slow oldest read may fill the reorder window; backpressure
                # then bounds retained responses instead of queuing 150 tasks.
                wait(pending, return_when=FIRST_COMPLETED)


def inspect(revision, version, bot, api=get_json, now=None):
    reader = HistoryReader(api)
    try:
        return inspect_history(revision, version, bot, api, now, reader)
    finally:
        # Emitted even on failure; no token, endpoint query or response content.
        print('Delivery history reads: ' + json.dumps(reader.observation(), sort_keys=True))


def build_history(api, deadline):
    runs, seen = [], set()
    for page in range(1, HISTORY_MAX_PAGES + 1):
        if time.monotonic() >= deadline:
            raise ValueError('Build history unavailable: observation time budget exhausted')
        endpoint = PREFIX + f'/actions/workflows/build.yml/runs?branch=main&per_page={HISTORY_PAGE_SIZE}'
        if page > 1:
            endpoint += f'&page={page}'
        document = api(endpoint)
        if time.monotonic() >= deadline:
            raise ValueError('Build history unavailable: observation time budget exhausted')
        batch = document.get('workflow_runs') if isinstance(document, dict) else None
        if not isinstance(batch, list) or len(batch) > HISTORY_PAGE_SIZE:
            raise ValueError('Invalid build health inventory')
        for run in batch:
            run_id = run.get('id') if isinstance(run, dict) else None
            if type(run_id) is not int or run_id <= 0 or run_id in seen:
                # A moving offset inventory must not silently hide a run.
                raise ValueError('Build history unavailable: invalid or repeated run identity')
            seen.add(run_id)
            runs.append(run)
        if len(batch) < HISTORY_PAGE_SIZE:
            return runs, {'state': 'exhausted', 'pages': page, 'runs': len(runs)}
    return runs, {'state': 'limited', 'pages': HISTORY_MAX_PAGES, 'runs': len(runs)}


def completed_at(job, now):
    value = job.get('completed_at')
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError('Publication evidence unavailable: missing job completion timestamp') from error
    if stamp.tzinfo is None or stamp > now + timedelta(minutes=5):
        raise ValueError('Invalid publication job completion timestamp')
    return value


def native_observation(run, jobs, now):
    # The shared VM job has no channel in its name. Use only a native workflow
    # dispatch target, a channel-specific job, or the trusted push/schedule lane.
    if (run.get('path') != '.github/workflows/build.yml'
            or (run.get('repository') or {}).get('full_name') != REPOSITORY):
        return None
    bound = [job for job in jobs if job['name'].startswith(NATIVE_PREFIX)
             and type(job.get('run_id')) is int and job['run_id'] == run['id']
             and type(job.get('run_attempt')) is int and job['run_attempt'] == run['run_attempt']
             and job.get('head_sha') == run['head_sha'] and type(job.get('id')) is int and job['id'] > 0]
    names = {job['name'].removeprefix(NATIVE_PREFIX) for job in bound if job.get('conclusion') != 'skipped'}
    indicated = {channel for channel, phases in NATIVE_PHASES.items() if names.intersection(phases)}
    title = run.get('display_title')
    target = NATIVE_DISPATCH.fullmatch(title) if isinstance(title, str) and run['event'] == 'workflow_dispatch' else None
    if target:
        channel = target[1]
    elif run['event'] in ('push', 'schedule') and names:
        channel = 'finite-native-dev'
    elif len(indicated) == 1:
        channel = next(iter(indicated))
    else:
        return None
    if channel not in NATIVE_PHASES or indicated - {channel}:
        return None

    identity = {'runId': run['id'], 'runAttempt': run['run_attempt'], 'revision': run['head_sha']}
    outcome = run.get('conclusion') if run['status'] == 'completed' else run['status']
    attempt = {**identity, 'state': outcome if outcome in JOB_CONCLUSIONS + ACTIVE_BUILD_STATES else 'unobserved',
               'qualified': 'unobserved', 'promoted': 'unobserved'}
    receipts = {}
    for phase, name in [('qualified', NATIVE_QUALIFICATION), ('promoted', NATIVE_PREFIX + NATIVE_PHASES[channel][-1])]:
        matching = [job for job in bound if job['name'] == name]
        if len(matching) != 1:
            if matching:
                attempt[phase] = 'ambiguous'
            continue
        job = matching[0]
        if job.get('status') != 'completed':
            if job.get('status') in ACTIVE_BUILD_STATES:
                attempt[phase] = job['status']
            continue
        conclusion = job.get('conclusion')
        if conclusion in JOB_CONCLUSIONS:
            attempt[phase] = conclusion
        if conclusion == 'success':
            try:
                completion = completed_at(job, now)
            except ValueError:
                attempt[phase] = 'unobserved'
                continue
            receipts[phase] = {**identity, 'jobId': job['id'], 'completedAt': completion}
    return channel, attempt, receipts


def inspect_history(revision, version, bot, api, now, observe):
    now = now or datetime.now(timezone.utc)
    runs, history = build_history(observe, observe.deadline)
    runs = [run for run in runs if run.get('head_branch') == 'main'
            and run.get('head_repository', {}).get('full_name') == 'closure-labs/finite'
            and run.get('event') in ('push', 'schedule', 'workflow_dispatch')]
    active, active_problems, active_blockers = [], [], []
    channels = {channel: {'qualified': None, 'promoted': None} for channel in CHANNELS}
    channels.update({channel: {'qualified': None, 'promoted': None, 'latestAttempt': None} for channel in NATIVE_PHASES})
    latest_failed_build, selected, completed_index = None, None, 0
    routed_publishers = []
    skipped_publications = set()
    for run, jobs in job_inventories(runs, observe):
        status = run.get('status')
        if status != 'completed' and status not in ACTIVE_BUILD_STATES:
            raise ValueError('Unknown active build status')
        run_id, attempt = run.get('id'), run.get('run_attempt')
        if type(run_id) is not int or type(attempt) is not int or not re.fullmatch('[0-9a-f]{40}', run.get('head_sha', '')):
            raise ValueError('Invalid trusted build identity' if status == 'completed' else 'Invalid active build identity')
        phases = [job for job in jobs['jobs'] if job['name'] in PUBLICATION_JOBS]
        if any(job.get('conclusion') != 'skipped' for job in phases):
            routed_publishers.append(run)
        elif (run['event'] == 'push' and status == 'completed' and run.get('conclusion') == 'success'
              and sorted(job['name'] for job in phases) == sorted(PUBLICATION_JOBS)
              and all(job.get('status') == 'completed' and job.get('run_id') == run_id
                      and job.get('run_attempt') == attempt and job.get('head_sha') == run['head_sha']
                      for job in phases)):
            skipped_publications.add((run_id, attempt, run['head_sha']))
        observation = native_observation(run, jobs['jobs'], now)
        if observation:
            channel, native_attempt, receipts = observation
            states = channels[channel]
            if states['latestAttempt'] is None:
                # The native run inventory is ordered by run creation.
                states['latestAttempt'] = native_attempt
            for phase, receipt in receipts.items():
                previous = states[phase]
                if previous is None or (datetime.fromisoformat(receipt['completedAt'])
                                        > datetime.fromisoformat(previous['completedAt'])):
                    states[phase] = receipt
        if status != 'completed':
            failed = failed_phases(jobs['jobs'])
            running = [job['name'] for job in jobs['jobs'] if job.get('status') == 'in_progress']
            active.append({'runId': run_id, 'runAttempt': attempt, 'revision': run['head_sha'],
                           'status': status, 'failedPhases': failed, 'runningPhases': running})
            if failed:
                active_problems.append('Active main run ' + str(run_id) + ' has failed phases: ' + ', '.join(failed))
            if status == 'waiting':
                active_blockers.append('Main run ' + str(run_id) + ' is waiting; inspect its approval or environment gate.')
            continue
        index = completed_index
        completed_index += 1
        successful = {job['name']: job for job in jobs['jobs'] if job.get('conclusion') == 'success'}
        for channel in CHANNELS:
            for kind, name in [('qualified', 'qualification / aggregate'), ('promoted', 'promote')]:
                job = successful.get(f'Publish ({channel}) / {name}')
                if job is not None:
                    completion = completed_at(job, now)
                    previous = channels[channel][kind]
                    # Runs are creation-ordered, but an older run can promote
                    # more recently on retry. Compare native job completion.
                    stamp = datetime.fromisoformat(completion.replace('Z', '+00:00'))
                    prior_stamp = (datetime.fromisoformat(previous['completedAt'].replace('Z', '+00:00'))
                                   if previous is not None else None)
                    if prior_stamp is None or stamp > prior_stamp:
                        channels[channel][kind] = {'runId': run_id, 'revision': run['head_sha'],
                                                   'completedAt': completion}
        if index == 0 and run.get('conclusion') == 'failure':
            failures = failed_phases(jobs['jobs'])
            if failures:
                latest_failed_build = {'runId': run_id, 'runAttempt': attempt, 'revision': run['head_sha'],
                                       'event': run['event'], 'failedPhases': failures}
        if selected is None and run['head_sha'] == revision and run.get('conclusion') == 'success':
            artifacts = observe(PREFIX + f'/actions/runs/{run_id}/artifacts?per_page=100')
            if artifacts['total_count'] > 100 or len(artifacts['artifacts']) != artifacts['total_count']:
                raise ValueError('Build artifact inventory is incomplete')
            if eligible_build(run, jobs['jobs'], artifacts['artifacts'], revision):
                selected = run_id
    problems = active_problems
    if latest_failed_build:
        problems.append('Latest main build failed: ' + ', '.join(latest_failed_build['failedPhases']))
    for channel in CHANNELS:
        if channel in MANUAL_CHANNELS:
            continue
        states = channels[channel]
        promoted = states['promoted']
        if promoted is None:
            reason = ('promotion evidence unavailable within the bounded build history'
                      if history['state'] == 'limited' else 'no recorded successful promotion in available build history')
            problems.append(channel + ': ' + reason + '; this does not establish a failed publication.')
        else:
            timestamp = datetime.fromisoformat(promoted['completedAt'].replace('Z', '+00:00'))
            if timestamp.tzinfo is None or timestamp > now + timedelta(minutes=5):
                raise ValueError('Invalid promotion timestamp')
            if now - timestamp >= timedelta(hours=36):
                problems.append(channel + ': latest recorded promotion is at least 36 hours old.')
    release = release_status(version, api, bot)
    decisions = Path(__file__).resolve().parents[2] / 'automation/decisions/releases'
    proposals = []
    for path in decisions.glob('*.json'):
        proposal = load_json(path)
        if proposal.get('kind') == 'release-set' and proposal.get('payload', {}).get('version') == version:
            if path.stem != canonical_hash(proposal):
                raise ValueError('Merged release decision identity mismatch')
            proposals.append(proposal)
    if len(proposals) > 1:
        raise ValueError('Multiple release decisions claim this version; inspect reservations')
    blockers = active_blockers
    if proposals:
        # A decision may be waiting for manual dispatch. Never infer that from
        # absent artifacts alone, or for a draft, existing tag or public product.
        proposal_hash = canonical_hash(proposals[0])
        recorded = release.get('state') == 'recorded' and release.get('proposalHash') == proposal_hash
        release = inspect_publisher(proposals[0], api, routed_runs=routed_publishers,
                                    history_limited=history['state'] == 'limited')
        if recorded and release['state'] == 'not_started' and skipped_publications:
            merge = decision_merge_run(proposal_hash, api)
            if (merge['id'], merge['run_attempt'], merge['head_sha']) in skipped_publications:
                release = {'state': 'awaiting_dispatch',
                           'reason': 'The merged Vintage pair requires manual publication with its proposal hash.'}
        if release['state'] in ('failed', 'partial', 'not_started', 'unknown'):
            problems.append('Release ' + version + ': ' + release['reason'])
        if release['state'] in ('awaiting_dispatch', 'waiting_approval'):
            blockers.append(release['reason'])
    elif release['state'] == 'published':
        release = {'state': 'unknown', 'reason': 'Public release lacks a merged decision for publisher correlation; inspect manually.'}
        problems.append(release['reason'])
    if not proposals:
        if release['state'] == 'unprepared' and selected is None:
            release['reason'] = 'Waiting for both successful same-revision qualifications and preserved ISOs.'
            if MANUAL_CHANNELS.issuperset(CHANNELS):
                blockers.append('Release ' + version + ' requires a manual paired qualification.')
            else:
                problems.append('Release ' + version + ': ' + release['reason'])
        if release['state'] == 'recovery':
            problems.append(release['reason'])
    return {'schema': 1, 'healthy': not problems, 'blockers': blockers, 'problems': problems, 'channels': channels,
            'manualChannels': [channel for channel in channels if channel in MANUAL_CHANNELS],
            'version': version, 'release': release, 'buildRun': selected, 'activeBuilds': active,
            'latestFailedBuild': latest_failed_build, 'buildHistory': history}


def summary(report):
    lines = ['### Delivery health', '', '| Channel | Latest recorded qualification | Latest recorded promotion |', '| --- | --- | --- |']
    def link(run):
        url = f'https://github.com/{REPOSITORY}/actions/runs/{run["runId"]}'
        if 'runAttempt' in run:
            url += f'/attempts/{run["runAttempt"]}'
        return f'[{run["revision"][:12]}]({url})'
    def describe(receipt):
        return f'{link(receipt)} · {receipt["completedAt"][:10]}' if receipt else 'Unobserved in available history'
    for channel, state in report['channels'].items():
        lines.append(f'| {channel} | {describe(state["qualified"])} | {describe(state["promoted"])} |')
    if manual := report.get('manualChannels'):
        names = ', '.join(f'`{channel}`' for channel in manual)
        lines += ['', f'Manual delivery has no promotion deadline for {names}. '
                      'The signed public image audits still have independent freshness checks.']
    if any(channel in report['channels'] for channel in NATIVE_PHASES):
        lines += ['', 'Native production has ended. These results describe historical workflow jobs. '
                      'Current public tag digests are verified separately.']
    revision = report.get('snapshot', {}).get('revision')
    for channel in NATIVE_PHASES:
        if attempt := report['channels'].get(channel, {}).get('latestAttempt'):
            source = ' · source differs from this health run' if revision and attempt['revision'] != revision else ''
            lines.append(f'- `{channel}` latest run {link(attempt)}'
                         f' — {attempt["state"]}, qualification {attempt["qualified"]}, '
                         f'promotion {attempt["promoted"]}{source}.')
    for run in report.get('activeBuilds', []):
        url = 'https://github.com/closure-labs/finite/actions/runs/' + str(run['runId'])
        lines += ['', f'Active main run [{run["runId"]}]({url}): {run["status"]}.']
        lines.extend('- Failed phase: ' + phase for phase in run['failedPhases'])
        lines.extend('- Running phase: ' + phase for phase in run['runningPhases'])
    if run := report.get('latestFailedBuild'):
        url = f'https://github.com/closure-labs/finite/actions/runs/{run["runId"]}/attempts/{run["runAttempt"]}'
        lines += ['', f'Latest completed main build failure was [run {run["runId"]}]({url}) '
                      f'(`{run["event"]}`, revision `{run["revision"][:12]}`).']
    if history := report.get('buildHistory'):
        lines += ['', f'Build history: {history["runs"]} runs across {history["pages"]} pages ({history["state"]}).']
    release = report['release']
    lines += ['', 'Release publication: ' + release['state'] + ' — ' + release['reason'], '']
    if timing := release.get('leadTime'):
        number = timing['pullRequest']
        opened = timedelta(seconds=timing['openToPublishSeconds'])
        merged = timedelta(seconds=timing['mergeToPublishSeconds'])
        lines.append(f'Both signed releases were public {opened} after source PR '
                     f'[#{number}](https://github.com/{REPOSITORY}/pull/{number}) opened and {merged} after it merged.')
    if release.get('runUrl'):
        lines.append('[Publisher run](' + release['runUrl'] + ')')
    if release.get('phase'):
        lines.append('Failing or blocked phase: ' + release['phase'])
    lines.extend('- Informational blocker: ' + blocker for blocker in report.get('blockers', []))
    lines.extend('- ' + problem for problem in report['problems'])
    return '\n'.join(lines) + '\n'


def main():
    if (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or os.environ.get('GITHUB_REF') != 'refs/heads/main'):
        raise ValueError('Delivery health requires trusted hosted main')
    revision = os.environ['GITHUB_SHA']
    target = Path('.bluebuild/delivery-health.json')
    target.parent.mkdir(exist_ok=True)
    target.unlink(missing_ok=True)
    identity = snapshot_identity()
    report = inspect(revision, root_version(), os.environ.get('FINITE_REVIEW_BOT_LOGIN'))
    report = {**report, 'snapshot': identity}
    raw = json.dumps(report, indent=2) + '\n'
    if len(raw.encode()) > 1024 * 1024:
        raise ValueError('Delivery snapshot exceeds size budget')
    temporary = target.with_suffix('.tmp')
    temporary.write_text(raw)
    temporary.replace(target)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
        output.write(summary(report))
    return 0 if report['healthy'] else 1


if __name__ == '__main__':
    sys.exit(main())
