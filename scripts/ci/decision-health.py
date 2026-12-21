#!/usr/bin/env python3
"""Report stale scans and human decisions; never grant or revoke approval."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decision_controller import AUDIT_PROFILES, PUBLISHED_AUDIT, SCAN_PRODUCERS, audit_jobs
from github_api import GitHubReadError, get_json

REPOSITORY = 'closure-labs/finite'
REPOSITORY_ID = 1293375784
TITLE = 'Maintainer decision pipeline health'
MARKER = '<!-- finite-maintainer-decision-health:v1 -->'
DECISION_PATH = re.compile(r'automation/decisions/(?:security|releases)/[0-9a-f]{64}\.json')
AUDIT_MAX_AGE = timedelta(hours=36)
GNOME_WORKFLOW = 'dakota-published-audit.yml'
# PR #775 enabled daily inventory after the December 20 schedule had passed.
GNOME_INVENTORY_START = datetime(2026, 12, 20, 22, 13, 47, tzinfo=timezone.utc)
GNOME_STEPS = ('Verify release provenance and the public signed bootc origin',
               'Retain the checked GNOME inventory')
CONCLUSIONS = ('action_required', 'cancelled', 'failure', 'neutral', 'skipped', 'stale',
               'startup_failure', 'success', 'timed_out')


class HealthError(ValueError):
    pass


def github(endpoint, method='GET', payload=None):
    if method == 'GET':
        try:
            return get_json(endpoint)
        except GitHubReadError as error:
            raise HealthError(str(error)) from error
    command = ['gh', 'api', '--method', method, endpoint]
    if payload is not None:
        command.extend(['--input', '-'])
    try:
        result = subprocess.run(command, input=None if payload is None else json.dumps(payload),
                                capture_output=True, text=True, check=False, timeout=60)
    except subprocess.TimeoutExpired as error:
        raise HealthError('GitHub health API timed out') from error
    if result.returncode:
        raise HealthError('GitHub health API failed: ' + endpoint.split('?')[0])
    if len(result.stdout.encode()) > 4 * 1024 * 1024:
        raise HealthError('GitHub health response exceeds size budget')
    try:
        return json.loads(result.stdout)
    except ValueError as error:
        raise HealthError('Invalid GitHub health API JSON') from error


def collection(api, endpoint, key=None):
    values = []
    for page in range(1, 11):
        response = api(endpoint + ('&' if '?' in endpoint else '?') + f'per_page=100&page={page}')
        if key:
            if not isinstance(response, dict) or key not in response:
                raise HealthError('Invalid GitHub health collection envelope')
            response = response[key]
        if not isinstance(response, list) or len(response) > 100 or any(not isinstance(item, dict) for item in response):
            raise HealthError('Invalid GitHub health collection')
        values.extend(response)
        if len(response) < 100:
            return values
    raise HealthError('GitHub health pagination budget exhausted')


def timestamp(value, now, *, allow_future=False):
    if not isinstance(value, str):
        raise HealthError('Missing health record timestamp')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as error:
        raise HealthError('Invalid health record timestamp') from error
    if parsed.tzinfo is None or (not allow_future and parsed > now + timedelta(minutes=5)):
        raise HealthError('Untrusted health record timestamp')
    return parsed


def number(value):
    if type(value) is not int or value < 1:
        raise HealthError('Invalid GitHub health record identifier')
    return value


def context(repository, bot):
    if (repository != REPOSITORY or os.environ.get('GITHUB_REPOSITORY') != repository
            or os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('GITHUB_REF') != 'refs/heads/main'):
        raise HealthError('Decision health requires trusted hosted main execution')
    if not isinstance(bot, str) or not re.fullmatch(r'[A-Za-z0-9_-]+\[bot\]', bot):
        raise HealthError('FINITE_REVIEW_BOT_LOGIN must identify the configured GitHub App bot')


def published_audit_health(prefix, repository, api, now):
    endpoint = f'{prefix}/actions/workflows/{PUBLISHED_AUDIT}/runs?branch=main&status=completed'
    runs = collection(api, endpoint, 'workflow_runs')
    trusted = []
    for run in runs:
        if (run.get('head_branch') != 'main' or run.get('event') not in SCAN_PRODUCERS[PUBLISHED_AUDIT]
                or run.get('head_repository', {}).get('full_name') != repository):
            continue
        if (run.get('status') != 'completed' or not isinstance(run.get('conclusion'), str)
                or not re.fullmatch(r'[a-z_]+', run['conclusion'])
                or not isinstance(run.get('head_sha'), str) or not re.fullmatch(r'[0-9a-f]{40}', run['head_sha'])):
            raise HealthError('Invalid completed audit run')
        number(run.get('run_attempt'))
        trusted.append((timestamp(run.get('updated_at'), now), number(run.get('id')), run))
    trusted.sort(key=lambda value: (value[0], value[1]), reverse=True)
    latest = trusted[0][2] if trusted else None
    successful = next((value[1] for value in trusted if value[2]['conclusion'] == 'success'), None)
    failures = []
    if latest and latest['conclusion'] != 'success':
        failures.append(f'Latest completed image-security audit #{latest["id"]} concluded {latest["conclusion"]}.')
    evidence = {profile: [] for profile in AUDIT_PROFILES}
    for updated, run_id, run in trusted:
        if run != latest and now - updated >= AUDIT_MAX_AGE:
            break
        # Failed-job reruns can preserve successful siblings from an earlier
        # attempt. Their own completion times still determine freshness.
        jobs = collection(api, f'{prefix}/actions/runs/{run_id}/jobs?filter=all', 'jobs')
        origin = {'runId': run_id, 'runAttempt': run['run_attempt'], 'headSha': run['head_sha']}
        try:
            selected = audit_jobs(origin, jobs, include_previous=True)
        except ValueError as error:
            raise HealthError(str(error)) from error
        for profile in AUDIT_PROFILES:
            if run == latest and profile not in selected:
                failures.append(f'Latest image-security audit #{run_id} has no {profile} job.')
            for job in selected.get(profile, []):
                completed = timestamp(job.get('completed_at'), now) if job.get('completed_at') else updated
                if completed > updated or (job['conclusion'] == 'success' and not job.get('completed_at')):
                    raise HealthError('Published audit job has an invalid completion time')
                evidence[profile].append((completed, job['id'], job))
    profiles = {}
    for profile, observations in evidence.items():
        observations.sort(key=lambda value: (value[0], value[1]), reverse=True)
        job = observations[0][2] if observations else None
        last_success = next((value for value in observations if value[2]['conclusion'] == 'success'), None)
        profiles[profile] = {'latestRun': job['run_id'] if job else None,
                             'latestJob': job['id'] if job else None,
                             'latestConclusion': job['conclusion'] if job else None,
                             'latestSuccessfulRun': last_success[2]['run_id'] if last_success else None,
                             'lastSuccessfulAt': last_success[0].isoformat() if last_success else None}
        if job and job['conclusion'] != 'success':
            failures.append(f'{profile} audit in run #{job["run_id"]} concluded {job["conclusion"]}.')
        if last_success is None:
            failures.append(f'{profile} has no successful trusted audit within 36 hours.')
        elif now - last_success[0] >= AUDIT_MAX_AGE:
            failures.append(f'{profile} has a successful audit in run #{last_success[2]["run_id"]} that is at least 36 hours old.')
    return latest['id'] if latest else None, successful, profiles, failures


def gnome_inventory_problem(prefix, api, run, started, completed, now):
    # Artifacts are listed across all attempts. Filter by the exact upload
    # name and check the producing job's time window without fetching the ZIP.
    name = f'gnome-inventory-{run["id"]}-{run["run_attempt"]}'
    result = api(f'{prefix}/actions/runs/{run["id"]}/artifacts?name={name}&per_page=2')
    artifacts = result.get('artifacts') if isinstance(result, dict) else None
    if (not isinstance(artifacts, list) or type(result.get('total_count')) is not int
            or len(artifacts) != result['total_count'] or len(artifacts) > 1):
        raise HealthError('Invalid or ambiguous GNOME inventory listing')
    missing = 'The scheduled Finite GNOME inventory archive is missing, empty or expired.'
    if not artifacts:
        return missing
    artifact = artifacts[0]
    origin = artifact.get('workflow_run') if isinstance(artifact, dict) else None
    if (not isinstance(origin, dict) or artifact.get('name') != name
            or number(origin.get('id')) != run['id'] or origin.get('head_branch') != run['head_branch']
            or origin.get('head_sha') != run['head_sha']
            or number(origin.get('repository_id')) != run['repository']['id']
            or number(origin.get('head_repository_id')) != run['head_repository']['id']
            or not started <= timestamp(artifact.get('created_at'), now) <= completed):
        raise HealthError('Invalid scheduled GNOME inventory origin')
    number(artifact.get('id'))
    size = artifact.get('size_in_bytes')
    if (type(size) is not int or size < 0 or type(artifact.get('expired')) is not bool
            or not isinstance(artifact.get('digest'), str)
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', artifact['digest'])):
        raise HealthError('Invalid scheduled GNOME inventory metadata')
    expires = timestamp(artifact.get('expires_at'), now, allow_future=True)
    if size == 0 or artifact['expired'] or expires <= now:
        return missing
    return None


def gnome_audit_problem(prefix, repository, api, now):
    """Monitor the scheduled job independently of findings and manual pilot checks."""
    # The first result is the newest scheduled run by creation. Rerunning an
    # older success must not conceal a newer failure.
    result = api(f'{prefix}/actions/workflows/{GNOME_WORKFLOW}/runs?branch=main&event=schedule&status=completed&per_page=1')
    runs = result.get('workflow_runs') if isinstance(result, dict) else None
    if (not isinstance(runs, list) or type(result.get('total_count')) is not int
            or result['total_count'] < 0 or len(runs) != min(1, result['total_count'])):
        raise HealthError('Invalid GNOME audit run listing')
    missing = ('Finite GNOME has no completed daily inventory audit.'
               if now - GNOME_INVENTORY_START >= AUDIT_MAX_AGE else None)
    if not runs:
        return missing
    run = runs[0]
    if (not isinstance(run, dict) or run.get('path') != '.github/workflows/' + GNOME_WORKFLOW
            or run.get('event') != 'schedule' or run.get('head_branch') != 'main'
            or any(not isinstance(run.get(key), dict) or run[key].get('full_name') != repository
                   or number(run[key].get('id')) != REPOSITORY_ID
                   for key in ('repository', 'head_repository'))
            or run.get('status') != 'completed' or run.get('conclusion') not in CONCLUSIONS
            or not isinstance(run.get('head_sha'), str) or not re.fullmatch('[0-9a-f]{40}', run['head_sha'])):
        raise HealthError('Invalid scheduled GNOME audit identity')
    run_id, attempt = number(run.get('id')), number(run.get('run_attempt'))
    created, updated = timestamp(run.get('created_at'), now), timestamp(run.get('updated_at'), now)
    if created > updated:
        raise HealthError('Invalid scheduled GNOME audit timestamps')
    if created < GNOME_INVENTORY_START:
        return missing
    if run['conclusion'] != 'success':
        return f'The latest scheduled Finite GNOME audit concluded {run["conclusion"]}.'

    # The protected workflow has exactly one job. A successful run alone
    # cannot establish that the verification and upload steps actually ran.
    result = api(f'{prefix}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=2')
    jobs = result.get('jobs') if isinstance(result, dict) else None
    if (not isinstance(jobs, list) or type(result.get('total_count')) is not int
            or len(jobs) != result['total_count'] or len(jobs) > 1):
        raise HealthError('Invalid GNOME audit job listing')
    if not jobs:
        return 'The latest scheduled Finite GNOME audit has no audit job.'
    job = jobs[0]
    if (not isinstance(job, dict) or job.get('name') != 'audit' or number(job.get('run_id')) != run_id
            or number(job.get('run_attempt')) != attempt or job.get('head_sha') != run['head_sha']
            or job.get('status') != 'completed' or job.get('conclusion') not in CONCLUSIONS):
        raise HealthError('Invalid scheduled GNOME audit job identity')
    number(job.get('id'))
    if job.get('conclusion') != 'success':
        return 'The scheduled Finite GNOME audit job did not succeed.'
    completed = timestamp(job.get('completed_at'), now)
    if not created <= completed <= updated:
        raise HealthError('Invalid scheduled GNOME audit completion time')
    if now - completed >= AUDIT_MAX_AGE:
        return 'The latest scheduled Finite GNOME audit is at least 36 hours old.'
    steps = job.get('steps')
    if not isinstance(steps, list) or any(not isinstance(step, dict) or not isinstance(step.get('name'), str)
                                          for step in steps):
        raise HealthError('Invalid GNOME audit steps')
    for name in GNOME_STEPS:
        matches = [step for step in steps if step.get('name') == name]
        if len(matches) > 1 or (matches and (matches[0].get('status') != 'completed'
                                             or matches[0].get('conclusion') not in CONCLUSIONS)):
            raise HealthError('Invalid or ambiguous GNOME audit step')
        if not matches or matches[0]['conclusion'] != 'success':
            return 'The scheduled Finite GNOME audit did not verify and retain its package inventory.'
    started = timestamp(job.get('started_at'), now)
    if not created <= started <= completed:
        raise HealthError('Invalid scheduled GNOME audit start time')
    return gnome_inventory_problem(prefix, api, run, started, completed, now)


def inspect(repository, bot, api=github, now=None):
    now = now or datetime.now(timezone.utc)
    prefix = 'repos/' + repository
    latest, successful, profiles, failures = published_audit_health(prefix, repository, api, now)
    image_audit_failed = bool(failures)
    gnome_problem = gnome_audit_problem(prefix, repository, api, now)
    if gnome_problem:
        failures.append(gnome_problem)
    pending = []
    pulls = collection(api, prefix + '/pulls?state=open&base=main')
    for pull in pulls:
        author = pull.get('user', {})
        if author.get('login') != bot or author.get('type') != 'Bot':
            continue
        if (pull.get('base', {}).get('ref') != 'main'
                or pull.get('head', {}).get('repo', {}).get('full_name') != repository):
            continue
        pr = number(pull.get('number'))
        created = timestamp(pull.get('created_at'), now)
        if now - created < timedelta(hours=72):
            continue
        files = collection(api, prefix + f'/pulls/{pr}/files')
        if any(isinstance(entry.get('filename'), str) and DECISION_PATH.fullmatch(entry['filename']) for entry in files):
            pending.append(pr)
    if pending:
        failures.append('Bot decision PRs pending at least 72 hours: ' + ', '.join('#' + str(pr) for pr in sorted(pending)) + '.')
    # Read every required endpoint before creating, updating or closing an issue.
    issues = collection(api, prefix + '/issues?state=open')
    owned = []
    for issue in issues:
        if (issue.get('title') == TITLE and issue.get('user', {}).get('login') == bot
                and issue.get('user', {}).get('type') == 'Bot' and not issue.get('pull_request')
                and isinstance(issue.get('body'), str) and MARKER in issue['body']):
            number(issue.get('number'))
            owned.append(issue)
    owned.sort(key=lambda issue: issue['number'])
    report = {'schema': 1, 'healthy': not failures, 'problems': failures,
              'latestAuditRun': latest, 'latestSuccessfulAuditRun': successful, 'auditProfiles': profiles,
              'imageAuditFailed': image_audit_failed, 'gnomeAuditFailed': bool(gnome_problem),
              'pendingDecisionPRs': sorted(pending)}
    return report, owned


def reconcile(repository, report, issues, api=github):
    prefix = 'repos/' + repository + '/issues'
    if report['healthy']:
        for issue in issues:
            api(prefix + '/' + str(issue['number']), 'PATCH', {'state': 'closed', 'state_reason': 'completed'})
        return
    lines = [MARKER, '', 'The maintainer decision pipeline needs attention.', '']
    lines.extend('- ' + problem for problem in report['problems'])
    lines.append('')
    # Keep GNOME alerts stable across retries and unrelated successful runs.
    if report['gnomeAuditFailed']:
        lines.append(f'[Scheduled GNOME audits](https://github.com/{repository}/actions/workflows/'
                     f'{GNOME_WORKFLOW}?query=event%3Aschedule+branch%3Amain)')
    if report['imageAuditFailed'] and report['latestAuditRun']:
        lines.append(f'[Latest completed audit](https://github.com/{repository}/actions/runs/{report["latestAuditRun"]})')
    for profile, audit in report['auditProfiles'].items():
        if audit['latestJob'] and audit['latestConclusion'] != 'success':
            lines.append(f'[{profile} audit job](https://github.com/{repository}/actions/runs/{audit["latestRun"]}/job/{audit["latestJob"]})')
    for pr in report['pendingDecisionPRs']:
        lines.append(f'[Decision PR #{pr}](https://github.com/{repository}/pull/{pr})')
    lines.extend(['', 'This monitor does not approve, reject or revoke any security finding or release.'])
    body = '\n'.join(lines)
    if not issues:
        api(prefix, 'POST', {'title': TITLE, 'body': body})
    else:
        if issues[0]['body'] != body:
            api(prefix + '/' + str(issues[0]['number']), 'PATCH', {'body': body})
        for duplicate in issues[1:]:
            api(prefix + '/' + str(duplicate['number']), 'PATCH', {'state': 'closed', 'state_reason': 'not_planned'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', default=os.environ.get('GITHUB_REPOSITORY'))
    parser.add_argument('--bot-login', default=os.environ.get('FINITE_REVIEW_BOT_LOGIN'))
    args = parser.parse_args()
    try:
        context(args.repository, args.bot_login)
        report, issues = inspect(args.repository, args.bot_login)
        reconcile(args.repository, report, issues)
    except (HealthError, OSError, KeyError, TypeError, AttributeError) as error:
        print('Decision health failed: ' + str(error), file=sys.stderr)
        return 2
    # Findings belong in the dedicated issue. Keep logs independent of report
    # fields so future metadata additions cannot expose sensitive values.
    if report['healthy']:
        print('Decision pipeline health: healthy')
    else:
        print('Decision pipeline health: needs attention; see the repository health issue')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
