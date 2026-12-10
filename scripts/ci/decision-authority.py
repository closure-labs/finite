#!/usr/bin/env python3
"""Authenticate human decisions against authoritative GitHub PR reviews, not ledger claims."""
import argparse
import base64
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import RLock
from urllib.parse import quote, urlsplit

from github_api import GitHubReadError, read_decider_json
from security_decisions import TechnicalError, canonical_hash, load_json

SHA = re.compile(r'[0-9a-f]{40}')
REPOSITORY = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
EXCEPTION_OWNER = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}(?:/[A-Za-z0-9][A-Za-z0-9-]{0,62})?')
APPROVER_ORG = 'closure-labs'
APPROVER_TEAM = 'super-admins'
APPROVER_TEAM_ID = 20196962
SUBMITTER_TEAM = 'maintainers'
SUBMITTER_TEAM_ID = 20196828
NATIVE_ISO_REVOCATION = 'native-iso-revocation'
DAKOTA_ISO_REVOCATION = 'dakota-iso-revocation'
ISO_REVOCATIONS = frozenset((NATIVE_ISO_REVOCATION, DAKOTA_ISO_REVOCATION))
KINDS = {'security-findings': 'security', 'security-revocation': 'security', 'release-set': 'releases',
         NATIVE_ISO_REVOCATION: 'native-iso', DAKOTA_ISO_REVOCATION: 'dakota-iso'}
DOCUMENT_BYTES = 16 * 1024 * 1024
DOCUMENT_ENTRIES = 64
_documents = ContextVar('immutable_authority_documents', default=None)


@contextmanager
def immutable_documents():
    """Reuse verified immutable bytes only for this reconciliation invocation."""
    token = _documents.set({'values': {}, 'bytes': 0, 'lock': RLock()})
    try:
        yield
    finally:
        _documents.reset(token)


def decode_document(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate proposal key')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite proposal number')))


class AuthorityError(ValueError):
    """No authenticated, currently valid human authority for the proposed operation."""


class HumanDecisionRequired(AuthorityError):
    """GitHub is reachable, but current human authorization is absent or withdrawn."""


def proposal_path(proposal):
    if (not isinstance(proposal, dict) or set(proposal) != {'schema', 'kind', 'payload'}
            or type(proposal['schema']) is not int or proposal['schema'] != 1
            or not isinstance(proposal['payload'], dict)):
        raise AuthorityError('Unsupported decision proposal envelope')
    if proposal['kind'] == 'native-xps-acceptance':
        digest = proposal['payload'].get('digest')
        if not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            raise AuthorityError('Native hardware decision requires an exact candidate digest')
        return 'docs/native-acceptance/' + digest.removeprefix('sha256:') + '.json'
    if proposal['kind'] not in KINDS:
        raise AuthorityError('Unsupported decision proposal envelope')
    return 'automation/decisions/' + KINDS[proposal['kind']] + '/' + canonical_hash(proposal) + '.json'


def github_api(endpoint):
    try:
        return read_decider_json(endpoint)
    except GitHubReadError as error:
        raise AuthorityError(str(error)) from error


def collection(api, endpoint):
    values = []
    for page in range(1, 11):
        response = api(endpoint + ('&' if '?' in endpoint else '?') + f'per_page=100&page={page}')
        if not isinstance(response, list) or len(response) > 100:
            raise AuthorityError('Invalid bounded GitHub collection')
        values.extend(response)
        if len(response) < 100:
            return values
    raise AuthorityError('GitHub authority collection exceeds bounded pagination')


def validate_context(repository, expected_bot):
    if not isinstance(repository, str) or not REPOSITORY.fullmatch(repository):
        raise AuthorityError('Invalid repository')
    if not isinstance(expected_bot, str) or not re.fullmatch(r'[A-Za-z0-9_-]+\[bot\]', expected_bot):
        raise AuthorityError('A configured trusted GitHub App bot login is required')


def _remember_document(binding, raw):
    documents = _documents.get()
    if documents is None:
        return False
    with documents['lock']:
        prior = documents['values'].get(binding)
        if prior is not None and prior != raw:
            raise ValueError('Conflicting immutable proposal bytes')
        if prior is not None:
            return True
        if len(documents['values']) >= DOCUMENT_ENTRIES or documents['bytes'] + len(raw) > DOCUMENT_BYTES:
            return False
        documents['values'][binding] = raw
        documents['bytes'] += len(raw)
        return True


def git_blob_sha(raw):
    return hashlib.sha1(b'blob ' + str(len(raw)).encode('ascii') + b'\0' + raw).hexdigest()


def seed_tree_document(repository, path, revision, entry, local_path):
    """Reuse local bytes only after a complete immutable Git tree authenticated them.

    This stores proposal bytes, never a decision or live authority observation.
    Cache exhaustion retains the original API-read path.
    """
    documents = _documents.get()
    if documents is None:
        return False
    with documents['lock']:
        if len(documents['values']) >= DOCUMENT_ENTRIES or documents['bytes'] >= DOCUMENT_BYTES:
            return False
    if (not REPOSITORY.fullmatch(repository) or not SHA.fullmatch(revision)
            or entry.get('path') != path or entry.get('type') != 'blob' or entry.get('mode') != '100644'
            or type(entry.get('size')) is not int or not 0 < entry['size'] <= 8 * 1024 * 1024
            or not isinstance(entry.get('sha'), str) or not SHA.fullmatch(entry['sha'])):
        raise AuthorityError('Invalid authenticated proposal tree entry')
    source = Path(local_path)
    if source.is_symlink() or not source.is_file():
        raise AuthorityError('Proposal cache requires a regular local source')
    with source.open('rb') as stream:
        raw = stream.read(8 * 1024 * 1024 + 1)
    if len(raw) != entry['size'] or git_blob_sha(raw) != entry['sha']:
        raise AuthorityError('Local proposal differs from authenticated Git tree blob')
    decode_document(raw)
    return _remember_document((repository, path, revision), raw)


def document_at(api, repository, path, revision, *, expected_blob_sha=None):
    if not isinstance(revision, str) or not SHA.fullmatch(revision):
        raise AuthorityError('Content lookup requires immutable commit SHA')
    if expected_blob_sha is not None and (not isinstance(expected_blob_sha, str) or not SHA.fullmatch(expected_blob_sha)):
        raise AuthorityError('Content lookup requires an authenticated Git tree blob SHA')
    documents = _documents.get()
    binding = (repository, path, revision)
    cached = None
    if documents is not None:
        with documents['lock']:
            cached = documents['values'].get(binding)
    if cached is not None:
        if expected_blob_sha is not None and git_blob_sha(cached) != expected_blob_sha:
            raise AuthorityError('Decision proposal blob SHA differs from the authenticated Git tree')
        # Parse fresh objects so a caller cannot mutate another check's input.
        return decode_document(cached)
    content = api(f'repos/{repository}/contents/{quote(path, safe="/")}?ref={revision}')
    if (not isinstance(content, dict) or content.get('type') != 'file'
            or content.get('encoding') not in ('base64', 'none')
            or type(content.get('size')) is not int or not 0 < content['size'] <= 8 * 1024 * 1024
            or not isinstance(content.get('sha'), str) or not SHA.fullmatch(content['sha'])):
        raise AuthorityError('Decision proposal is not a bounded regular Git blob')
    if expected_blob_sha is not None and content['sha'] != expected_blob_sha:
        raise AuthorityError('Decision proposal blob SHA differs from the authenticated Git tree')
    blob = content
    if content['encoding'] == 'none':
        # Contents omits inline data above 1 MiB. Resolve only the exact blob
        # named by immutable-ref metadata; never follow a mutable download URL.
        blob = api(f'repos/{repository}/git/blobs/{content["sha"]}')
        if (not isinstance(blob, dict) or blob.get('sha') != content['sha']
                or type(blob.get('size')) is not int or blob['size'] != content['size']):
            raise AuthorityError('Git blob differs from immutable proposal metadata')
    if blob.get('encoding') != 'base64' or not isinstance(blob.get('content'), str):
        raise AuthorityError('Decision proposal requires encoded Git blob bytes')
    try:
        encoded = blob['content'].replace('\n', '')
        if len(encoded) != 4 * ((content['size'] + 2) // 3):
            raise ValueError('Encoded blob exceeds or differs from declared byte size')
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) != content['size']:
            raise ValueError('Blob size mismatch')
        identity = git_blob_sha(raw)
        if identity != content['sha']:
            raise ValueError('Git blob object SHA differs from authenticated metadata')
        document = decode_document(raw)
        _remember_document(binding, raw)
        return document
    except (ValueError, TypeError) as error:
        raise AuthorityError('Invalid proposal blob') from error


def team_members(api, slug, team_id):
    """A complete visible, pinned team inventory; 404/API errors never mean empty."""
    endpoint = f'orgs/{APPROVER_ORG}/teams/{slug}'
    team = api(endpoint)
    if (not isinstance(team, dict) or type(team.get('id')) is not int
            or team['id'] != team_id or team.get('slug') != slug
            or not isinstance(team.get('organization'), dict) or team['organization'].get('login') != APPROVER_ORG):
        raise AuthorityError('Cannot authenticate pinned team: ' + slug)
    users = collection(api, endpoint + '/members?role=all')
    members, ids = {}, set()
    for user in users:
        if (not isinstance(user, dict) or user.get('type') != 'User'
                or not isinstance(user.get('login'), str) or not re.fullmatch(r'[A-Za-z0-9-]+', user['login'])
                or type(user.get('id')) is not int or user['id'] < 1
                or user['login'].lower() in members or user['id'] in ids):
            raise AuthorityError('Invalid complete membership inventory: ' + slug)
        members[user['login'].lower()] = user['id']
        ids.add(user['id'])
    return members


def approver_members(api):
    return team_members(api, APPROVER_TEAM, APPROVER_TEAM_ID)


def submitter(api, repository, user, expected_bot):
    """Authenticate the App or a current member of either pinned submitting team."""
    if isinstance(user, dict) and user.get('type') == 'Bot':
        return user.get('login') == expected_bot
    if (not isinstance(user, dict) or user.get('type') != 'User'
            or not isinstance(user.get('login'), str) or not re.fullmatch(r'[A-Za-z0-9-]+', user['login'])
            or type(user.get('id')) is not int or user['id'] < 1):
        return False
    login = user['login']
    for slug, team_id in ((APPROVER_TEAM, APPROVER_TEAM_ID), (SUBMITTER_TEAM, SUBMITTER_TEAM_ID)):
        members = team_members(api, slug, team_id)
        if login.lower() not in members:
            continue
        if members[login.lower()] != user['id']:
            raise AuthorityError('Submitter identity differs from current team member')
        membership = api(f'orgs/{APPROVER_ORG}/teams/{slug}/memberships/{login}')
        if (not isinstance(membership, dict) or membership.get('state') not in ('active', 'pending')
                or membership.get('role') not in ('member', 'maintainer')):
            raise AuthorityError('Invalid current submitter membership')
        if membership['state'] != 'active':
            continue
        permission = api(f'repos/{repository}/collaborators/{login}/permission')
        if not isinstance(permission, dict):
            raise AuthorityError('Invalid current submitter permission')
        if permission.get('role_name', permission.get('permission')) not in ('write', 'maintain', 'admin'):
            return False
        if team_members(api, slug, team_id) != members:
            raise AuthorityError('Submitter membership changed during authorization')
        return True
    return False


def eligible(api, repository, user, members=None):
    if not isinstance(user, dict) or user.get('type') != 'User' or not isinstance(user.get('login'), str):
        return False
    login = user['login']
    if (not re.fullmatch(r'[A-Za-z0-9-]+', login)
            or type(user.get('id')) is not int or user['id'] < 1):
        raise AuthorityError('Invalid immutable human reviewer identity')
    members = approver_members(api) if members is None else members
    if login.lower() not in members:
        return False
    if user['id'] != members[login.lower()]:
        raise AuthorityError('Reviewer identity differs from current Super Admins member')
    membership = api(f'orgs/{APPROVER_ORG}/teams/{APPROVER_TEAM}/memberships/{login}')
    if (not isinstance(membership, dict) or membership.get('state') not in ('active', 'pending')
            or membership.get('role') not in ('member', 'maintainer')):
        raise AuthorityError('Invalid current Super Admins membership')
    if membership['state'] != 'active':
        return False
    permission = api(f'repos/{repository}/collaborators/{login}/permission')
    if not isinstance(permission, dict):
        raise AuthorityError('Invalid current reviewer permission')
    # Team membership narrows authority; it never grants repository privileges.
    return permission.get('role_name', permission.get('permission')) in ('maintain', 'admin')


def exception_tracking(lines):
    if len(lines) != 2:
        return None
    owner = lines[0].removeprefix('Exception owner: ')
    remediation = lines[1].removeprefix('Remediation: ')
    if (lines[0] == owner or lines[1] == remediation or not EXCEPTION_OWNER.fullmatch(owner)
            or not re.fullmatch(r'https://[^\s\\<>\x00-\x1f\x7f]{1,2048}', remediation)):
        return None
    try:
        url = urlsplit(remediation)
        if not url.hostname or url.username is not None or url.password is not None:
            return None
    except ValueError:
        return None
    return {'owner': owner, 'remediation': remediation}


def explicit_review_state(body, head, *, kind=None):
    command = body.strip()
    if command == '/decider withdraw ' + head:
        return 'DISMISSED'
    if kind in ISO_REVOCATIONS:
        return 'APPROVED' if body == '/decider revoke-iso ' + head else None
    lines = command.splitlines()
    if lines and lines[0] == '/decider approve ' + head and (
            len(lines) == 1 or exception_tracking(lines[1:]) is not None):
        return 'APPROVED'
    return None


def approval(api, repository, number, head, *, kind=None):
    members = approver_members(api)
    reviews = collection(api, f'repos/{repository}/pulls/{number}/reviews')
    latest = {}
    for review in reviews:
        if (not isinstance(review, dict) or type(review.get('id')) is not int or review['id'] < 1
                or not isinstance(review.get('user'), dict)):
            raise AuthorityError('Invalid authenticated PR review record')
        if review.get('state') == 'COMMENTED':
            # GitHub disallows APPROVE reviews on one's own PR. A human may
            # instead submit an explicit Comment review bound to this exact head.
            body = review.get('body') or ''
            if not isinstance(body, str):
                raise AuthorityError('Invalid authenticated review body')
            if review.get('commit_id') != head:
                continue
            state = explicit_review_state(body, head, kind=kind)
            if state is None:
                continue
            method = 'iso-revocation-comment-review' if kind in ISO_REVOCATIONS else 'comment-review'
            review = {**review, 'state': state, 'approvalMethod': method}
        elif kind in ISO_REVOCATIONS and review.get('state') == 'APPROVED':
            # An ordinary Approve must neither authorize this action nor clear
            # an unresolved changes-requested review for the destructive action.
            continue
        if review.get('state') not in ('APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'):
            continue
        user = review['user']
        if user.get('type') == 'Bot':
            continue
        login, user_id = user.get('login'), user.get('id')
        if (user.get('type') != 'User' or not isinstance(login, str)
                or not re.fullmatch(r'[A-Za-z0-9-]+', login)
                or type(user_id) is not int or user_id < 1):
            raise AuthorityError('Review lacks immutable authenticated human identity')
        if user_id not in latest or latest[user_id]['id'] < review['id']:
            latest[user_id] = review
    accepted = []
    for review in latest.values():
        if not eligible(api, repository, review['user'], members):
            continue
        if review['state'] == 'CHANGES_REQUESTED':
            raise HumanDecisionRequired('Eligible Super Admin has an unresolved changes-requested review')
        if review['state'] == 'APPROVED' and review.get('commit_id') == head:
            accepted.append(review)
    if not accepted:
        if kind in ISO_REVOCATIONS:
            raise HumanDecisionRequired('An active Super Admin with maintain/admin access must submit the exact Comment review '
                                        '/decider revoke-iso ' + head)
        raise HumanDecisionRequired('An active Super Admin with maintain/admin access must approve the exact current proposal PR head')
    selected = sorted(accepted, key=lambda value: value['id'])[-1]
    if approver_members(api) != members:
        raise AuthorityError('Super Admins membership changed during authorization')
    if not eligible(api, repository, selected['user'], members):
        raise HumanDecisionRequired('Selected Super Admin approval is no longer eligible')
    return selected


def verify_proposal(proposal, pr, repository, expected_bot, require_merged=True, github=None,
                    allowed_paths=None):
    """Return API-derived authority; callers separately validate scan/release payload semantics.

    No self-reported PR ID, approver, hash or signature inside a proposal grants authority.
    Current active Super Admins membership and maintain/admin access are required; there is no TTL.
    """
    validate_context(repository, expected_bot)
    path = proposal_path(proposal)
    kind = proposal['kind']
    digest = canonical_hash(proposal)
    if isinstance(pr, bool) or not str(pr).isdigit() or int(pr) < 1:
        raise AuthorityError('Invalid proposal PR number')
    number = int(pr)
    api = github or github_api
    endpoint = f'repos/{repository}/pulls/{number}'
    pull = api(endpoint)
    if not isinstance(pull, dict):
        raise AuthorityError('Invalid PR response')
    head = pull.get('head', {}).get('sha', '')
    author = pull.get('user', {})
    if (pull.get('number') != number or not submitter(api, repository, author, expected_bot)
            or pull.get('base', {}).get('repo', {}).get('full_name') != repository
            or pull.get('head', {}).get('repo', {}).get('full_name') != repository
            or pull.get('base', {}).get('ref') != 'main' or not SHA.fullmatch(head)):
        raise AuthorityError('Proposal must be authored by the configured App, a Maintainer or a Super Admin in this repository targeting main')
    if not pull.get('merged') and (require_merged or pull.get('state') != 'open'):
        raise AuthorityError('Proposal is not in the required merged/open state')
    if kind in ISO_REVOCATIONS and pull.get('merged') is not False and (
            pull.get('merged') is not True or pull.get('state') != 'closed'):
        profile = 'Native' if kind == NATIVE_ISO_REVOCATION else 'Dakota'
        raise AuthorityError(f'{profile} ISO revocation requires a valid open or merged proposal')
    files = collection(api, endpoint + '/files')
    permitted = set(allowed_paths) if allowed_paths is not None else {path}
    if path not in permitted or not files or len(files) != pull.get('changed_files'):
        raise AuthorityError('Incomplete or inconsistent proposal file inventory')
    if any(not isinstance(item, dict) or item.get('filename') not in permitted
           or item.get('status') not in ('added', 'modified') for item in files):
        raise AuthorityError('Proposal changes unexpected, renamed or deleted files')
    if path not in {item['filename'] for item in files}:
        raise AuthorityError('Proposal file was not changed by the approved PR')
    if kind in ISO_REVOCATIONS and (len(files) != 1 or files[0]['status'] != 'added'
                                    or files[0].get('previous_filename')):
        profile = 'Native' if kind == NATIVE_ISO_REVOCATION else 'Dakota'
        raise AuthorityError(f'{profile} ISO revocation requires a single newly added canonical decision file')
    if canonical_hash(document_at(api, repository, path, head)) != digest:
        raise AuthorityError('Local proposal differs from exact reviewed PR head')
    merge = pull.get('merge_commit_sha')
    if pull.get('merged'):
        if not isinstance(merge, str) or not SHA.fullmatch(merge):
            raise AuthorityError('Merged proposal lacks immutable merge provenance')
        if canonical_hash(document_at(api, repository, path, merge)) != digest:
            raise AuthorityError('Merged proposal differs from reviewed proposal')
        main = api(f'repos/{repository}/git/ref/heads/main')
        current = main.get('object', {}).get('sha', '') if isinstance(main, dict) else ''
        if not SHA.fullmatch(current):
            raise AuthorityError('Cannot establish current protected main')
        comparison = api(f'repos/{repository}/compare/{merge}...{current}')
        if not isinstance(comparison, dict) or comparison.get('status') not in ('ahead', 'identical'):
            raise AuthorityError('Proposal merge is not an ancestor of current main')
        if canonical_hash(document_at(api, repository, path, current)) != digest:
            raise AuthorityError('Decision proposal is no longer unchanged on main')
    review = approval(api, repository, number, head, kind=kind)
    # Detect changed proposal heads/merge state while authority was being checked.
    latest = api(endpoint)
    if (not isinstance(latest, dict) or latest.get('head', {}).get('sha') != head
            or latest.get('merged') != pull.get('merged') or latest.get('state') != pull.get('state')
            or latest.get('merge_commit_sha') != merge):
        raise AuthorityError('Proposal PR changed during authorization')
    if latest.get('user') != author or not submitter(api, repository, author, expected_bot):
        raise AuthorityError('Proposal submitter authority changed during authorization')
    if not eligible(api, repository, review['user']):
        raise HumanDecisionRequired('Super Admin approval was withdrawn during authorization')
    receipt = {'schema': 1, 'status': 'authorized', 'repository': repository,
            'proposalHash': digest, 'path': path, 'pullRequest': number,
            'reviewId': review['id'], 'reviewer': review['user']['login'],
            'reviewSubmittedAt': review.get('submitted_at'),
            'approvalMethod': review.get('approvalMethod', 'review'),
            'reviewedHead': head, 'mergeCommit': merge if pull.get('merged') else None,
            'permissionPolicy': 'current-super-admins-and-maintain-or-admin',
            'approverTeam': {'organization': APPROVER_ORG, 'slug': APPROVER_TEAM, 'id': APPROVER_TEAM_ID}}
    body = review.get('body')
    if proposal['kind'] == 'security-findings' and proposal['payload'].get('disposition') == 'accepted' and isinstance(body, str):
        lines = body.strip().splitlines()
        if review.get('approvalMethod') == 'comment-review':
            lines = lines[1:]
        tracking = exception_tracking(lines)
        if tracking is not None:
            receipt['exceptionTracking'] = tracking
    return receipt


def find_origin_pr(proposal, repository, expected_bot, github=None):
    """Derive provenance from GitHub commit/PR association, not self-reported fields."""
    validate_context(repository, expected_bot)
    api = github or github_api
    path = proposal_path(proposal)
    commits = api(f'repos/{repository}/commits?path={quote(path, safe="/")}&sha=main&per_page=1')
    if not isinstance(commits, list) or len(commits) != 1 or not SHA.fullmatch(commits[0].get('sha', '')):
        raise AuthorityError('Cannot establish proposal file history on main')
    commit = commits[0]['sha']
    fallback = False
    try:
        pulls = collection(api, f'repos/{repository}/commits/{commit}/pulls')
    except AuthorityError as error:
        # A separate authoritative API can discover the same exact association.
        # Authentication, malformed responses and semantic failures never fall back.
        if (not isinstance(error.__cause__, GitHubReadError) or not error.__cause__.transient
                or error.__cause__.rate_limited):
            raise
        fallback = True
        print('Commit association reads exhausted; checking bounded native PR inventory', file=sys.stderr)
        pulls = collection(api, f'repos/{repository}/pulls?state=closed&base=main&sort=created&direction=desc')
        pulls = [p for p in pulls if isinstance(p, dict)
                 and isinstance(p.get('head'), dict) and isinstance(p['head'].get('repo'), dict)
                 and p['head']['repo'].get('full_name') == repository
                 and commit in (p['head'].get('sha'), p.get('merge_commit_sha'))]
    candidates = [p for p in pulls if isinstance(p, dict) and p.get('merged_at')
                  and (p.get('user', {}).get('type') == 'User'
                       or (p.get('user', {}).get('type') == 'Bot' and p['user'].get('login') == expected_bot))
                  and p.get('base', {}).get('repo', {}).get('full_name') == repository
                  and p.get('base', {}).get('ref') == 'main']
    if len(candidates) != 1:
        raise AuthorityError('Proposal history has ambiguous or missing merged proposal PR provenance')
    candidate = candidates[0]
    number = candidate.get('number')
    if type(number) is not int or number <= 0:
        raise AuthorityError('Proposal provenance lacks a valid native PR number')
    if fallback:
        current = api(f'repos/{repository}/pulls/{number}')
        if (not isinstance(current, dict) or current.get('number') != number
                or current.get('merged') is not True or current.get('state') != 'closed'
                or current.get('head', {}).get('sha') != candidate['head'].get('sha')
                or current.get('head', {}).get('repo', {}).get('full_name') != repository
                or current.get('merge_commit_sha') != candidate.get('merge_commit_sha')
                or current.get('base', {}).get('ref') != 'main'
                or current.get('base', {}).get('repo', {}).get('full_name') != repository
                or current.get('user') != candidate.get('user')):
            raise AuthorityError('Native PR provenance changed during fallback discovery')
    # Discovery never authorizes a decision. Callers still verify the exact
    # reviewed and merged document, main ancestry, and current human authority.
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--proposal', required=True, type=Path)
    parser.add_argument('--pr', type=int, help='Omit for merged proposals to derive origin through GitHub')
    parser.add_argument('--repository', default=os.environ.get('GITHUB_REPOSITORY'))
    parser.add_argument('--bot-login', default=os.environ.get('FINITE_REVIEW_BOT_LOGIN'))
    parser.add_argument('--allow-open', action='store_true', help='PR/merge-queue check only; never release authorization')
    parser.add_argument('--allow-path', action='append', help='Additional reviewed packet/report paths allowed in this proposal PR')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        proposal = load_json(args.proposal)
        pr = args.pr if args.pr else find_origin_pr(proposal, args.repository, args.bot_login)
        paths = [proposal_path(proposal), *(args.allow_path or [])]
        result = verify_proposal(proposal, pr, args.repository, args.bot_login,
                                 not args.allow_open, allowed_paths=paths)
        code = 0
    except (AuthorityError, TechnicalError, ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as error:
        result, code = {'schema': 1, 'status': 'unauthorized', 'error': str(error)}, 2
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result))
    return code


if __name__ == '__main__':
    sys.exit(main())
