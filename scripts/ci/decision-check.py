#!/usr/bin/env python3
"""Publish App-origin human authority checks using only trusted main code and GitHub metadata."""
import argparse
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlencode

from security_decisions import canonical_hash

SPEC = importlib.util.spec_from_file_location('decision_authority', Path(__file__).with_name('decision-authority.py'))
authority = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(authority)
CHECK_NAME = 'Maintainer decision authority'
COLLECTOR = '.github/workflows/build.yml'
COLLECTOR_ID = 309269603
CONTROLLER = '.github/workflows/decision-authority.yml'
REVIEW_STAMP = 'finite-authority-v1:'
QUEUE = re.compile(r'gh-readonly-queue/main/pr-([1-9][0-9]*)-[0-9a-f]{7,40}')
PROPOSAL = re.compile(r'automation/decisions/(security|releases|native-iso|dakota-iso)/([0-9a-f]{64})\.json')
from governed_tree import changed_paths, compare, governed, tree
import dependency_update as dependency


SECURITY_LEDGER = 'automation/decisions/security'
MAX_LEDGER_RECORDS = 10000
MAX_PROPOSAL_BYTES = 8 * 1024 * 1024
ROOT = Path(__file__).resolve().parents[2]


def queued_security_records(api, repository, target, queued, checked_documents):
    """Read the complete queued ledger, reusing only SHA-bound checkout blobs."""
    from security_admission import payload_scope, retired_acceptances, supersession_fields
    retired = retired_acceptances()
    records = {}
    paths = [path for path in queued if path.startswith(SECURITY_LEDGER + '/')]
    if len(paths) > MAX_LEDGER_RECORDS:
        raise authority.AuthorityError('Merge-group security ledger exceeds bounded record count')
    for parent in ('automation', 'automation/decisions', SECURITY_LEDGER):
        if parent in queued and queued[parent][:2] != ('tree', '040000'):
            raise authority.AuthorityError('Merge-group security ledger parent must be a regular Git tree')
    for path in paths:
        match = PROPOSAL.fullmatch(path)
        kind, mode, blob_sha = queued[path]
        if not match or kind != 'blob' or mode != '100644':
            raise authority.AuthorityError('Merge-group security ledger requires canonical, regular proposal files')
        identity = match[2]
        if identity in retired:
            if blob_sha != retired[identity] or path in checked_documents:
                raise authority.AuthorityError('Retired security acceptance changed or was proposed again')
            continue
        document = checked_documents.get(path)
        if document is None:
            local = ROOT / path
            size = local.stat().st_size if not local.is_symlink() and local.is_file() else 0
            # Keep the immutable cache bounded per record. When the queued
            # blob differs from the trusted checkout, read its immutable ref.
            with authority.immutable_documents():
                if 0 < size <= MAX_PROPOSAL_BYTES:
                    try:
                        authority.seed_tree_document(repository, path, target,
                            {'path': path, 'type': kind, 'mode': mode, 'size': size, 'sha': blob_sha}, local)
                    except authority.AuthorityError:
                        pass
                document = authority.document_at(api, repository, path, target, expected_blob_sha=blob_sha)
        if authority.proposal_path(document) != path:
            raise authority.AuthorityError('Merge-group security record differs from its canonical proposal identity')
        profiles, parents = supersession_fields(document['payload'])
        scope = payload_scope(document['payload'])
        records[identity] = ({(scope, profile) for profile in profiles}, set(parents))
    # Validate every edge before computing leaves. A cross-scope parent
    # would otherwise let an audit hide a live candidate (or vice versa).
    for covered, parents in records.values():
        unknown = parents - records.keys()
        if unknown:
            raise authority.AuthorityError('Security proposal names missing or retired supersession records: '
                                           + ', '.join(sorted(unknown)))
        if any(not covered.intersection(records[parent][0]) for parent in parents):
            raise authority.AuthorityError('Security proposal supersedes an unrelated review scope or profile')
    return records


def security_leaves(records, scope_profile):
    relevant = {identity for identity, (covered, _) in records.items() if scope_profile in covered}
    superseded = {parent for identity in relevant for parent in records[identity][1]}
    return relevant - superseded


def check_security_supersession(api, repository, target, queued, checked_documents):
    proposals = {Path(path).stem for path in checked_documents}
    records = queued_security_records(api, repository, target, queued, checked_documents)
    if not proposals <= records.keys():
        raise authority.AuthorityError('Merge-group security ledger lacks a reviewed proposal')
    prior = {identity: record for identity, record in records.items() if identity not in proposals}
    affected = set()
    for identity in sorted(proposals):
        covered, parents = records[identity]
        affected.update(covered)
        for scope, profile in sorted(covered):
            missing = security_leaves(prior, (scope, profile)) - parents
            if missing:
                raise authority.AuthorityError(
                    f'Security proposal must explicitly supersede current {scope} {profile} decision leaves: '
                    + ', '.join(sorted(missing)) + '. Regenerate the proposal and obtain approval of its new head.')
    for scope, profile in sorted(affected):
        leaves = security_leaves(records, (scope, profile))
        if len(leaves) != 1 or not leaves <= proposals:
            raise authority.AuthorityError(f'Queued security proposals must leave one live {scope} {profile} decision. '
                                           'Combine overlapping proposals and obtain approval of the new head.')


def post_check(repository, sha, conclusion, summary, app_id, api_post=None, *, review_stamp=None):
    if not authority.SHA.fullmatch(sha):
        raise authority.AuthorityError('Check target must be an immutable SHA')
    body = {'name': CHECK_NAME, 'head_sha': sha, 'status': 'completed', 'conclusion': conclusion,
            'output': {'title': CHECK_NAME, 'summary': summary[:60000]}}
    if review_stamp is not None:
        body['external_id'] = review_stamp
    native_run = os.environ.get('GITHUB_RUN_ID', '')
    if re.fullmatch(r'[1-9][0-9]*', native_run) and os.environ.get('GITHUB_REPOSITORY') == repository:
        body['details_url'] = f'https://github.com/{repository}/actions/runs/{native_run}'
    if api_post is None:
        result = subprocess.run(['gh', 'api', '--method', 'POST', f'repos/{repository}/check-runs', '--input', '-'],
                                input=json.dumps(body), text=True, capture_output=True, timeout=60)
        if result.returncode:
            raise authority.AuthorityError('Could not publish App-origin maintainer authority check')
        response = json.loads(result.stdout)
    else:
        response = api_post(f'repos/{repository}/check-runs', body)
    if not isinstance(response, dict) or response.get('app', {}).get('id') != app_id:
        raise authority.AuthorityError('Authority check was not posted by the configured review App')
    return response



def validate_proposal_packet(proposal):
    # Loaded only from the trusted main checkout, never from PR contents.
    from decision_controller import validate_proposal_packet as validate
    return validate(proposal)


def check_pr(repository, number, expected_bot, target_sha=None, github=None):
    api = github or authority.github_api
    endpoint = f'repos/{repository}/pulls/{number}'
    pull = api(endpoint)
    if (not isinstance(pull, dict) or pull.get('number') != number or pull.get('state') != 'open'
            or pull.get('base', {}).get('ref') != 'main'
            or pull.get('base', {}).get('repo', {}).get('full_name') != repository
            or not authority.SHA.fullmatch(pull.get('head', {}).get('sha', ''))):
        raise authority.AuthorityError('PR is not an open main-targeting repository PR')
    head = pull['head']['sha']
    target_sha = target_sha or head
    files = authority.collection(api, endpoint + '/files')
    try:
        paths = changed_paths(files, pull.get('changed_files'))
    except ValueError as error:
        raise authority.AuthorityError(str(error)) from error
    sensitive = sorted(path for path in paths if governed(path))
    proposals = sorted(path for path in paths if PROPOSAL.fullmatch(path))
    dependency_context = None
    if sensitive:
        if not authority.submitter(api, repository, pull.get('user'), expected_bot):
            if not dependency.official(pull):
                raise authority.AuthorityError('Governed PR submitter must be the configured App, a Maintainer or a Super Admin')
            dependency_context = dependency.inspect(api, repository, pull, files)
            dependency.classify(api, dependency_context)
        # Each proposal verifier authenticates this exact PR/head itself.
        # Governed changes without proposals still need their own review check.
        if not proposals:
            authority.approval(api, repository, number, head)
        for path in proposals:
            proposal = authority.document_at(api, repository, path, head)
            if authority.proposal_path(proposal) != path:
                raise authority.AuthorityError('Proposal filename does not match canonical document hash')
            authority.verify_proposal(proposal, number, repository, expected_bot,
                                      require_merged=False, github=api, allowed_paths=proposals)
            validate_proposal_packet(proposal)
        if any(path.startswith('automation/decisions/') and not PROPOSAL.fullmatch(path) for path in paths):
            raise authority.AuthorityError('Decision ledger permits only immutable canonical proposal paths')
    if target_sha != head:
        security = {}
        has_security = any(path.startswith(SECURITY_LEDGER + '/') for path in proposals)
        try:
            queued = tree(api, repository, target_sha) if has_security else None
            compare(api, repository, target_sha, head, paths, queued=queued)
        except ValueError as error:
            raise authority.AuthorityError(str(error)) from error
        for path in proposals:
            blob_sha = queued[path][2] if queued is not None else None
            document = authority.document_at(api, repository, path, target_sha, expected_blob_sha=blob_sha)
            reviewed = authority.document_at(api, repository, path, head, expected_blob_sha=blob_sha)
            if canonical_hash(document) != canonical_hash(reviewed):
                raise authority.AuthorityError('Merge-group proposal differs from exact approved PR head')
            if path.startswith(SECURITY_LEDGER + '/'):
                security[path] = document
        if security:
            check_security_supersession(api, repository, target_sha, queued, security)
    latest = api(endpoint)
    if (latest.get('head', {}).get('sha') != head or latest.get('state') != 'open'
            or latest.get('user') != pull.get('user')):
        raise authority.AuthorityError('PR changed while authority was being evaluated')
    if dependency_context is not None:
        dependency.revalidate(api, repository, dependency_context)
        authority.approval(api, repository, number, head)
    elif sensitive and not authority.submitter(api, repository, latest.get('user'), expected_bot):
        raise authority.AuthorityError('Governed PR submitter authority changed during authorization')
    return {'pullRequest': number, 'head': head, 'target': target_sha,
            'governedPaths': sensitive, 'status': 'authorized' if sensitive else 'not-required'}


def collector_targets(run, repository, github=None):
    api = github or authority.github_api
    if (not isinstance(run, dict) or run.get('path') != COLLECTOR
            or run.get('repository', {}).get('full_name') != repository
            or run.get('status') != 'completed' or run.get('conclusion') != 'success'
            or run.get('event') not in ('pull_request_review', 'merge_group')
            or not authority.SHA.fullmatch(run.get('head_sha', ''))):
        raise authority.AuthorityError('Untrusted or incomplete decision-event collector run')
    if run['event'] == 'merge_group':
        match = QUEUE.fullmatch(run.get('head_branch', ''))
        if not match:
            raise authority.AuthorityError('Merge queue requires strict single-PR main queue identity')
        branch = api(f'repos/{repository}/git/ref/heads/{run["head_branch"]}')
        if branch.get('object', {}).get('sha') != run['head_sha']:
            raise authority.AuthorityError('Collector merge-group SHA is no longer the exact queue ref')
        return [(int(match[1]), run['head_sha'])]
    pulls = run.get('pull_requests', [])
    if not isinstance(pulls, list):
        raise authority.AuthorityError('Invalid collector PR metadata')
    lookup_source = not pulls
    if lookup_source:
        # A review run for a fork may omit pull_requests. Match only its native
        # branch and repository rather than rechecking every open PR.
        source = run.get('head_repository') or {}
        source_name, branch = source.get('full_name'), run.get('head_branch')
        if (not isinstance(source_name, str) or not authority.REPOSITORY.fullmatch(source_name)
                or not isinstance(branch, str) or not branch):
            raise authority.AuthorityError('Review event lacks its native source repository or branch')
        query = urlencode({'state': 'open', 'base': 'main', 'head': source_name.split('/')[0] + ':' + branch})
        pulls = authority.collection(api, f'repos/{repository}/pulls?{query}')
    targets = []
    for pull in pulls:
        if not isinstance(pull, dict) or type(pull.get('number')) is not int or pull['number'] < 1:
            raise authority.AuthorityError('Invalid collector PR identity')
        live = api(f'repos/{repository}/pulls/{pull["number"]}')
        if live.get('state') != 'open' or live.get('base', {}).get('ref') != 'main':
            continue
        if lookup_source:
            head = live.get('head', {})
            if (head.get('sha') != run['head_sha'] or head.get('ref') != branch
                    or (head.get('repo') or {}).get('full_name') != source_name):
                continue
        targets.append((pull['number'], None))
        targets.extend((pull['number'], sha) for sha in queue_targets(api, repository, pull['number']))
    return sorted(set(targets), key=lambda item: (item[0], item[1] or ''))


def pr_build_source(api, repository, run_id, run):
    """Bind a same-repository PR completion to one native Build Finite attempt."""
    if (repository != dependency.REPOSITORY or os.environ.get('GITHUB_REPOSITORY') != repository
            or os.environ.get('GITHUB_EVENT_NAME') != 'workflow_run'
            or os.environ.get('GITHUB_WORKFLOW_REF') != f'{repository}/{CONTROLLER}@refs/heads/main'
            or os.environ.get('GITHUB_REF') != 'refs/heads/main'):
        raise authority.AuthorityError('PR build recovery requires the trusted main workflow')
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    trigger = event['workflow_run']
    for repo in (event['repository'], trigger['head_repository'], run['repository'], run['head_repository']):
        if (not isinstance(repo, dict) or repo.get('full_name') != repository
                or repo.get('id') != dependency.REPOSITORY_ID):
            raise authority.AuthorityError('PR build recovery requires the same native repository')
    if (event.get('action') != 'completed' or trigger.get('status') != 'completed'
            or trigger.get('conclusion') != 'success' or trigger.get('event') != 'pull_request'
            or trigger.get('id') != run_id or trigger.get('workflow_id') != COLLECTOR_ID
            or trigger.get('path') != COLLECTOR or not authority.SHA.fullmatch(trigger.get('head_sha', ''))
            or type(trigger.get('run_attempt')) is not int or trigger['run_attempt'] < 1
            or not isinstance(trigger.get('head_branch'), str) or not trigger['head_branch']):
        raise authority.AuthorityError('Invalid PR build completion')
    # A newer attempt or closed PR can supersede an already delivered event.
    if any(run.get(key) != trigger[key] for key in ('id', 'workflow_id', 'path', 'run_attempt', 'event',
                                                   'status', 'conclusion', 'head_sha', 'head_branch')):
        return None
    pulls = run.get('pull_requests')
    if not isinstance(pulls, list) or len(pulls) != 1:
        return None  # Never search by branch or commit for this fallback.
    source = pulls[0]
    if (not isinstance(source, dict) or type(source.get('number')) is not int or source['number'] < 1
            or type(source.get('id')) is not int or source['id'] < 1
            or source['base']['ref'] != 'main' or not authority.SHA.fullmatch(source['base']['sha'])
            or source['head']['sha'] != run['head_sha'] or source['head']['ref'] != run['head_branch']
            or any(source[side]['repo']['id'] != dependency.REPOSITORY_ID for side in ('base', 'head'))):
        return None
    # The REST run association is required. A webhook association, if present,
    # must agree with it even if the PR was retargeted while the run finished.
    linked = trigger.get('pull_requests', [])
    if (not isinstance(linked, list) or len(linked) > 1
            or (linked and not same_build_source(source, linked[0]))):
        return None
    workflow = api(f'repos/{repository}/actions/workflows/build.yml')
    if workflow.get('id') != COLLECTOR_ID or workflow.get('path') != COLLECTOR or workflow.get('state') != 'active':
        raise authority.AuthorityError('PR build workflow is no longer active at its trusted path')
    return source


def same_build_source(source, pull):
    return (isinstance(pull, dict) and pull.get('number') == source['number'] and pull.get('id') == source['id']
            and all(pull[side]['repo']['id'] == dependency.REPOSITORY_ID
                    and pull[side]['ref'] == source[side]['ref'] and pull[side]['sha'] == source[side]['sha']
                    for side in ('base', 'head')))


def current_build_pull(source, pull):
    return (same_build_source(source, pull) and pull.get('state') == 'open'
            and all(pull[side]['repo']['full_name'] == dependency.REPOSITORY for side in ('base', 'head')))


def resolve_targets(repository, run_id, github=None, *, app_id=None):
    """Resolve bounded worker identities from authenticated native metadata."""
    if (not isinstance(repository, str) or not authority.REPOSITORY.fullmatch(repository)
            or type(run_id) is not int or run_id < 1):
        raise authority.AuthorityError('Invalid collector discovery context')
    api = github or authority.github_api
    run = api(f'repos/{repository}/actions/runs/{run_id}')
    if run.get('event') == 'pull_request':
        if type(app_id) is not int or app_id < 1:
            raise authority.AuthorityError('PR build recovery requires the configured review App ID')
        source = pr_build_source(api, repository, run_id, run)
        if not source or not current_build_pull(source, api(f'repos/{repository}/pulls/{source["number"]}')):
            return {'include': []}
        number, head = source['number'], source['head']['sha']
        fingerprint = review_fingerprint(api, repository, number, head)
        if not stale_review_check(api, repository, head, app_id, fingerprint, datetime.now(timezone.utc), grace=False):
            return {'include': []}
        return {'include': [{'number': number, 'head': head, 'target': head}]}
    targets = []
    for number, target in collector_targets(run, repository, api):
        pull = api(f'repos/{repository}/pulls/{number}')
        head = pull.get('head', {}).get('sha')
        if pull.get('state') != 'open' or pull.get('base', {}).get('ref') != 'main':
            continue
        if pull.get('number') != number or not isinstance(head, str) or not authority.SHA.fullmatch(head):
            raise authority.AuthorityError('Discovery lacks an immutable PR head')
        targets.append({'number': number, 'head': head, 'target': target or head})
    if len(targets) > 64:
        raise authority.AuthorityError('Authority worker inventory exceeds bounded matrix')
    return {'include': targets}


def review_fingerprint(api, repository, number, head):
    """Hash relevant native review state; the digest is observation, not authority."""
    rows = []
    for review in authority.collection(api, f'repos/{repository}/pulls/{number}/reviews'):
        if (not isinstance(review, dict) or type(review.get('id')) is not int or review['id'] < 1
                or not isinstance(review.get('user'), dict)):
            raise authority.AuthorityError('Invalid review snapshot')
        state, user = review.get('state'), review['user']
        command = None
        if state == 'COMMENTED':
            body = review.get('body') or ''
            if not isinstance(body, str):
                raise authority.AuthorityError('Invalid review snapshot body')
            command = body.strip()
            if authority.explicit_review_state(command, head) is None:
                # The same exact withdrawal command applies to both ISO ledgers.
                if authority.explicit_review_state(body, head, kind=authority.NATIVE_ISO_REVOCATION) is None:
                    continue
                command = body
        elif state not in ('APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'):
            continue
        if user.get('type') == 'Bot':
            continue
        rows.append({'id': review['id'], 'state': state, 'commit': review.get('commit_id'),
                     'user': {key: user.get(key) for key in ('id', 'login', 'type')}, 'command': command})
    if len({row['id'] for row in rows}) != len(rows):
        raise authority.AuthorityError('Duplicate review snapshot ID')
    return canonical_hash({'head': head, 'reviews': sorted(rows, key=lambda row: row['id'])})


def recovery_origin(api, repository, run_id, event=None):
    if (not isinstance(repository, str) or not authority.REPOSITORY.fullmatch(repository)
            or type(run_id) is not int or run_id < 1):
        raise authority.AuthorityError('Invalid approval recovery identity')
    run = api(f'repos/{repository}/actions/runs/{run_id}')
    if (run.get('id') != run_id or run.get('path') != CONTROLLER
            or run.get('repository', {}).get('full_name') != repository
            or run.get('status') != 'in_progress'
            or (run.get('event') != 'pull_request_target' and
                (run.get('head_repository', {}).get('full_name') != repository
                 or run.get('head_branch') != 'main'))
            or run.get('event') not in ('schedule', 'workflow_dispatch', 'pull_request_target')
            or not authority.SHA.fullmatch(run.get('head_sha', ''))
            or type(run.get('run_attempt')) is not int or run['run_attempt'] < 1):
        raise authority.AuthorityError('Recovery requires its active native trusted-main workflow')
    if run['event'] == 'pull_request_target':
        if event is None:
            event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
        pr = event.get('pull_request', {})
        head = pr.get('head', {})
        if (event.get('action') not in ('opened', 'synchronize', 'reopened', 'ready_for_review', 'edited')
                or (event.get('action') == 'edited' and not isinstance(
                    event.get('changes', {}).get('base', {}).get('ref', {}).get('from'), str))
                or (event.get('action') == 'edited' and not
                    event.get('changes', {}).get('base', {}).get('ref', {}).get('from'))
                or type(event.get('number')) is not int or event['number'] < 1
                or pr.get('number') != event['number']
                or event.get('repository', {}).get('full_name') != repository
                or pr.get('base', {}).get('repo', {}).get('full_name') != repository
                or pr.get('base', {}).get('ref') != 'main'
                or head.get('sha') != run['head_sha'] or head.get('ref') != run.get('head_branch')
                or head.get('repo', {}).get('full_name') != run.get('head_repository', {}).get('full_name')):
            raise authority.AuthorityError('Target event differs from native repository PR source')
    return run


def queue_targets(api, repository, number):
    refs = api(f'repos/{repository}/git/matching-refs/heads/gh-readonly-queue/main/pr-{number}-')
    if not isinstance(refs, list) or len(refs) > 16:
        raise authority.AuthorityError('Invalid bounded current queue inventory')
    targets = []
    for ref in refs:
        name = ref.get('ref', '').removeprefix('refs/heads/')
        match = QUEUE.fullmatch(name)
        sha = ref.get('object', {}).get('sha')
        if (not match or int(match[1]) != number or not isinstance(sha, str)
                or not authority.SHA.fullmatch(sha) or ref.get('object', {}).get('type') != 'commit'):
            raise authority.AuthorityError('Invalid current queue ref')
        targets.append(sha)
    return sorted(set(targets))


def stale_review_check(api, repository, target, app_id, fingerprint, now, *, force=False, grace=True):
    if force:
        return True
    document = api(f'repos/{repository}/commits/{target}/check-runs?check_name=Maintainer%20decision%20authority&filter=latest&per_page=100')
    values = document.get('check_runs')
    if (not isinstance(values, list) or type(document.get('total_count')) is not int
            or document['total_count'] != len(values) or len(values) > 100):
        raise authority.AuthorityError('Incomplete bounded authority check inventory')
    own = [row for row in values if row.get('app', {}).get('id') == app_id]
    if not own:
        return True
    if any(type(row.get('id')) is not int or row['id'] < 1 or row.get('head_sha') != target
           or row.get('name') != CHECK_NAME for row in own):
        raise authority.AuthorityError('Authority check differs from native target')
    check = max(own, key=lambda row: row['id'])
    stamp = check.get('external_id') or ''
    fresh = stamp in {REVIEW_STAMP + fingerprint + ':' + state for state in
                     ('success', 'review-required', 'invalid')}
    expected_conclusion = 'success' if stamp.endswith(':success') else 'failure'
    value = check.get('completed_at') or check.get('started_at')
    if value:
        observed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if observed.tzinfo is None or observed > now:
            raise authority.AuthorityError('Invalid native authority check timestamp')
        # Review stamps do not include team/permission changes. Revalidate
        # live authority periodically even when the exact review is unchanged.
        if (fresh and check.get('status') == 'completed' and check.get('conclusion') == expected_conclusion
                and now - observed < timedelta(minutes=10)):
            return False
        # Give ordinary event workers time to finish before scheduled recovery.
        if grace and now - observed < timedelta(minutes=2):
            return False
    return True


def recovery_targets(repository, run_id, app_id, github=None, *, number=None, now=None, event=None):
    api = github or authority.github_api
    origin = recovery_origin(api, repository, run_id, event)
    if type(app_id) is not int or app_id < 1:
        raise authority.AuthorityError('Recovery requires the configured review App ID')
    manual = origin['event'] in ('workflow_dispatch', 'pull_request_target')
    if manual and (type(number) is not int or number < 1):
        raise authority.AuthorityError('Manual approval recheck requires one PR number')
    if not manual and number is not None:
        raise authority.AuthorityError('Scheduled recovery selects native open PRs only')
    if origin['event'] == 'pull_request_target':
        if event is None:
            event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
        if event['number'] != number:
            raise authority.AuthorityError('Target discovery differs from event PR')
    pulls = ([{'number': number}] if manual else
             authority.collection(api, f'repos/{repository}/pulls?state=open&base=main'))
    if len(pulls) > 64:
        raise authority.AuthorityError('Approval recovery PR inventory exceeds bounded matrix')
    now = now or datetime.now(timezone.utc)
    targets = []
    for item in pulls:
        pr = item.get('number')
        if type(pr) is not int or pr < 1:
            raise authority.AuthorityError('Invalid recovery PR inventory')
        current = api(f'repos/{repository}/pulls/{pr}')
        if current.get('state') != 'open' or current.get('base', {}).get('ref') != 'main':
            if manual:
                raise authority.AuthorityError('Manual recheck requires an open main-targeting PR')
            continue
        head = current.get('head', {}).get('sha')
        if (current.get('number') != pr or current.get('base', {}).get('repo', {}).get('full_name') != repository
                or not isinstance(head, str) or not authority.SHA.fullmatch(head)):
            raise authority.AuthorityError('Recovery lacks a current native PR head')
        fingerprint = review_fingerprint(api, repository, pr, head)
        for target in sorted({head, *queue_targets(api, repository, pr)}):
            if stale_review_check(api, repository, target, app_id, fingerprint, now, force=manual):
                targets.append({'number': pr, 'head': head, 'target': target})
    if len(targets) > 64:
        raise authority.AuthorityError('Approval recovery target bound exceeded')
    return {'include': targets}


def run_checks(repository, run_id, expected_bot, app_id, github=None, api_post=None, *, expected=None, recovery=False):
    authority.validate_context(repository, expected_bot)
    if type(run_id) is not int or run_id < 1 or type(app_id) is not int or app_id < 1:
        raise authority.AuthorityError('Invalid collector run or review App ID')
    api = github or authority.github_api
    run = api(f'repos/{repository}/actions/runs/{run_id}')
    outcomes = []
    source = None
    if recovery:
        recovery_origin(api, repository, run_id)
        if expected is None:
            raise authority.AuthorityError('Recovery worker requires exact discovered target')
        number, head, target = expected
        targets = [(number, None if target == head else target)]
    elif run.get('event') == 'pull_request':
        source = pr_build_source(api, repository, run_id, run)
        if source is None:
            return {'schema': 1, 'collectorRun': run_id, 'checks': []}
        if expected != (source['number'], run['head_sha'], run['head_sha']):
            raise authority.AuthorityError('Worker differs from exact PR build head')
        targets = [(source['number'], None)]
    else:
        targets = collector_targets(run, repository, api)
    if expected is not None:
        number, head, target = expected
        selected = (number, target if target != head or run['event'] == 'merge_group' else None)
        if (type(number) is not int or number < 1 or not isinstance(head, str)
                or not authority.SHA.fullmatch(head) or not isinstance(target, str)
                or not authority.SHA.fullmatch(target) or selected not in targets):
            raise authority.AuthorityError('Worker differs from authenticated collector targets')
        targets = [selected]
    for number, target in targets:
        pull = api(f'repos/{repository}/pulls/{number}')
        sha = target or pull.get('head', {}).get('sha', '')
        if expected is not None and (pull.get('state') != 'open'
                or pull.get('base', {}).get('ref') != 'main' or pull.get('head', {}).get('sha') != expected[1]
                or (source and not current_build_pull(source, pull))):
            outcomes.append({'pullRequest': number, 'target': expected[2], 'status': 'obsolete'})
            continue
        fingerprint = review_fingerprint(api, repository, number, pull['head']['sha'])
        # A serialized review worker may have published while this one waited.
        if source and not stale_review_check(api, repository, sha, app_id, fingerprint,
                                             datetime.now(timezone.utc), grace=False):
            outcomes.append({'pullRequest': number, 'target': sha, 'status': 'obsolete', 'reason': 'fresh-check'})
            continue
        state = 'success'
        if recovery and target is not None and target not in queue_targets(api, repository, number):
            outcomes.append({'pullRequest': number, 'target': sha, 'status': 'obsolete'})
            continue
        try:
            result = check_pr(repository, number, expected_bot, target, api)
            summary = ('Eligible human approval verified for governed changes.' if result['status'] == 'authorized'
                       else 'This PR does not change governed security or delivery controls.')
            conclusion = 'success'
        except (authority.AuthorityError, ValueError, KeyError, TypeError) as error:
            result = {'pullRequest': number, 'target': sha, 'status': 'review-required', 'reason': str(error)}
            summary, conclusion = 'Maintainer decision required: ' + str(error), 'failure'
            state = ('review-required' if isinstance(error, authority.HumanDecisionRequired) else
                     'technical-error' if isinstance(error.__cause__, authority.GitHubReadError) else 'invalid')
            result['authorityState'] = state
        if expected is not None:
            if source:
                latest_run = api(f'repos/{repository}/actions/runs/{run_id}')
                if pr_build_source(api, repository, run_id, latest_run) != source:
                    outcomes.append({'pullRequest': number, 'target': sha, 'status': 'obsolete'})
                    continue
            latest = api(f'repos/{repository}/pulls/{number}')
            if (latest.get('state') != 'open' or latest.get('base', {}).get('ref') != 'main'
                    or latest.get('head', {}).get('sha') != expected[1]
                    or (source and not current_build_pull(source, latest))):
                outcomes.append({'pullRequest': number, 'target': expected[2], 'status': 'obsolete'})
                continue
            if target is not None:
                # A replaced queue target must not receive a late App result.
                if (recovery and target not in queue_targets(api, repository, number)
                        or not recovery and (number, target) not in collector_targets(run, repository, api)):
                    raise authority.AuthorityError('Queue target changed before authority publication')
        if review_fingerprint(api, repository, number, pull['head']['sha']) != fingerprint:
            outcomes.append({'pullRequest': number, 'target': sha, 'status': 'obsolete', 'reason': 'review-changed'})
            continue
        post_check(repository, sha, conclusion, summary, app_id, api_post,
                   review_stamp=REVIEW_STAMP + fingerprint + ':' + state)
        outcomes.append(result)
    return {'schema': 1, 'recoveryRun' if recovery else 'collectorRun': run_id, 'checks': outcomes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--collector-run', type=int)
    source.add_argument('--recovery-run', type=int)
    parser.add_argument('--recheck-pr', type=int, help='Manual recovery discovery for one current PR')
    parser.add_argument('--repository', default=os.environ.get('GITHUB_REPOSITORY'))
    parser.add_argument('--bot-login', default=os.environ.get('FINITE_REVIEW_BOT_LOGIN'))
    parser.add_argument('--app-id', type=int, default=os.environ.get('FINITE_REVIEW_APP_ID'))
    parser.add_argument('--resolve-targets', action='store_true', help='Read native targets without App credentials or check writes')
    parser.add_argument('--pull-request', type=int)
    parser.add_argument('--expected-head')
    parser.add_argument('--target-sha')
    args = parser.parse_args()
    worker = (args.pull_request, args.expected_head, args.target_sha)
    if any(value is not None for value in worker) and not all(value is not None for value in worker):
        parser.error('Worker requires PR, expected head and target SHA together')
    if args.recheck_pr is not None and not args.resolve_targets:
        parser.error('PR recheck selection is discovery-only')
    if args.resolve_targets and any(value is not None for value in worker):
        parser.error('Target discovery cannot publish worker checks')
    try:
        if args.recovery_run is not None:
            if (os.environ.get('GITHUB_WORKFLOW_REF') != args.repository + '/' + CONTROLLER + '@refs/heads/main'
                    or os.environ.get('GITHUB_RUN_ID') != str(args.recovery_run)):
                raise authority.AuthorityError('Recovery CLI requires its own native trusted-main run')
            result = (recovery_targets(args.repository, args.recovery_run, args.app_id, number=args.recheck_pr)
                      if args.resolve_targets else run_checks(args.repository, args.recovery_run, args.bot_login,
                          args.app_id, expected=worker if args.pull_request is not None else None, recovery=True))
        else:
            if args.recheck_pr is not None:
                raise authority.AuthorityError('PR recheck selection requires native recovery mode')
            result = (resolve_targets(args.repository, args.collector_run, app_id=args.app_id) if args.resolve_targets else
                      run_checks(args.repository, args.collector_run, args.bot_login, args.app_id,
                                 expected=worker if args.pull_request is not None else None))
        print(json.dumps(result))
        if not args.resolve_targets:
            # A published human-review rejection is a successful observation,
            # not approval. The App-bound check remains failure until approved.
            # Invalid inputs and technical failures must still fail the worker.
            return 1 if any(
                row['status'] not in ('authorized', 'not-required', 'obsolete')
                and not (row['status'] == 'review-required'
                         and row.get('authorityState') == 'review-required')
                for row in result['checks']) else 0
        return 0
    except (authority.AuthorityError, ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(json.dumps({'status': 'unauthorized', 'error': str(error)}))
        return 2


if __name__ == '__main__':
    sys.exit(main())
