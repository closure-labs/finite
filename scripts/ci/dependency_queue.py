"""Request protected auto-merge for one successfully tested Dependabot head."""
import os
import sys

import dakota_ready as queue
import dependency_update as dependency
from dakota_preflight import Reader
from dakota_release_candidate import COMMIT, matches, require
from github_api import get_json


def process(mode, env, api=get_json):
    number, head = int(env['TARGET_PR']), env['EXPECTED_HEAD']
    repository = env['GITHUB_REPOSITORY']
    require(repository == dependency.REPOSITORY and number > 0 and matches(COMMIT, head),
            'Expected the authenticated Build Finite PR and head')
    client = Reader(api)
    pull = client.api(f'pulls/{number}')
    if (pull.get('state') != 'open' or pull.get('draft') is not False or pull.get('auto_merge')
            or pull['head']['sha'] != head):
        print('The PR is no longer an open, ready, unqueued match. No action.')
        return
    dependency.identity(repository, pull)
    target = pull.get('merge_commit_sha')
    require(pull['number'] == number and pull.get('mergeable') is True and matches(COMMIT, target),
            'Expected a mergeable Dependabot PR with a test merge')
    if mode == 'verify':
        context = dependency.inspect(api, repository, pull)
        dependency.classify(api, context)
        with open(env['GITHUB_OUTPUT'], 'a') as output:
            print('target=' + target, file=output)
        return
    require(mode == 'queue' and env['APP_SLUG'] + '[bot]' == env['FINITE_REVIEW_BOT_LOGIN']
            and target == env['VERIFIED_TARGET'], 'Queue identity or verified merge changed')
    queue.protected_queue(client, env['FINITE_REVIEW_APP_ID'])
    queue.live_merge(client, pull, target, env['GITHUB_SHA'])
    queue.request_auto_merge(pull['node_id'], number, head, env['GITHUB_SHA'], target)


if __name__ == '__main__':
    process(sys.argv[1], os.environ)
