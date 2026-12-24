#!/usr/bin/env python3
"""Reject stale PR/queue trees before image work. This check grants no authority."""
import json
import os
from pathlib import Path
import re
import sys

from github_api import get_json
import dependency_update as dependency
from governed_tree import SHA, compare, file_inventory, governed, inventory_snapshot


def inspect(event, env, api=get_json, *, route_only=False):
    repository, target = env['GITHUB_REPOSITORY'], env['GITHUB_SHA']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository) or not SHA.fullmatch(target):
        raise ValueError('Invalid validation repository or SHA')
    reference = None
    if env['GITHUB_EVENT_NAME'] == 'pull_request':
        number, head = event['number'], event['pull_request']['head']['sha']
    elif env['GITHUB_EVENT_NAME'] == 'merge_group':
        group = event['merge_group']
        match = re.fullmatch(r'refs/heads/gh-readonly-queue/main/pr-([1-9][0-9]*)-[0-9a-f]{7,40}', group['head_ref'])
        if not match or group['head_sha'] != target or group['base_ref'] != 'refs/heads/main':
            raise ValueError('Validation requires the exact single-PR main merge group')
        reference = group['head_ref'].removeprefix('refs/')
        if api(f'repos/{repository}/git/ref/{reference}').get('object', {}).get('sha') != target:
            raise ValueError('Merge group was superseded; wait for current queue validation')
        number, head = int(match[1]), None
    else:
        raise ValueError('Preflight supports only PR and merge-group validation')
    if type(number) is not int or number < 1:
        raise ValueError('Invalid validation PR number')
    endpoint = f'repos/{repository}/pulls/{number}'
    pull = api(endpoint)
    snapshot = inventory_snapshot(pull, repository, number)
    if snapshot is None or (head is not None and head != snapshot[0]):
        raise ValueError('PR head moved or target changed; validate and review the current head')
    head, _, count = snapshot
    files, paths = file_inventory(api, endpoint, count)
    author = pull.get('user', {})
    expected_bot = env.get('FINITE_REVIEW_BOT_LOGIN', '')
    if (re.fullmatch(r'[A-Za-z0-9_-]+\[bot\]', expected_bot)
            and isinstance(author, dict) and author.get('type') == 'Bot' and author.get('login') != expected_bot
            and any(governed(path) for path in paths)):
        if dependency.official(pull):
            # Shape/immutable-tree validation only. The trusted App worker
            # separately parses pins and verifies current human authority.
            context = dependency.inspect(api, repository, pull, files)
            dependency.revalidate(api, repository, context)
        else:
            raise ValueError('Governed changes from an unsupported bot submitter: '
                             + str(author.get('login')) + '. Adopt the update in a PR submitted by '
                             + expected_bot + ', a Maintainer or a Super Admin, then review its current head. '
                             'Approval or auto-merge on the original PR cannot change its submitter.')
    group = event['merge_group'] if reference else None
    qualification = None
    check_trees = None
    if repository == 'closure-labs/finite' and route_only:
        from dakota_preflight import require_current_inputs, route
        qualification = route(api, pull, paths, group, route_only=True)
        if qualification:
            check_trees = require_current_inputs
    sensitive = compare(api, repository, target, head, paths, check_trees=check_trees)
    if repository == 'closure-labs/finite' and not route_only:
        # The final gate independently reads the exact commits and receipts.
        from dakota_preflight import route
        qualification = route(api, pull, paths, group)
    latest = api(endpoint)
    if (inventory_snapshot(latest, repository, number) != snapshot
            or latest['head'].get('ref') != pull['head'].get('ref')):
        raise ValueError('PR changed during preflight; validate and review its current head')
    if reference and api(f'repos/{repository}/git/ref/{reference}').get('object', {}).get('sha') != target:
        raise ValueError('Merge group changed during preflight; validate the current queue head')
    return {'schema': 1, 'repository': repository, 'target': target, 'head': head,
            'pullRequest': number, 'governedPaths': sensitive, 'authorizesPublication': False,
            'qualification': qualification}


def require_qualification(result, needs):
    if (needs['impact']['outputs'].get('qualification') != 'true' or needs['checks']['result'] != 'success'
            or not result['qualification'] or 'run' not in result['qualification']):
        raise ValueError('Required qualification, routing or Nix and runtime contracts are missing')


def check_producer(env, api=get_json):
    """Reject an early queue entry without fetching receipts or granting admission."""
    import dakota_release_candidate as candidate
    from dakota_preflight import Reader, push

    source = json.loads(env['QUALIFICATION_SOURCE'])
    if (env['GITHUB_EVENT_NAME'] != 'merge_group' or env['GITHUB_REPOSITORY'] != candidate.REPOSITORY
            or not isinstance(source, dict) or source.get('required') is not True
            or not candidate.matches(candidate.COMMIT, source.get('head'))
            or not candidate.matches(candidate.BRANCH, source.get('branch'))):
        raise ValueError('Expected a routed Finite qualification in the merge queue')
    return push(Reader(api), source['head'], source['branch'])


def main():
    try:
        if sys.argv[1:] == ['--check-producer']:
            print('Wait for the complete qualification push to succeed before queueing the approved head.')
            run, attempt = check_producer(os.environ)
            print(f'Qualification {run}, attempt {attempt} succeeded. The final gate will verify its evidence.')
            return 0
        route_only = sys.argv[1:] == ['--route-only']
        result = inspect(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()), os.environ, route_only=route_only)
        if route_only:
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                print('qualification=' + json.dumps(result['qualification'] is not None), file=output)
                if result['qualification']:
                    print('source=' + json.dumps(result['qualification']), file=output)
        elif sys.argv[1:] == ['--verify-qualification']:
            require_qualification(result, json.loads(os.environ['NEEDS']))
        elif sys.argv[1:]:
            raise ValueError('Unexpected validation preflight arguments')
        print(json.dumps(result))
        return 0
    except (ValueError, KeyError, TypeError, RuntimeError) as error:
        print('Validation preflight failed: ' + str(error), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
