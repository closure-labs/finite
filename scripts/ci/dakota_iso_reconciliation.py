"""Open and apply the exact post-publication Dakota pilot withdrawal."""
import argparse
from datetime import datetime
import json
import os
import re
import subprocess
import sys

import decision_controller as decisions
from github_api import GitHubReadError
from release_set import GitHubClient
from security_decisions import canonical_hash


REPOSITORY = decisions.REPOSITORY
WORKFLOW = '.github/workflows/dakota-iso-reconciliation.yml'
KIND = decisions.authority.DAKOTA_ISO_REVOCATION
PREFIX = 'automation/decision-dakota-iso-'
LEDGER = 'automation/decisions/dakota-iso/'
PATH = re.compile(re.escape(LEDGER) + r'[0-9a-f]{64}\.json')
HASH = re.compile(r'[0-9a-f]{64}')
TAG = re.compile(r'finite-gnome-pilot-[1-9][0-9]*-[1-9][0-9]*|v[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[1-9][0-9]*(?:-rc\.1)?')
SHA = decisions.authority.SHA


def positive(value):
    return type(value) is int and value > 0


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def inspect_pull(pull, bot, branch):
    if not isinstance(pull, dict):
        raise ValueError('Invalid Dakota withdrawal PR metadata')
    user = pull.get('user') or {}
    head = pull.get('head') or {}
    base = pull.get('base') or {}
    if (not positive(pull.get('number')) or pull.get('state') not in ('open', 'closed')
            or user.get('type') != 'Bot' or user.get('login') != bot
            or head.get('ref') != branch or (head.get('repo') or {}).get('full_name') != REPOSITORY
            or base.get('ref') != 'main' or (base.get('repo') or {}).get('full_name') != REPOSITORY
            or not matches(SHA, head.get('sha'))):
        raise ValueError('Expected an exact Decider-authored Dakota ISO withdrawal proposal')
    return head['sha']


def proposal_body(payload, head):
    tag = payload['tag']
    return '\n'.join([
        '**Merging this PR withdraws the exact public ISO.**',
        '',
        f'- [Exact release](https://github.com/{REPOSITORY}/releases/tag/{tag})',
        f'- ISO SHA-256 `{payload["isoSha256"]}`',
        f'- [Hosted qualification](https://github.com/{REPOSITORY}/actions/runs/{payload["producerRun"]})',
        '',
        'To request withdrawal, submit a GitHub pull request review',
        'with **Comment** selected and only the exact command below.',
        'A current closure-labs/super-admins member with maintain or admin access must submit it.',
        '',
        f'```text\n/decider revoke-iso {head}\n```',
        '',
        'After the protected queue merges the response, Finite withdraws this dedicated release and retains its Git tag.',
    ])


def propose(tag, bot, client):
    from dakota_release_attestation import read_attested_publication
    from dakota_release_transport import live_publication, validate_publication

    if not matches(TAG, tag):
        raise ValueError('Expected an exact Finite ISO release tag')
    payload = read_attested_publication(client, tag)
    if payload is None:
        raise ValueError('Expected an attested public Finite ISO release')
    validate_publication(payload)
    if payload['tag'] != tag:
        raise ValueError('Attested Dakota publication is for another tag')
    live_publication(client, payload)
    decisions.require_live_authority_rule()
    proposal = {'schema': 1, 'kind': KIND, 'payload': payload}
    identity = canonical_hash(proposal)
    path = decisions.authority.proposal_path(proposal)
    branch = PREFIX + identity
    pulls = decisions.collection(f'repos/{REPOSITORY}/pulls?state=all&head=closure-labs:{branch}')
    if pulls:
        existing, = pulls
        if not positive(existing.get('number')):
            raise ValueError('Invalid withdrawal proposal number')
        pull = client.api(f'pulls/{existing["number"]}')
        head = inspect_pull(pull, bot, branch)
        if pull['number'] != existing['number']:
            raise ValueError('Unexpected Dakota withdrawal PR number')
    else:
        decisions.proposal_branch(proposal, path, branch)
        head = client.api('git/ref/heads/' + branch)['object']['sha']
        if not matches(SHA, head):
            raise ValueError('Dakota withdrawal branch lacks an immutable head')
        pull = client.api('pulls', 'POST', {
            'title': 'Withdraw Finite ISO ' + tag,
            'head': branch, 'base': 'main', 'body': proposal_body(payload, head), 'draft': False,
        })
        if inspect_pull(pull, bot, branch) != head:
            raise ValueError('Dakota withdrawal proposal head changed during creation')
    number = pull['number']
    files = decisions.collection(f'repos/{REPOSITORY}/pulls/{number}/files')
    if (len(files) != 1 or files[0].get('filename') != path or files[0].get('status') != 'added'
            or files[0].get('previous_filename')
            or canonical_hash(decisions.authority.document_at(decisions.api, REPOSITORY, path, head)) != identity):
        raise ValueError('Dakota withdrawal must contain only the exact immutable decision')
    if pull['state'] == 'closed':
        if pull.get('merged') is not False:
            raise ValueError('Withdrawal already merged. Retry revoke with its exact PR number')
        # A previously closed hardware PR is also the unique withdrawal record.
        # Restore only this authenticated head. Never replace a changed branch.
        reference = 'refs/heads/' + branch
        ref = client.api('git/ref/heads/' + branch, missing=True)
        if ref is None:
            ref = client.api('git/refs', 'POST', {'ref': reference, 'sha': head})
        if ref.get('ref') != reference or ref.get('object', {}).get('sha') != head:
            raise ValueError('Closed withdrawal branch differs from the verified PR')
        pull = client.api(f'pulls/{number}', 'PATCH', {
            'state': 'open', 'title': 'Withdraw Finite ISO ' + tag, 'body': proposal_body(payload, head),
        })
        if (inspect_pull(pull, bot, branch) != head or pull['number'] != number or pull['state'] != 'open'):
            raise ValueError('Withdrawal PR changed while reopening')
    if not pull.get('auto_merge'):
        subprocess.run(['gh', 'pr', 'merge', str(number), '--auto', '--match-head-commit', head,
                        '--repo', REPOSITORY], check=True, timeout=60)
    return {'status': 'proposal-' + pull['state'], 'pullRequest': number, 'releaseId': payload['releaseId']}


def revocation_authority(proposal, number, bot, head):
    authority = decisions.authority.verify_proposal(proposal, number, REPOSITORY, bot)
    if authority['reviewedHead'] != head or authority['approvalMethod'] != 'iso-revocation-comment-review':
        raise ValueError('Dakota withdrawal requires the exact live revocation response')
    return authority


def release_absent(client, payload):
    return (client.api(f'releases/{payload["releaseId"]}', missing=True) is None
            and client.api('releases/tags/' + payload['tag'], missing=True) is None)


def review_after_publication(authority, release):
    published, reviewed = release.get('published_at'), authority.get('reviewSubmittedAt')
    if not all(isinstance(value, str) for value in (published, reviewed)):
        raise ValueError('Dakota withdrawal requires publication and review timestamps')
    time_format = '%Y-%m-%dT%H:%M:%SZ'
    if datetime.strptime(reviewed, time_format) < datetime.strptime(published, time_format):
        raise ValueError('The Dakota withdrawal response predates publication')


def revoke(number, bot, client, delete_client):
    from dakota_release_attestation import read_attested_publication
    from dakota_release_transport import live_publication, validate_publication

    if not positive(number):
        raise ValueError('Expected an exact merged Dakota withdrawal PR number')
    endpoint = f'repos/{REPOSITORY}/pulls/{number}'
    pull = decisions.api(endpoint)
    if not isinstance(pull, dict):
        raise ValueError('Invalid Dakota withdrawal PR metadata')
    branch = (pull.get('head') or {}).get('ref', '')
    if (pull.get('number') != number or not isinstance(branch, str) or not branch.startswith(PREFIX)
            or not matches(HASH, branch[len(PREFIX):])):
        raise ValueError('Expected a canonical Dakota withdrawal branch')
    head = inspect_pull(pull, bot, branch)
    identity = branch[len(PREFIX):]
    path = LEDGER + identity + '.json'
    proposal = decisions.authority.document_at(decisions.api, REPOSITORY, path, head)
    if (decisions.authority.proposal_path(proposal) != path or proposal['kind'] != KIND
            or canonical_hash(proposal) != identity):
        raise ValueError('Dakota withdrawal differs from the exact named decision')
    payload = validate_publication(proposal['payload'])
    if not matches(TAG, payload['tag']) or not positive(payload['releaseId']):
        raise ValueError('Expected the exact dedicated Dakota pilot release')
    authority = revocation_authority(proposal, number, bot, head)
    attested = read_attested_publication(client, payload['tag'])
    if attested is None:
        if not release_absent(client, payload):
            raise ValueError('An unattested or rebound Dakota release is still available')
        return {'status': 'already-unavailable', 'releaseId': payload['releaseId'], 'authority': authority}
    if attested != payload:
        raise ValueError('Dakota withdrawal differs from the attested protected publication')
    release = live_publication(client, payload)
    authority = revocation_authority(proposal, number, bot, head)
    review_after_publication(authority, release)
    target = f'releases/{payload["releaseId"]}'
    try:
        delete_client.api(target, 'DELETE')
    except (RuntimeError, subprocess.SubprocessError):
        if not release_absent(client, payload):
            raise
    if not release_absent(client, payload):
        raise ValueError('GitHub still serves the exact withdrawn Dakota pilot release')
    from dakota_release_transport import tag_revision
    if client.tag_target(payload['tag']) != tag_revision(payload, payload):
        raise ValueError('Dakota release withdrawal did not retain the exact publication tag')
    return {'status': 'revoked', 'releaseId': payload['releaseId'], 'authority': authority}


def push_proposal(event, revision, bot):
    before = event.get('before')
    repository = event.get('repository') or {}
    if (not matches(SHA, revision) or not matches(SHA, before) or before == '0' * 40
            or event.get('after') != revision or event.get('ref') != 'refs/heads/main'
            or event.get('forced') is not False or repository.get('full_name') != REPOSITORY):
        raise ValueError('Dakota withdrawal requires an exact protected main update')
    comparison = decisions.api(f'repos/{REPOSITORY}/compare/{before}...{revision}')
    files = comparison.get('files')
    if comparison.get('status') != 'ahead' or not isinstance(files, list) or not 0 < len(files) < 300:
        raise ValueError('GitHub did not return the complete protected change inventory')
    changes = [entry for entry in files if matches(PATH, entry.get('filename'))]
    if len(changes) != 1 or changes[0].get('status') != 'added' or changes[0].get('previous_filename'):
        raise ValueError('Protected push must add exactly one Dakota withdrawal proposal')
    path = changes[0]['filename']
    proposal = decisions.authority.document_at(decisions.api, REPOSITORY, path, revision)
    if decisions.authority.proposal_path(proposal) != path or proposal['kind'] != KIND:
        raise ValueError('Protected update did not add the named Dakota withdrawal')
    return decisions.authority.find_origin_pr(proposal, REPOSITORY, bot)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest='operation', required=True)
    subcommands.add_parser('propose').add_argument('--tag', required=True)
    subcommands.add_parser('revoke').add_argument('--pr', type=int)
    args = parser.parse_args()
    decisions.trusted_context()
    if os.environ.get('GITHUB_WORKFLOW_REF') != f'{REPOSITORY}/{WORKFLOW}@refs/heads/main':
        raise ValueError('Expected the protected Dakota ISO reconciliation workflow')
    bot = os.environ.get('FINITE_REVIEW_BOT_LOGIN')
    decisions.authority.validate_context(REPOSITORY, bot)
    event = os.environ.get('GITHUB_EVENT_NAME')
    if args.operation == 'propose':
        if event != 'workflow_dispatch' or os.environ.get('GITHUB_REF_PROTECTED') != 'true':
            raise ValueError('Dakota proposal requires its protected main dispatch')
        result = propose(args.tag, bot, GitHubClient(REPOSITORY))
    else:
        token = os.environ.pop('RELEASE_DELETE_TOKEN', None)
        if not token:
            raise ValueError('Dakota release deletion authority is unavailable')
        if event == 'push' and args.pr is None:
            with open(os.environ['GITHUB_EVENT_PATH']) as source:
                number = push_proposal(json.load(source), os.environ['GITHUB_SHA'], bot)
        elif event == 'workflow_dispatch' and positive(args.pr):
            number = args.pr
        else:
            raise ValueError('Expected a protected Dakota ledger push or exact withdrawal dispatch')
        result = revoke(number, bot, GitHubClient(REPOSITORY), GitHubClient(REPOSITORY, token=token))
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write('## Dakota ISO reconciliation\n\n```json\n')
        summary.write(json.dumps(result, indent=2) + '\n```\n')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, GitHubReadError,
            subprocess.SubprocessError) as error:
        sys.exit(f'Dakota ISO reconciliation stopped: {error}')
