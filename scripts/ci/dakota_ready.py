"""Request human review and opt eligible immutable Finite proposals into the protected queue."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlencode

import dakota_release_candidate as candidate
import dakota_preflight as preflight
import dakota_proposal as proposal
import governed_tree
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


def immutable_inputs(client, run, bot, pull):
    """Recognize only the exact one-commit inventory created by dakota_proposal."""
    branch, head = run['head_branch'], run['head_sha']
    if not matches(proposal.PREFIX + 'inputs-[0-9a-f]{64}', branch):
        return False
    actor = run.get('actor') or {}
    bot_id = actor.get('id')

    def author(user):
        return (isinstance(user, dict) and user.get('type') == 'Bot' and user.get('login') == bot
                and user.get('id') == bot_id)

    require(type(bot_id) is int and bot_id > 0 and author(actor) and author(pull.get('user'))
            and type(pull.get('commits')) is int and pull['commits'] == 1,
            'Only a single bot-authored and bot-pushed proposal is eligible')
    commit = client.api('commits/' + head)
    require(commit['sha'] == head and len(commit['parents']) == 1
            and author(commit.get('author')) and author(commit.get('committer'))
            and commit['commit']['message'] == 'inputs: qualify Finite ' + branch.rsplit('-', 1)[-1][:12],
            'Proposal commit differs from the authenticated bot push')
    files = commit['files']
    paths = governed_tree.changed_paths(files, pull['changed_files'])
    proposal.validate_paths(paths)
    require(all(map(governed_tree.governed, paths)), 'Only inputs subject to exact review can auto-merge')
    tree = candidate.checkout_tree(client, commit['commit'])
    require(proposal.ALLOWED <= tree.keys() and all(tree[path][0] == '100644' for path in proposal.ALLOWED)
            and all(row['status'] == 'modified' and not row.get('previous_filename')
                    and tree[row['filename']][1] == row['sha'] for row in files),
            'Proposal changed an unexpected input or file type')
    # Reconstruct git ls-files --stage exactly as the immutable author does.
    inventory = '\n'.join(f'100644 {tree[path][1]} 0\t{path}' for path in sorted(proposal.ALLOWED))
    require(branch == proposal.PREFIX + 'inputs-' + hashlib.sha256(inventory.encode()).hexdigest(),
            'Proposal inventory differs from its branch identity')
    return preflight.pin(client, tree, 'sources/dakota.json').get('nativeImage') == candidate.FINITE_IMAGE


def trusted_main(env):
    main = env['GITHUB_SHA']
    require(matches(candidate.COMMIT, main)
            and env['GITHUB_WORKFLOW_REF'] == candidate.REPOSITORY + '/.github/workflows/dakota-ready.yml@refs/heads/main'
            and subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True, timeout=15).strip() == main,
            'Readiness requires the exact trusted callback checkout')
    return main


def live_merge(client, pull, target, main):
    # REST base.sha and GraphQL baseRefOid can still name the creation base
    # after main advances. The live test merge must join protected callback
    # main and this exact push, in that order. Never retarget a writer.
    require(matches(candidate.COMMIT, target) and pull['merge_commit_sha'] == target,
            'Draft merge changed since qualification verification')
    commit = client.api('git/commits/' + target)
    require(commit['sha'] == target and [p['sha'] for p in commit['parents']] == [main, pull['head']['sha']],
            'Test merge does not join callback main and the exact qualification head')
    ref = f"pull/{pull['number']}/merge"
    merge = client.api('git/ref/' + ref)
    require(merge.get('ref') == 'refs/' + ref and merge['object']['type'] == 'commit'
            and merge['object']['sha'] == target, 'PR test merge ref changed')
    branch = client.api('branches/main')
    require(branch.get('name') == 'main' and branch.get('protected') is True
            and branch['commit']['sha'] == main, 'Protected main moved after the qualification callback')


def inspect(client, run, bot, env):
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
    main = trusted_main(env)
    preflight.verify(client, pull, target, main, (run['id'], run['run_attempt']))
    live_merge(client, pull, target, main)
    return number, target, immutable_inputs(client, run, bot, pull)


MERGE_STATE = 'baseRef { name target { oid } } potentialMergeCommit { oid }'


def exact_merge(value, main, target):
    return (value.get('baseRef') == {'name': 'main', 'target': {'oid': main}}
            and value.get('potentialMergeCommit') == {'oid': target})


def ready(client, run, bot, number, target, env):
    # The writer consumes only the verified number and commit. It never reads
    # candidate archives or executes files from the candidate checkout.
    require(type(number) is int and number > 0 and matches(candidate.COMMIT, target),
            'Invalid readiness check output')
    require(preflight.push(client, run['head_sha'], run['head_branch']) == (run['id'], run['run_attempt']),
            'Qualification changed before marking ready')
    pull = current_draft(client, number, run, bot)
    if not pull:
        return
    require(matches(r'[A-Za-z0-9_=-]+', pull['node_id']), 'Invalid PR node')
    main = trusted_main(env)
    live_merge(client, pull, target, main)
    # This GitHub mutation has no expectedHeadOid. Check both sides of the
    # mutation. The independent merge-group gate always rechecks the live head.
    query = ('mutation($id: ID!) { markPullRequestReadyForReview(input:{pullRequestId:$id}) '
             '{ pullRequest { id number headRefOid state isDraft ' + MERGE_STATE + ' } } }')
    result = subprocess.run(['gh', 'api', 'graphql', '-f', 'query=' + query, '-f', 'id=' + pull['node_id']],
                            capture_output=True, timeout=60)
    require(result.returncode == 0, 'Could not mark qualification PR ready for human review')
    response = json.loads(result.stdout)
    require(not response.get('errors'), 'GitHub could not confirm readiness')
    value = response['data']['markPullRequestReadyForReview']['pullRequest']
    require(value['id'] == pull['node_id'] and value['number'] == number and value['headRefOid'] == run['head_sha']
            and value['state'] == 'OPEN' and value['isDraft'] is False and exact_merge(value, main, target),
            'PR state changed while marking it ready. Inspect the current head and requalify before queueing.')
    print(f'PR #{number} is ready for human review at {run["head_sha"]}.')
    return True


def protected_queue(client, app_id):
    """Native review count is zero. Both integration-bound checks are essential."""
    rules = client.api('rules/branches/main')
    queues = [rule for rule in rules if rule['type'] == 'merge_queue']
    require(len(queues) == 1 and matches(r'[1-9][0-9]*', app_id), 'Unknown main queue or review App')
    queue = queues[0]['parameters']
    source = queues[0].get('ruleset_id')
    require(type(source) is int and source > 0 and queue.get('grouping_strategy') == 'ALLGREEN'
            and queue.get('merge_method') == 'MERGE'
            and type(queue.get('max_entries_to_merge')) is int and queue['max_entries_to_merge'] == 1
            and type(queue.get('max_entries_to_build')) is int and 1 <= queue['max_entries_to_build'] <= 3,
            'Finite requires a one-at-a-time, all-green merge queue')
    policy = client.api(f'rulesets/{source}')
    # GitHub hides bypass_actors from tokens without ruleset write access.
    # Never request that permission. The full inventory is an administrator
    # audit; separately require this viewer cannot merge as admin below.
    require(policy.get('id') == source and policy.get('target') == 'branch'
            and policy.get('enforcement') == 'active'
            and ('bypass_actors' not in policy or policy['bypass_actors'] == []),
            'Inactive main queue policy or unexpected bypass actor')
    require(any(rule['type'] == 'pull_request' and rule.get('ruleset_id') == source for rule in rules),
            'Main does not require a pull request under the queue ruleset')
    checks = {(check['context'], check.get('integration_id')) for rule in rules
              if rule['type'] == 'required_status_checks' and rule.get('ruleset_id') == source
              for check in rule['parameters']['required_status_checks']}
    require(int(app_id) == 5384448 and {('CI gate', 15368), ('Maintainer decision authority', int(app_id))} <= checks,
            'Required CI or maintainer authority check is missing or bound to another App')


STATE = ('id number state isDraft headRefOid isInMergeQueue '
         'autoMergeRequest { enabledBy { login } } ' + MERGE_STATE)
READ = ('query($id: ID!) { node(id:$id) { ... on PullRequest { ' + STATE +
        ' isMergeQueueEnabled viewerCanEnableAutoMerge viewerCanMergeAsAdmin repository { autoMergeAllowed } } } }')
ENABLE = ('mutation($id: ID!, $head: GitObjectID!) { enablePullRequestAutoMerge(input:{'
          'pullRequestId:$id,expectedHeadOid:$head,mergeMethod:MERGE}) { pullRequest { ' + STATE + ' } } }')


def graphql(query, node, head=None):
    arguments = ['gh', 'api', 'graphql', '-f', 'query=' + query, '-f', 'id=' + node]
    if head is not None:
        arguments.extend(['-f', 'head=' + head])
    result = subprocess.run(arguments, capture_output=True, timeout=60)
    if result.returncode:
        return None
    response = json.loads(result.stdout)
    if not isinstance(response, dict) or response.get('errors'):
        return None
    return response.get('data')


def opt_in(client, run, bot, number, target, env):
    """This job has no approval or direct merge operation, even on a race."""
    main, head = trusted_main(env), run['head_sha']
    require(type(number) is int and number > 0 and matches(candidate.COMMIT, target)
            and bot == env['APP_SLUG'] + '[bot]', 'Queue requires an exact target and Decider identity')
    pull = client.api(f'pulls/{number}')
    if pull.get('merged') is True and pull['head']['sha'] == head:
        print('The reviewed head already merged. No action.')
        return
    preflight.check_pull(pull, head, run['head_branch'])
    node = pull['node_id']
    require(pull['number'] == number and matches(r'[A-Za-z0-9_=-]+', node)
            and pull['draft'] is False
            and pull.get('mergeable') is True and pull['merge_commit_sha'] == target,
            'PR changed after qualification verification')
    if pull.get('auto_merge'):
        print('Auto-merge is already requested. Leaving it unchanged.')
        return
    require(immutable_inputs(client, run, bot, pull), 'Only canonical Finite inputs can opt into auto-merge')
    protected_queue(client, env['FINITE_REVIEW_APP_ID'])
    require(preflight.push(client, head, run['head_branch']) == (run['id'], run['run_attempt']),
            'Qualification changed before auto-merge')
    live_merge(client, pull, target, main)

    request_auto_merge(node, number, head, main, target)


def request_auto_merge(node, number, head, main, target):
    """Opt an exact verified head into GitHub's protected queue once."""
    def exact(value):
        require(isinstance(value, dict) and value.get('id') == node and value.get('number') == number
                and value.get('headRefOid') == head and value.get('state') == 'OPEN' and value.get('isDraft') is False
                and exact_merge(value, main, target),
                'PR head or base changed while requesting auto-merge')
        return value

    current = exact((graphql(READ, node) or {}).get('node'))
    if current.get('isInMergeQueue') is True or current.get('autoMergeRequest'):
        print('A reviewer already queued the PR or requested auto-merge.')
        return
    require(current.get('isInMergeQueue') is False and current.get('isMergeQueueEnabled') is True,
            'The verified PR no longer targets the protected merge queue')
    require(current.get('viewerCanMergeAsAdmin') is False, 'Refusing queue access with unknown or admin merge rights')
    if current['repository'].get('autoMergeAllowed') is not True or current.get('viewerCanEnableAutoMerge') is not True:
        manual(number)
        return
    # Make a single head-bound opt-in. Never fall back to an immediate merge,
    # enqueue mutation, admin bypass, review or a retry on a different head.
    response = graphql(ENABLE, node, head)
    if response:
        result = response['enablePullRequestAutoMerge']['pullRequest']
    else:
        # GitHub can accept a mutation before losing the response, or a
        # reviewer can queue the PR first. Reconcile with one read only.
        result = (graphql(READ, node) or {}).get('node')
    exact(result)
    if result.get('isInMergeQueue') is not True and not result.get('autoMergeRequest'):
        manual(number)
        return
    print(f'Protected auto-merge requested for PR #{number} at {head}. Exact maintainer approval remains required.')


def manual(number):
    print(f'::warning::Auto-merge unavailable or review already complete for PR #{number}. '
          'Inspect its current head and queue state. If still eligible, enqueue manually after exact approval.')


def main():
    run = callback(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()), os.environ)
    bot = os.environ['FINITE_REVIEW_BOT_LOGIN']
    client = preflight.Reader(get_json)
    if sys.argv[1:] == ['verify']:
        verified = inspect(client, run, bot, os.environ)
        if verified:
            number, target, eligible = verified
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                print(f'number={number}\ntarget={target}\neligible={str(eligible).lower()}', file=output)
        else:
            print('No current automated qualification draft for this push.')
    elif sys.argv[1:] == ['ready']:
        if ready(client, run, bot, int(os.environ['VERIFIED_PR']), os.environ['VERIFIED_TARGET'], os.environ):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                print('requested=true', file=output)
    elif sys.argv[1:] == ['queue']:
        try:
            opt_in(client, run, bot, int(os.environ['VERIFIED_PR']), os.environ['VERIFIED_TARGET'], os.environ)
        except (ValueError, RuntimeError, OSError, KeyError, TypeError, subprocess.SubprocessError):
            print('::warning::Auto-merge unavailable or PR changed. Check the current head and qualification. '
                  'If the PR is still eligible, enqueue it manually after exact maintainer approval.')
            raise
    else:
        raise ValueError('Expected verify, ready or queue')


if __name__ == '__main__':
    main()
