"""Read-only admission for a qualification push, before its reviewed merge."""
from base64 import b64decode
import hashlib
from urllib.parse import quote

import dakota_release_candidate as candidate
import dakota_security as security
from dakota_release_candidate import matches, require
from governed_tree import governed

PINS = {'sources/dakota.json', 'sources/foundation.json'}
PREFIX = 'fix/dakota-qualification/'


class Reader:
    def __init__(self, api):
        self.read = api

    def api(self, endpoint):
        return self.read(f'repos/{candidate.REPOSITORY}/{endpoint}')


def check_pull(pull, revision, branch):
    head, base = pull['head'], pull['base']
    require(pull['state'] == 'open' and pull.get('merged') is False and base['ref'] == 'main'
            and candidate.repository(base['repo']) and candidate.repository(head['repo'])
            and head['sha'] == revision and matches(candidate.COMMIT, revision)
            and head['ref'] == branch and matches(candidate.BRANCH, branch),
            'Expected an open, same-repository qualification PR at the exact push head')


def push(client, revision, branch):
    # Never select a previous green attempt while a retry is running or failed.
    endpoint = (f'actions/workflows/{candidate.WORKFLOW_ID}/runs?event=push&head_sha={revision}'
                f'&branch={quote(branch, safe="")}')
    runs = candidate.inventory(client, endpoint, 'workflow_runs')
    require(len(runs) == 1, 'Expected one qualification push for this exact head. Push a fresh candidate commit.')
    run = runs[0]
    run_id, attempt = run.get('id'), run.get('run_attempt')
    require(type(run_id) is int and run_id > 0 and type(attempt) is int and 1 <= attempt <= 999
            and run.get('workflow_id') == candidate.WORKFLOW_ID, 'Invalid qualification workflow identity')
    candidate.verify_native_run(run, run_id, attempt, candidate.WORKFLOW, 'push', revision, branch)
    return run_id, attempt


def pin(client, tree, path):
    mode, sha = tree[path]
    blob = client.api('git/blobs/' + sha)
    require(mode == '100644' and blob.get('sha') == sha and blob.get('encoding') == 'base64'
            and 0 < blob['size'] <= candidate.MAX_EVIDENCE, 'Invalid qualification pin metadata')
    raw = b64decode(blob['content'].replace('\n', ''), validate=True)
    require(len(raw) == blob['size'] and
            hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest() == sha,
            'Qualification pin differs from its Git blob')
    return candidate.object_json(raw)


def require_current_inputs(reviewed, queued):
    """Fail fast on base drift using the two complete governed-tree snapshots."""
    def inputs(entries):
        # Match checkout_tree's file scope. Directory hashes can change
        # solely because an excluded source-check definition changed.
        return {path: entry for path, entry in entries.items() if entry[0] != 'tree'
                and (path in candidate.INPUTS
                     or (path.startswith(candidate.INPUT_ROOTS) and path not in candidate.NON_PRODUCER_LIB))}

    require(inputs(reviewed) == inputs(queued),
            'Qualification inputs changed on the base. Rebase and qualify the new head.')


def verify(client, pull, target, parent, expected=None):
    revision, branch = pull['head']['sha'], pull['head']['ref']
    check_pull(pull, revision, branch)
    require(matches(candidate.COMMIT, target) and matches(candidate.COMMIT, parent),
            'Expected an exact candidate merge and base')
    run_id, attempt = push(client, revision, branch)
    require(expected is None or (run_id, attempt) == expected, 'A different qualification attempt is current')
    origin = candidate.Origin(run_id, attempt, pull['number'], revision, branch, target)
    run = client.api(f'actions/runs/{run_id}/attempts/{attempt}')
    candidate.verify_native_run(run, run_id, attempt, candidate.WORKFLOW, 'push', revision, branch)
    require(run['workflow_id'] == candidate.WORKFLOW_ID, 'Unexpected qualification producer')

    reviewed = client.api('git/commits/' + revision)
    assembled = client.api('git/commits/' + target)
    require(reviewed['sha'] == revision and assembled['sha'] == target
            and [p['sha'] for p in assembled['parents']] == [parent, revision],
            'Candidate merge must contain the exact qualification head as its second parent')
    tree = candidate.checkout_tree(client, reviewed)
    require(PINS <= tree.keys() and tree == candidate.checkout_tree(client, assembled),
            'Qualification inputs changed on the base. Rebase and qualify the new head.')
    dakota = pin(client, tree, 'sources/dakota.json')
    foundation = pin(client, tree, 'sources/foundation.json')['rev']
    require(matches(candidate.COMMIT, foundation), 'Invalid candidate Foundation pin')
    context, _, qualification, image = candidate.verify_package(client, origin, run)
    options = {}
    if dakota.get('nativeImage') == security.IMAGE:
        # This process runs trusted base code. Read data only from the exact
        # Git blob of the proposed disposition policy, never a PR checkout.
        options['policy'] = (pin(client, tree, security.POLICY) if security.POLICY in tree
                             else {'schema': 1, 'dispositions': []})
    candidate.verify_evidence(client, origin, context, qualification, image, dakota, foundation, **options)
    require(push(client, revision, branch) == (run_id, attempt), 'Qualification changed during verification')
    return {'run': run_id, 'attempt': attempt, 'head': revision}


def route(api, pull, paths, group, *, route_only=False):
    branch = pull['head'].get('ref')
    require(isinstance(branch, str) and branch, 'Missing PR head branch')
    if not branch.startswith(PREFIX):
        require(not (PINS | {security.POLICY}).intersection(paths),
                'Release pins and security reviews require a fix/dakota-qualification/ branch')
        return None
    check_pull(pull, pull['head']['sha'], branch)
    require(any(map(governed, paths)), 'A publishable qualification requires a governed change')
    if group is None:
        # Source checks and qualification run concurrently. Never wait here.
        return None
    parent = group['base_sha']
    require(pull.get('draft') is False and group['head_ref'] ==
            f"refs/heads/gh-readonly-queue/main/pr-{pull['number']}-{parent}",
            'Expected the exact single-PR candidate queue branch')
    if route_only:
        return {'required': True, 'head': pull['head']['sha'], 'branch': branch}
    return verify(Reader(api), pull, group['head_sha'], parent)
