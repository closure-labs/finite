"""Propose withdrawal of a published Native stable ISO and apply an approved withdrawal."""
import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import os
import re
import subprocess
import sys
import zipfile

import archive_read
import decision_controller as decisions
from github_api import GitHubReadError
from release_set import GitHubClient
from security_decisions import canonical_hash


REPOSITORY = decisions.REPOSITORY
PROFILE = 'finite-native'
WORKFLOW = '.github/workflows/native-iso-reconciliation.yml'
PUBLISH_JOB = 'Native production / Publish the verified native stable update channel'
TAG_STEP = 'Recheck evidence and update the public tag'
RECORD_STEP = 'Record the exact official Native stable ISO'
RECEIPT_STEP = 'Retain native stable ISO publication evidence'
RECEIPT_FILE = 'native-iso-publication.json'
PREFIX = 'automation/decision-native-iso-'
DECISION_PATH = re.compile(r'automation/decisions/native-iso/[0-9a-f]{64}\.json')
HASH = re.compile(r'[0-9a-f]{64}')
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
IMAGE = re.compile(re.escape('ghcr.io/' + REPOSITORY) + r'@sha256:[0-9a-f]{64}')
RECEIPT_LIMIT = 32 * 1024


@dataclass(frozen=True)
class InterruptedReceipt:
    """An exact receipt whose upload acknowledgment did not complete successfully."""

    payload: dict


def positive(value):
    return type(value) is int and value > 0


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def media_name(run, attempt):
    return f'native-production-iso-{PROFILE}-{run}-{attempt}'


def validate_publication(payload):
    keys = {'schema', 'profile', 'image', 'sourceRevision', 'producerRun', 'qualificationAttempt',
            'promotionAttempt', 'isoSha256', 'artifactId', 'artifactName', 'artifactDigest'}
    if (not isinstance(payload, dict) or set(payload) != keys or type(payload['schema']) is not int
            or payload['schema'] != 1 or payload['profile'] != PROFILE
            or not matches(IMAGE, payload['image']) or not matches(SHA, payload['sourceRevision'])
            or not all(positive(payload[key]) for key in ('artifactId', 'producerRun',
                                                        'qualificationAttempt', 'promotionAttempt'))
            or payload['promotionAttempt'] < payload['qualificationAttempt']
            or payload['artifactName'] != media_name(payload['producerRun'], payload['qualificationAttempt'])
            or not matches(HASH, payload['isoSha256']) or not matches(DIGEST, payload['artifactDigest'])):
        raise ValueError('Invalid exact Native stable ISO publication')
    return payload


def artifact_origin(artifact, run):
    origin = artifact.get('workflow_run') or {}
    repository_id = run['repository']['id']
    return (positive(artifact.get('id')) and positive(artifact.get('size_in_bytes'))
            and matches(DIGEST, artifact.get('digest'))
            and origin.get('id') == run['id'] and origin.get('head_sha') == run['head_sha']
            and origin.get('head_branch') == 'main'
            and origin.get('repository_id') == origin.get('head_repository_id') == repository_id)


def timestamp(value):
    return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')


def read_receipt(artifact):
    with archive_read.single_archive_reader(artifact, REPOSITORY, max_bytes=RECEIPT_LIMIT, timeout=90) as archive:
        with zipfile.ZipFile(archive) as zipped:
            entries = list(archive_read.members(zipped, max_files=1, max_bytes=RECEIPT_LIMIT))
            if len(zipped.infolist()) != 1 or len(entries) != 1 or entries[0][0] != RECEIPT_FILE:
                raise ValueError('Unexpected stable ISO publication archive inventory')
            return validate_publication(decisions.authority.decode_document(
                b''.join(archive_read.chunks(zipped, entries[0][1]))))


def publication_for(run_id, attempt):
    if not positive(run_id) or not positive(attempt):
        raise ValueError('Expected exact positive Native stable producer run and attempt')
    base = f'repos/{REPOSITORY}/actions/runs/{run_id}'
    name = f'native-stable-iso-publication-{run_id}-{attempt}'
    artifacts = decisions.collection(base + '/artifacts?name=' + name, 'artifacts')
    if not artifacts:
        return None
    if len(artifacts) != 1:
        raise ValueError('Ambiguous Native stable ISO publication receipts')
    run = decisions.api(base + f'/attempts/{attempt}')
    repository = run.get('repository') or {}
    head_repository = run.get('head_repository') or {}
    if (run.get('id') != run_id or run.get('run_attempt') != attempt or run.get('status') != 'completed'
            or run.get('path') != '.github/workflows/build.yml' or run.get('head_branch') != 'main'
            or run.get('event') not in ('push', 'schedule', 'workflow_dispatch')
            or repository.get('full_name') != REPOSITORY or head_repository.get('full_name') != REPOSITORY
            or not positive(repository.get('id')) or head_repository.get('id') != repository['id']
            or not matches(SHA, run.get('head_sha'))):
        raise ValueError('ISO publication requires an exact protected Native producer')
    jobs = decisions.collection(base + f'/attempts/{attempt}/jobs', 'jobs')
    publisher, = [job for job in jobs if job.get('name') == PUBLISH_JOB]
    uploads = [step for step in publisher.get('steps', []) if step.get('name') == RECEIPT_STEP]
    if (publisher.get('run_id') != run_id or publisher.get('run_attempt') != attempt
            or publisher.get('head_sha') != run['head_sha'] or publisher.get('status') != 'completed'
            or len(uploads) != 1 or uploads[0].get('status') != 'completed'):
        raise ValueError('An original completed stable publication and receipt upload are required')
    step = uploads[0]
    interrupted = (publisher.get('conclusion') in ('failure', 'cancelled')
                   and step.get('conclusion') in ('failure', 'cancelled'))
    if not interrupted and (publisher.get('conclusion') != 'success' or step.get('conclusion') != 'success'):
        raise ValueError('An original completed stable publication and receipt upload are required')
    if interrupted:
        tagged, recorded = verify_recording_steps(publisher, step)
        if timestamp(tagged['started_at']) < timestamp(run['run_started_at']):
            raise ValueError('Interrupted Native stable ISO receipt predates its recording attempt')
    artifact, = artifacts
    if (artifact.get('name') != name or artifact.get('expired') is not False or not artifact_origin(artifact, run)
            or artifact['size_in_bytes'] > RECEIPT_LIMIT
            or not timestamp(step['started_at']) <= timestamp(artifact['created_at'])
            <= timestamp(step['completed_at'])):
        raise ValueError('ISO publication archive does not match the protected publication upload')
    payload = read_receipt(artifact)
    if (payload['producerRun'] != run_id or payload['promotionAttempt'] > attempt
            or payload['sourceRevision'] != run['head_sha']):
        raise ValueError('ISO publication receipt belongs to a different producer')
    if payload['promotionAttempt'] < attempt:
        verify_recovered_receipt(payload, attempt, publisher, step)
    elif interrupted:
        import native_iso_recovery as recovery

        upload = recovery.completed_step(publisher, recovery.UPLOAD_STEP)
        if (not upload or upload.get('conclusion') != 'success'
                or not timestamp(tagged['completed_at']) <= timestamp(upload['started_at']) <= timestamp(upload['completed_at'])
                <= timestamp(recorded['started_at'])):
            raise ValueError('Interrupted Native stable ISO receipt lacks its completed media upload')
    if interrupted:
        return InterruptedReceipt(payload)
    return payload, run


def original_upload(run_id, attempt):
    """Authenticate the original protected intent, tag write and upload window."""
    # The producer recovery helper imports this module's normal receipt reader.
    # Keep that reader separate so the two fallback paths cannot recurse.
    import native_iso_recovery as recovery

    base = f'repos/{REPOSITORY}/actions/runs/{run_id}'
    name = f'{recovery.transport.INTENT_NAME}-{run_id}-{attempt}'
    candidates = decisions.collection(base + '/artifacts?name=' + name, 'artifacts')
    if not candidates:
        return None
    if len(candidates) != 1:
        raise ValueError('Ambiguous original Native stable ISO intent')
    candidate, = candidates
    source = (candidate.get('workflow_run') or {}).get('head_sha')
    if candidate.get('name') != name or candidate.get('expired') is not False or not matches(SHA, source):
        raise ValueError('Invalid original Native stable ISO intent artifact')
    run, job = recovery.protected_publisher(base, {'producerRun': run_id, 'sourceRevision': source}, attempt)
    retained = recovery.completed_step(job, recovery.INTENT_STEP)
    tagged = recovery.completed_step(job, TAG_STEP)
    upload = recovery.completed_step(job, recovery.UPLOAD_STEP)
    if (not retained or retained.get('conclusion') != 'success'
            or not tagged or tagged.get('conclusion') != 'success'
            or not upload or upload.get('conclusion') not in ('success', 'failure', 'cancelled')):
        return None
    if (not recovery.in_upload_window(candidate, run, retained)
            or not timestamp(retained['completed_at']) <= timestamp(tagged['started_at'])
            <= timestamp(tagged['completed_at']) <= timestamp(upload['started_at'])):
        raise ValueError('Native stable ISO intent, tag update and media upload do not follow protected order')

    intent = recovery.load_intent(candidate)
    recovery.validate_intent(intent, attempt)
    if (intent['producerRun'] != run_id or intent['promotionAttempt'] != attempt
            or intent['sourceRevision'] != run['head_sha']):
        raise ValueError('Native stable ISO recovery intent belongs to another producer')
    return intent, run, upload


def intent_fields(intent):
    import native_iso_recovery as recovery

    return {key: intent[key] for key in (*recovery.IDENTITY_FIELDS, 'schema', 'promotionAttempt')}


def verify_recording_steps(publisher, receipt_step):
    import native_iso_recovery as recovery

    tagged = recovery.completed_step(publisher, TAG_STEP)
    recorded = recovery.completed_step(publisher, RECORD_STEP)
    if (not tagged or not recorded or tagged.get('conclusion') != 'success' or recorded.get('conclusion') != 'success'
            or not timestamp(tagged['started_at']) <= timestamp(tagged['completed_at']) <= timestamp(recorded['started_at'])
            <= timestamp(recorded['completed_at']) <= timestamp(receipt_step['started_at'])):
        raise ValueError('Native stable ISO recovery receipt lacks its protected recording steps')
    return tagged, recorded


def verify_recovered_receipt(payload, recording_attempt, publisher, receipt_step):
    import native_iso_recovery as recovery

    original_attempt = payload['promotionAttempt']
    if recording_attempt - original_attempt >= recovery.MAX_ATTEMPTS:
        raise ValueError('Native stable ISO recovery receipt exceeds the bounded attempts')
    verify_recording_steps(publisher, receipt_step)
    original = original_upload(payload['producerRun'], original_attempt)
    if original is None:
        raise ValueError('Native stable ISO recovery receipt lacks its original protected upload')
    intent, run, upload = original
    if any(payload[key] != value for key, value in intent_fields(intent).items()):
        raise ValueError('Native stable ISO recovery receipt differs from the original intent')
    artifact = media_metadata(GitHubClient(REPOSITORY), payload, run)
    if (artifact is not None and (not recovery.in_upload_window(artifact, run, upload)
                                 or artifact['size_in_bytes'] > recovery.transport.LIMIT)):
        raise ValueError('Native stable ISO recovery receipt refers to a different upload')


def later_receipt(run, payload):
    """Find a terminal later record for an already approved original withdrawal."""
    import native_iso_recovery as recovery

    original_attempt = payload['promotionAttempt']
    latest = decisions.api(f'repos/{REPOSITORY}/actions/runs/{run["id"]}')
    if (latest.get('id') != run['id'] or latest.get('head_sha') != run['head_sha']
            or not positive(latest.get('run_attempt')) or latest['run_attempt'] < original_attempt):
        raise ValueError('Latest Native stable ISO attempt differs from the original run')
    for attempt in range(original_attempt + 1, min(latest['run_attempt'] + 1,
                                                   original_attempt + recovery.MAX_ATTEMPTS)):
        publication = publication_for(run['id'], attempt)
        if isinstance(publication, InterruptedReceipt):
            if publication.payload['promotionAttempt'] == original_attempt and publication.payload != payload:
                raise ValueError('Later interrupted Native stable ISO receipt conflicts with the approved withdrawal')
            continue
        if publication and publication[0]['promotionAttempt'] == original_attempt:
            if publication[0] != payload:
                raise ValueError('Later Native stable ISO receipt conflicts with the approved withdrawal')
            return publication
    return None


def publication_or_recovery(run_id, attempt, *, verify_media=True, approved_withdrawal=None):
    """Recover a completed original publication that lost its small final receipt."""
    publication = publication_for(run_id, attempt)
    interrupted = None
    if isinstance(publication, InterruptedReceipt):
        interrupted = publication.payload
        attempt = interrupted['promotionAttempt']
        publication = None
    if publication is not None:
        return publication
    recovered = recover_original_upload(run_id, attempt, verify_media=verify_media,
                                        approved_withdrawal=approved_withdrawal, interrupted=interrupted)
    return recovered[:2] if recovered is not None else None


def recover_original_upload(run_id, attempt, *, verify_media=True, approved_withdrawal=None,
                            interrupted=None, expected_intent=None):
    """Authenticate the original upload and return its publication, run and media metadata."""
    original = original_upload(run_id, attempt)
    if original is None:
        if interrupted is not None:
            raise ValueError('Interrupted Native stable ISO receipt lacks its original protected upload')
        return None
    intent, run, upload = original
    if expected_intent is not None and intent != {**expected_intent, 'promotionAttempt': attempt}:
        raise ValueError('Original Native stable ISO intent differs from the retry')

    import native_iso_recovery as recovery

    base = f'repos/{REPOSITORY}/actions/runs/{run_id}'
    payload = intent_fields(intent)
    if interrupted is not None and (any(interrupted[key] != value for key, value in payload.items())
                                    or approved_withdrawal is not None and interrupted != approved_withdrawal):
        raise ValueError('Interrupted Native stable ISO receipt differs from its protected intent or withdrawal')
    listed = decisions.collection(base + '/artifacts?name=' + intent['artifactName'], 'artifacts')
    if len(listed) > 1:
        raise ValueError('Ambiguous original Native stable ISO media')
    client = GitHubClient(REPOSITORY)
    if not listed:
        if approved_withdrawal is None:
            return None
        # GitHub no longer serves the deleted artifact's metadata. The exact
        # merged response identifies it, and this branch can only report absence.
        approved_withdrawal = validate_publication(approved_withdrawal)
        if later := later_receipt(run, approved_withdrawal):
            return (*later, None)
        if upload['conclusion'] != 'success':
            return None
        if any(approved_withdrawal[key] != value for key, value in payload.items()):
            raise ValueError('Unavailable Native stable ISO differs from the approved withdrawal')
        media = media_metadata(client, approved_withdrawal, run)
        if media is not None and (not media['expired'] or not recovery.in_upload_window(media, run, upload)):
            raise ValueError('Native stable ISO metadata changed during unavailable-media verification')
        return approved_withdrawal, run, None

    listed_media, = listed
    payload = validate_publication({**payload, 'artifactId': listed_media['id'],
                                    'artifactDigest': listed_media['digest']})
    if interrupted is not None and payload != interrupted:
        raise ValueError('Interrupted Native stable ISO receipt differs from the original protected media')
    media = media_metadata(client, payload, run)
    if (media is None or any(media.get(key) != listed_media.get(key) for key in recovery.ARTIFACT_FIELDS)
            or not 0 < media['size_in_bytes'] <= recovery.transport.LIMIT
            or not recovery.in_upload_window(media, run, upload)):
        raise ValueError('Recovered Native stable ISO differs from its original protected upload')
    if media['expired']:
        return (payload, run, None) if approved_withdrawal == payload else None
    if verify_media:
        recovery.verify_archive(media, intent)
        if media_metadata(client, payload, run) != media:
            raise ValueError('Recovered Native stable ISO changed during archive verification')
    return payload, run, media


def media_metadata(client, payload, run):
    artifact = client.api(f'actions/artifacts/{payload["artifactId"]}', missing=True)
    if artifact is not None and (
            not artifact_origin(artifact, run) or artifact.get('id') != payload['artifactId']
            or artifact.get('name') != payload['artifactName'] or artifact.get('digest') != payload['artifactDigest']
            or type(artifact.get('expired')) is not bool):
        raise ValueError('Live ISO artifact metadata differs from the exact publication')
    return artifact


def inspect_pull(pull, bot, branch):
    user = pull.get('user') or {}
    head = pull.get('head') or {}
    base = pull.get('base') or {}
    if (not positive(pull.get('number')) or user.get('type') != 'Bot' or user.get('login') != bot
            or head.get('ref') != branch or (head.get('repo') or {}).get('full_name') != REPOSITORY
            or base.get('ref') != 'main' or (base.get('repo') or {}).get('full_name') != REPOSITORY
            or not matches(SHA, head.get('sha'))):
        raise ValueError('Expected an exact bot-authored Native ISO revocation proposal')
    return head['sha']


def propose(payload, run, bot):
    client = GitHubClient(REPOSITORY)
    artifact = media_metadata(client, payload, run)
    if artifact is None or artifact['expired']:
        return {'status': 'media-unavailable'}
    decisions.require_live_authority_rule()
    proposal = {'schema': 1, 'kind': 'native-iso-revocation', 'payload': payload}
    identity = canonical_hash(proposal)
    path = decisions.authority.proposal_path(proposal)
    branch = PREFIX + identity
    pulls = decisions.collection(f'repos/{REPOSITORY}/pulls?state=all&head=closure-labs:{branch}')
    if pulls:
        existing, = pulls
        pull = client.api(f'pulls/{existing["number"]}')
        head = inspect_pull(pull, bot, branch)
    else:
        decisions.proposal_branch(proposal, path, branch)
        head = client.api('git/ref/heads/' + branch)['object']['sha']
        if not matches(SHA, head):
            raise ValueError('Proposal branch does not have an immutable head')
        artifact_id = payload['artifactId']
        producer = payload['producerRun']
        body = '\n'.join([
            'The protected pipeline published the qualified Native stable image and installer.',
            '',
            f'- Signed image `{payload["image"]}`',
            f'- ISO SHA-256 `{payload["isoSha256"]}`',
            f'- [Exact ISO](https://github.com/{REPOSITORY}/actions/runs/{producer}/artifacts/{artifact_id})',
            '',
            'Keep this PR open while the installer remains available. To withdraw it, submit a GitHub',
            'pull request review with **Comment** selected and the exact single-line command below.',
            'A current closure-labs/super-admins member with maintain or admin repository access must submit it.',
            '',
            f'```text\n/decider revoke-iso {head}\n```',
            '',
            'After the protected queue merges the approved proposal, Finite removes only this installer artifact.',
        ])
        pull = client.api('pulls', 'POST', {
            'title': 'Withdraw Native stable ISO ' + payload['isoSha256'][:12],
            'head': branch, 'base': 'main', 'body': body, 'draft': False,
        })
        if inspect_pull(pull, bot, branch) != head:
            raise ValueError('Proposal head changed during creation')
    number = pull['number']
    files = decisions.collection(f'repos/{REPOSITORY}/pulls/{number}/files')
    if (len(files) != 1 or files[0].get('filename') != path or files[0].get('status') != 'added'
            or files[0].get('previous_filename')
            or canonical_hash(decisions.authority.document_at(decisions.api, REPOSITORY, path, head)) != identity):
        raise ValueError('ISO proposal must contain only the exact immutable decision')
    if pull['state'] == 'open' and not pull.get('auto_merge'):
        subprocess.run(['gh', 'pr', 'merge', str(number), '--auto', '--match-head-commit', head,
                        '--repo', REPOSITORY], check=True, timeout=60)
    return {'status': 'proposal-' + pull['state'], 'pullRequest': pull['html_url'], 'artifactId': payload['artifactId']}


def revocation_authority(proposal, number, bot, head):
    authority = decisions.authority.verify_proposal(proposal, number, REPOSITORY, bot)
    if authority['reviewedHead'] != head or authority['approvalMethod'] != 'iso-revocation-comment-review':
        raise ValueError('ISO revocation requires the exact live revocation response')
    return authority


def revoke(number, bot, delete_client):
    if not positive(number):
        raise ValueError('Expected the exact merged ISO revocation PR number')
    endpoint = f'repos/{REPOSITORY}/pulls/{number}'
    pull = decisions.api(endpoint)
    branch = (pull.get('head') or {}).get('ref', '')
    if not isinstance(branch, str) or not branch.startswith(PREFIX) or not HASH.fullmatch(branch[len(PREFIX):]):
        raise ValueError('Unexpected Native ISO revocation proposal branch')
    head = inspect_pull(pull, bot, branch)
    identity = branch[len(PREFIX):]
    path = f'automation/decisions/native-iso/{identity}.json'
    proposal = decisions.authority.document_at(decisions.api, REPOSITORY, path, head)
    if (decisions.authority.proposal_path(proposal) != path or proposal['kind'] != 'native-iso-revocation'
            or canonical_hash(proposal) != identity):
        raise ValueError('Unexpected exact Native ISO revocation proposal')
    payload = validate_publication(proposal['payload'])
    run_id, attempt = payload['producerRun'], payload['promotionAttempt']
    publication = publication_or_recovery(run_id, attempt)
    previously_unavailable = publication is None
    if previously_unavailable:
        # Only an authenticated, merged response can supply the ID of media
        # that has become unavailable since fallback proposal creation.
        revocation_authority(proposal, number, bot, head)
        publication = publication_or_recovery(run_id, attempt, approved_withdrawal=payload)
    if publication is None or publication[0] != payload:
        raise ValueError('ISO revocation lacks its exact protected publication receipt')
    artifact = media_metadata(GitHubClient(REPOSITORY), payload, publication[1])
    authority = revocation_authority(proposal, number, bot, head)
    status = 'already-unavailable'
    if artifact is not None and not artifact['expired']:
        if previously_unavailable:
            raise ValueError('Native stable ISO availability changed during withdrawal; reauthenticate its bytes')
        target = f'actions/artifacts/{payload["artifactId"]}'
        try:
            delete_client.api(target, 'DELETE')
        except (RuntimeError, subprocess.SubprocessError):
            if delete_client.api(target, missing=True) is not None:
                raise
        if delete_client.api(target, missing=True) is not None:
            raise ValueError('GitHub still serves the exact withdrawn artifact')
        status = 'revoked'
    return {'status': status, 'publication': payload, 'authority': authority}


def push_proposal(event, revision, bot):
    before = event.get('before')
    repository = event.get('repository') or {}
    if (not matches(SHA, revision) or not matches(SHA, before) or before == '0' * 40
            or event.get('after') != revision or event.get('ref') != 'refs/heads/main'
            or event.get('forced') is not False or repository.get('full_name') != REPOSITORY):
        raise ValueError('ISO withdrawal requires an exact protected main update')
    comparison = decisions.api(f'repos/{REPOSITORY}/compare/{before}...{revision}')
    files = comparison.get('files')
    if comparison.get('status') != 'ahead' or not isinstance(files, list) or not 0 < len(files) < 300:
        raise ValueError('GitHub did not return the complete protected change inventory')
    additions = [entry for entry in files if matches(DECISION_PATH, entry.get('filename'))]
    if len(additions) != 1 or additions[0].get('status') != 'added':
        raise ValueError('Protected push must add exactly one Native ISO withdrawal proposal')
    path = additions[0]['filename']
    proposal = decisions.authority.document_at(decisions.api, REPOSITORY, path, revision)
    if decisions.authority.proposal_path(proposal) != path:
        raise ValueError('Protected update did not add the named immutable proposal')
    return decisions.authority.find_origin_pr(proposal, REPOSITORY, bot)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('discover', 'propose', 'revoke'))
    parser.add_argument('--run', type=int)
    parser.add_argument('--attempt', type=int)
    parser.add_argument('--pr', type=int)
    args = parser.parse_args()
    decisions.trusted_context()
    if os.environ.get('GITHUB_WORKFLOW_REF') != f'{REPOSITORY}/{WORKFLOW}@refs/heads/main':
        raise ValueError('Expected the protected Native ISO reconciliation workflow')
    bot = os.environ.get('FINITE_REVIEW_BOT_LOGIN')
    if args.operation == 'revoke':
        decisions.authority.validate_context(REPOSITORY, bot)
        token = os.environ['ARTIFACT_DELETE_TOKEN']
        if not token:
            raise ValueError('Artifact deletion authority is unavailable')
        number = args.pr
        if os.environ.get('GITHUB_EVENT_NAME') == 'push':
            if number is not None:
                raise ValueError('Protected push must derive the exact proposal')
            with open(os.environ['GITHUB_EVENT_PATH']) as source:
                number = push_proposal(json.load(source), os.environ['GITHUB_SHA'], bot)
        result = revoke(number, bot, GitHubClient(REPOSITORY, token=token))
    else:
        publication = publication_or_recovery(args.run, args.attempt, verify_media=args.operation != 'discover')
        if args.operation == 'discover':
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                output.write('published=' + str(publication is not None).lower() + '\n')
            return
        decisions.authority.validate_context(REPOSITORY, bot)
        if publication is None:
            raise ValueError('Expected a verified Native stable ISO publication')
        result = propose(*publication, bot)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write('## Native stable ISO reconciliation\n\n```json\n')
        summary.write(json.dumps(result, indent=2) + '\n```\n')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, GitHubReadError,
            subprocess.SubprocessError, zipfile.BadZipFile) as error:
        sys.exit(f'Native ISO reconciliation stopped: {error}')
