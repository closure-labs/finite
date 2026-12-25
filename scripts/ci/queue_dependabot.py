"""Request protected auto-merge only for the Dependabot head that passed Build Finite."""
import json
import os
from pathlib import Path
from urllib.parse import urlencode

import dakota_ready as queue
from dakota_release_candidate import COMMIT, REPOSITORY, matches, repository, require
from dakota_preflight import Reader
from github_api import get_json


def enqueue(client, run, env):
    head, branch = run['head_sha'], run['head_branch']
    require(run['workflow_id'] == 309269603 and run['path'] == '.github/workflows/build.yml'
            and run['event'] == 'pull_request' and run['status'] == 'completed' and run['conclusion'] == 'success'
            and repository(run['head_repository']) and matches(COMMIT, head) and branch.startswith('dependabot/')
            and type(run['id']) is int and run['id'] > 0, 'Expected successful same-repository Build Finite PR')
    query = urlencode(dict(state='open', base='main', head='closure-labs:' + branch, per_page=2))
    pulls = client.api('pulls?' + query)
    if not pulls:
        return
    require(len(pulls) == 1, 'Ambiguous Dependabot head')
    number = pulls[0]['number']
    require(type(number) is int and number > 0, 'Invalid pull request number')
    pull = client.api(f'pulls/{number}')
    if (pull['state'] != 'open' or pull['draft'] is not False or pull.get('auto_merge')
            or pull['head']['sha'] != head or pull['user']['login'] != 'dependabot[bot]'):
        return
    require(pull['number'] == number and pull['user']['type'] == 'Bot' and pull['head']['ref'] == branch
            and repository(pull['head']['repo']) and repository(pull['base']['repo'])
            and pull['base']['ref'] == 'main' and pull['mergeable'] is True, 'Unexpected PR identity or merge state')
    main, target = env['GITHUB_SHA'], pull['merge_commit_sha']
    queue.protected_queue(client, env['FINITE_REVIEW_APP_ID'])
    queue.live_merge(client, pull, target, main)
    current = client.api(f"actions/runs/{run['id']}")
    require(current['run_attempt'] == run['run_attempt'] and current['head_sha'] == head
            and current['conclusion'] == 'success', 'Validation was superseded')
    queue.request_auto_merge(pull['node_id'], number, head, main, target)


if __name__ == '__main__':
    enqueue(Reader(get_json), json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())['workflow_run'], os.environ)
