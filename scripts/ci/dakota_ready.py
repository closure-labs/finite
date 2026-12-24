"""Mark an authenticated automated qualification draft ready for human review."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlencode

import dakota_release_candidate as candidate
import dakota_preflight as preflight
from dakota_release_candidate import matches, require
from github_api import get_json


def callback(event, env):
    run = event['workflow_run']
    require(env.get('GITHUB_EVENT_NAME') == 'workflow_run' and env.get('GITHUB_REF') == 'refs/heads/main'
            and env.get('GITHUB_REF_PROTECTED') == 'true' and env.get('GITHUB_REPOSITORY') == candidate.REPOSITORY
            and event['action'] == 'completed' and candidate.repository(event['repository'])
            and candidate.repository(run['head_repository']) and run['workflow_id'] == candidate.WORKFLOW_ID
            and run['path'] == candidate.WORKFLOW and run['event'] == 'push' and run['status'] == 'completed'
            and run['conclusion'] == 'success' and matches(candidate.COMMIT, run['head_sha'])
            and matches(candidate.BRANCH, run['head_branch'])
            and all(type(run[field]) is int and run[field] > 0 for field in ('id', 'run_attempt')),
            'Expected a protected main callback for a successful same-repository qualification push')
    return run


def current_draft(client, number, run, bot):
    # A first GET can trigger GitHub's asynchronous test merge calculation.
    for attempt in range(3):
        pull = client.api(f'pulls/{number}')
        if pull.get('mergeable') is not None or pull['state'] != 'open' or attempt == 2:
            break
        time.sleep(3)
    require(pull['number'] == number and matches(r'[A-Za-z0-9_-]+\[bot\]', bot),
            'Invalid candidate PR or Decider identity')
    if (pull['state'] != 'open' or pull['head']['sha'] != run['head_sha'] or pull['draft'] is not True
            or pull['user']['type'] != 'Bot' or pull['user']['login'] != bot):
        return None
    preflight.check_pull(pull, run['head_sha'], run['head_branch'])
    require(pull.get('mergeable') is True and matches(candidate.COMMIT, pull.get('merge_commit_sha'))
            and pull.get('auto_merge') is None, 'Automated draft requires an unambiguous test merge without auto-merge')
    return pull


def inspect(client, run, bot):
    query = urlencode(dict(state='open', base='main', head='closure-labs:' + run['head_branch'], per_page=2))
    pulls = client.api('pulls?' + query)
    require(isinstance(pulls, list) and len(pulls) <= 1, 'Ambiguous qualification draft')
    if not pulls:
        return None
    number = pulls[0]['number']
    require(type(number) is int and number > 0, 'Invalid qualification PR number')
    pull = current_draft(client, number, run, bot)
    if not pull:
        return None
    target = pull['merge_commit_sha']
    preflight.verify(client, pull, target, pull['base']['sha'], (run['id'], run['run_attempt']))
    return number, target


def ready(client, run, bot, number, target):
    # The writer consumes only the verified number and commit. It never reads
    # candidate archives or executes files from the candidate checkout.
    require(type(number) is int and number > 0 and matches(candidate.COMMIT, target),
            'Invalid readiness check output')
    require(preflight.push(client, run['head_sha'], run['head_branch']) == (run['id'], run['run_attempt']),
            'Qualification changed before marking ready')
    pull = current_draft(client, number, run, bot)
    if not pull:
        return
    require(pull['merge_commit_sha'] == target and matches(r'[A-Za-z0-9_=-]+', pull['node_id']),
            'Draft merge changed since qualification verification')
    # This GitHub mutation has no expectedHeadOid. Check both sides of the
    # mutation. The independent merge-group gate always rechecks the live head.
    query = ('mutation($id: ID!) { markPullRequestReadyForReview(input:{pullRequestId:$id}) '
             '{ pullRequest { number headRefOid state isDraft } } }')
    result = subprocess.run(['gh', 'api', 'graphql', '-f', 'query=' + query, '-f', 'id=' + pull['node_id']],
                            capture_output=True, timeout=60)
    require(result.returncode == 0, 'Could not mark qualification PR ready for human review')
    response = json.loads(result.stdout)
    require(not response.get('errors') and response['data']['markPullRequestReadyForReview']['pullRequest'] ==
            {'number': number, 'headRefOid': run['head_sha'], 'state': 'OPEN', 'isDraft': False},
            'PR state changed while marking it ready. Inspect the current head and requalify before queueing.')
    print(f'PR #{number} is ready for human review at {run["head_sha"]}.')


def main():
    run = callback(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()), os.environ)
    bot = os.environ['FINITE_REVIEW_BOT_LOGIN']
    client = preflight.Reader(get_json)
    if sys.argv[1:] == ['verify']:
        verified = inspect(client, run, bot)
        if verified:
            number, target = verified
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                print(f'number={number}\ntarget={target}', file=output)
        else:
            print('No current automated qualification draft for this push.')
    elif sys.argv[1:] == ['ready']:
        ready(client, run, bot, int(os.environ['VERIFIED_PR']), os.environ['VERIFIED_TARGET'])
    else:
        raise ValueError('Expected verify or ready')


if __name__ == '__main__':
    main()
