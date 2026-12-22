#!/usr/bin/env python3
"""Reconcile one issue from the protected repository security audit."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

from decision_packets import decode_json
from github_api import GitHubReadError, metadata_operation


REPOSITORY = 'closure-labs/finite'
WORKFLOW = f'{REPOSITORY}/.github/workflows/repository-security.yml@refs/heads/main'
RUNS = f'https://github.com/{REPOSITORY}/actions/runs/'
HISTORY = f'https://github.com/{REPOSITORY}/actions/workflows/repository-security.yml'
ISSUES = f'repos/{REPOSITORY}/issues'
TITLE = 'Repository security settings drift'
MARKER = '<!-- finite-repository-security-audit:v1 -->'
BOT = {'login': 'github-actions[bot]', 'type': 'Bot', 'id': 41898282}
KEY = re.compile(r'[A-Za-z0-9_.-]{1,120}')
REPORT_LIMIT = 64 * 1024
PAGE_LIMIT = 10
DISPLAY_LIMIT = 40
POLICY_DIR = Path(__file__).resolve().parents[2] / 'automation/github'


def complete_pass(report):
    """Only a clean audit has a predictable set of live reads."""
    policy = decode_json((POLICY_DIR / 'repository-security.json').read_bytes())
    rules = decode_json((POLICY_DIR / 'policies/main-merge-queue.json').read_bytes())
    if policy['repository'] != REPOSITORY:
        return False
    prefix = f'repos/{REPOSITORY}'
    ruleset = f"{prefix}/rulesets/{policy['main']['ruleset_id']}"
    expected = {prefix, ruleset, prefix + '/actions/permissions', prefix + '/actions/permissions/selected-actions',
                prefix + '/actions/permissions/workflow', prefix + '/automated-security-fixes',
                prefix + '/vulnerability-alerts'}

    def pages(path, items):
        # API.pages reads through the first short page, even for exact multiples of 100.
        for page in range(1, len(items) // 100 + 2):
            expected.add(f'{path}?per_page=100&page={page}')

    pages(prefix + '/rules/branches/main', rules['rules'])
    pages(prefix + '/environments', policy['environments'])
    for name, env in policy['environments'].items():
        path = prefix + '/environments/' + quote(name, safe='')
        expected.add(path)
        pages(path + '/deployment_protection_rules', env['custom_protection_rules'])
        if env['deployment_branch_policy']['custom_branch_policies']:
            pages(path + '/deployment-branch-policies', env['deployment_branches'])

    exclusions = {'legacy branch protection (effective rulesets checked)',
                  'organization membership and secret access', 'environment secret values'}
    if report['coverage'] == 'partial':
        exclusions.add(f'{ruleset}.bypass_actors: not visible in read-only App mode; '
                       'requires a separate administrator CLI audit')
    return (sorted(report['inspected']) == sorted(expected)
            and isinstance(report.get('excluded'), list) and sorted(report['excluded']) == sorted(exclusions))


def summarize(path, outcome):
    if outcome not in ('success', 'failure'):
        return 'unavailable', []
    try:
        with path.open('rb') as source:
            raw = source.read(REPORT_LIMIT + 1)
        if len(raw) > REPORT_LIMIT:
            return 'unavailable', []
        report = decode_json(raw)
        if (not isinstance(report, dict) or type(report.get('schema')) is not int or report['schema'] != 1
                or report.get('repository') != REPOSITORY or report.get('coverage') not in ('complete', 'partial')
                or report.get('coverageScope') != 'reviewed repository policy' or report.get('unavailable') != []
                or not isinstance(report.get('inspected'), list)
                or f'repos/{REPOSITORY}/actions/permissions/workflow' not in report['inspected']):
            return 'unavailable', []
        drift = report.get('drift')
        if not isinstance(drift, list) or any(not isinstance(key, str) or not KEY.fullmatch(key) for key in drift):
            return 'unavailable', []
        # A genuinely missing environment or changed ruleset alters the drift
        # inventory. Preserve those findings, but never close on missing reads.
        if report.get('status') == 'pass' and outcome == 'success' and not drift and complete_pass(report):
            return 'pass', []
        if report.get('status') == 'drift' and outcome == 'failure' and drift:
            return 'drift', sorted(set(drift))[:DISPLAY_LIMIT]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    return 'unavailable', []


def context(env):
    run = env.get('GITHUB_RUN_ID', '')
    if (env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_REPOSITORY') != REPOSITORY
            or env.get('GITHUB_REF') != 'refs/heads/main' or env.get('GITHUB_WORKFLOW_REF') != WORKFLOW
            or env.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch')
            or not re.fullmatch(r'[1-9][0-9]*', run)):
        raise ValueError('Expected the protected repository security audit workflow')
    return RUNS + run


def report_inputs(state, drift, result):
    keys = drift.split(',') if drift else []
    if (len(keys) > DISPLAY_LIMIT or any(not KEY.fullmatch(key) for key in keys)
            or sorted(set(keys)) != keys or (state == 'drift') != bool(keys)):
        raise ValueError('Malformed protected audit output')
    if result == 'success' and state == 'pass':
        return 'pass', []
    if result == 'failure' and state == 'drift':
        return 'drift', keys
    # A protected failed audit always has an actionable result, even when
    # setup failed before the comparison could produce a report.
    if result == 'failure' and state in ('', 'pass', 'unavailable'):
        return 'unavailable', []
    raise ValueError('Protected audit result does not match its report')


def find_issue(read):
    matches, seen = [], set()
    for page in range(1, PAGE_LIMIT + 1):
        issues = read(f'{ISSUES}?state=all&creator=github-actions%5Bbot%5D&per_page=100&page={page}')
        if not isinstance(issues, list) or len(issues) > 100:
            raise ValueError('Invalid repository security issue page')
        for issue in issues:
            if not isinstance(issue, dict) or type(issue.get('number')) is not int or issue['number'] < 1 or issue['number'] in seen:
                raise ValueError('Invalid or duplicate repository issue identity')
            seen.add(issue['number'])
            user = issue.get('user')
            if (issue.get('title') != TITLE or issue.get('pull_request') is not None or not isinstance(user, dict)
                    or any(user.get(key) != value for key, value in BOT.items())
                    or not isinstance(issue.get('body'), str) or not issue['body'].startswith(MARKER + '\n')):
                continue
            if issue.get('state') not in ('open', 'closed'):
                raise ValueError('Invalid tracked repository security issue state')
            matches.append(issue)
        if len(issues) < 100:
            if len(matches) > 1:
                raise ValueError('Multiple owned repository security issues need manual reconciliation')
            return matches[0] if matches else None
    raise ValueError('Repository security issue lookup exceeded its page limit')


def reconcile(state, keys, run_url, read, write):
    issue = find_issue(read)
    endpoint = f'{ISSUES}/{issue["number"]}' if issue else ISSUES
    if state == 'pass':
        if issue and issue['state'] == 'open':
            write(endpoint, 'PATCH', {'state': 'closed', 'state_reason': 'completed'})
        return
    lines = [MARKER, '']
    if state == 'drift':
        lines += ['The audit found live settings that differ from the reviewed repository security policy.', '',
                  *[f'- `{key}`' for key in keys], '',
                  'Review the audit artifact and reconcile the live settings with `automation/github/repository-security.json`.']
    else:
        lines += ['The repository security audit could not verify the reviewed settings.', '',
                  'Inspect the audit job for configuration, setup, API, or report validation failures.']
    lines += ['', f'[Audit history]({HISTORY})']
    summary = '\n'.join(lines)
    # Keep the run that triggered the last update. Only a well-formed local
    # run link may differ when the reported status and keys are unchanged.
    if issue and issue['state'] == 'open':
        previous, _, link = issue['body'].rpartition('\n')
        if previous == summary and re.fullmatch(re.escape(f'[Run for this update]({RUNS}') + r'[1-9][0-9]*\)', link):
            return
    body = f'{summary}\n[Run for this update]({run_url})'
    if issue is None:
        write(endpoint, 'POST', {'title': TITLE, 'body': body})
    else:
        write(endpoint, 'PATCH', {'body': body, 'state': 'open'})


def write_issue(endpoint, method, data):
    result = subprocess.run(['gh', 'api', '--method', method, endpoint, '--input', '-', '--silent'],
                            input=json.dumps(data), text=True, capture_output=True, timeout=45)
    if result.returncode:
        raise ValueError('GitHub repository security issue update failed')


def main(argv=None, env=os.environ):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest='command', required=True)
    summary = subparsers.add_parser('summarize')
    summary.add_argument('report', type=Path)
    subparsers.add_parser('report')
    args = parser.parse_args(argv)
    run_url = context(env)
    if args.command == 'summarize':
        state, keys = summarize(args.report, env['COMPARE_OUTCOME'])
        with open(env['GITHUB_OUTPUT'], 'a') as output:
            print(f'state={state}', f'drift={",".join(keys)}', sep='\n', file=output)
        return 1 if state == 'unavailable' else 0
    state, keys = report_inputs(env['AUDIT_STATE'], env['AUDIT_DRIFT'], env['AUDIT_RESULT'])
    with metadata_operation(total=120, max_reads=PAGE_LIMIT) as operation:
        reconcile(state, keys, run_url, operation.read, write_issue)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (GitHubReadError, KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'Repository security report failed: {error}', file=sys.stderr)
        sys.exit(2)
