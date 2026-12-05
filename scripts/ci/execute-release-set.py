#!/usr/bin/env python3
"""Resolve approved product bytes, rescan, sign, and publish a two-image release.

No code from an OCI packet is executed. Each phase uses trusted checkout code.
Signing is a separate phase so workflows can verify authority before exposing keys.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import tempfile

import decision_controller as controller
import decision_packets
import release_artifact
import release_origin
import release_handoff
import release_scans
from release_readiness import isolated_failure
import archive_read
from github_api import GitHubReadError
from release_set import CHANNELS, GitHubClient, execute, payload_digest, sha256, validate_evidence
from security_decisions import canonical_hash, load_json

ROOT = Path(__file__).resolve().parents[2]
AUTHORITY_RETRY_LIMIT_SECONDS = 30 * 60


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def approved(proposal_hash, github=None):
    if not re.fullmatch(r'[0-9a-f]{64}', proposal_hash):
        raise ValueError('Invalid release proposal identity')
    proposal = load_json(ROOT / 'automation/decisions/releases' / (proposal_hash + '.json'))
    if canonical_hash(proposal) != proposal_hash or proposal.get('kind') != 'release-set':
        raise ValueError('Release proposal content differs from requested authority')
    authority = controller.authority
    repository, bot = controller.REPOSITORY, os.environ.get('FINITE_REVIEW_BOT_LOGIN')
    number = authority.find_origin_pr(proposal, repository, bot, github=github)
    try:
        receipt = authority.verify_proposal(proposal, number, repository, bot,
                                            require_merged=True, github=github)
    except authority.HumanDecisionRequired as error:
        report_release_status(f'Release proposal #{number} requires current human authorization. {error}')
        raise
    api = github or authority.github_api
    pull = api(f'repos/{repository}/pulls/{number}')
    references = re.findall(r'^Initial durable product packet: `(ghcr\.io/closure-labs/finite-decisions@sha256:[0-9a-f]{64})`\s*$',
                            pull.get('body') or '', re.MULTILINE)
    if len(references) != 1:
        raise ValueError('Approved release PR lacks one unambiguous initial packet reference')
    return proposal, receipt, references[0]


def check_product(packet, proposal, manifest, github=None, *, cached_archive=None,
                  origin_pilot=False, reference=None, cached_receipt=None, deferred=False):
    document = load_json(packet / 'release-set.json')
    if document.get('payload') != proposal['payload']:
        raise ValueError('Packet product bytes differ from approved release payload')
    payload_digest(document)
    validate_evidence(document)
    producer = manifest['producer']
    run_id = producer.get('runId')
    attempt = producer.get('runAttempt')
    if type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0:
        raise ValueError('Invalid initial release packet producer')
    api = github or controller.api
    run = api(f'repos/{controller.REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}')
    workflow = 'release-set.yml'
    job_name = release_handoff.job_display_name(run, workflow, 'prepare')
    compact = producer.get('transport') == release_artifact.MANIFEST_FORMAT
    if (producer.get('repository') != controller.REPOSITORY or producer.get('workflow') != workflow
            or producer.get('headSha') != document['payload']['sourceRevision']
            or run.get('head_sha') != producer['headSha'] or run.get('id') != run_id
            or run.get('run_attempt') != attempt or not job_name
            or run.get('head_repository', {}).get('full_name') != controller.REPOSITORY
            or run.get('head_branch') != 'main'
            or run.get('status') != 'completed'
            or (run.get('conclusion') != 'success' and not (
                compact and job_name == 'Prepare release / prepare' and run.get('conclusion') == 'failure'))
            or (not compact and ('transport' in producer or job_name != 'prepare'))):
        raise ValueError('Product packet lacks a successful trusted release-set producer')
    prefix = release_artifact.MANIFEST_PREFIX if compact else 'release-set-packet'
    artifact = release_artifact.bound_artifact(controller.REPOSITORY, run_id, attempt,
                                               producer['headSha'], controller.collection, prefix=prefix)
    binding = [{key: artifact[key] for key in ('id', 'name', 'digest')}]
    if producer.get('artifacts') != binding:
        raise ValueError('Initial product packet does not bind the actual uploaded artifact')
    if compact:
        jobs = controller.collection(f'repos/{controller.REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}/jobs', 'jobs')
        if run.get('conclusion') != 'success' and not isolated_failure(run, jobs, allow_prepare=False):
            raise ValueError('Qualified preparation originated in an unsuccessful product lane')
        prepared = [job for job in jobs if job.get('name') == job_name]
        if (len(prepared) != 1 or prepared[0].get('status') != 'completed'
                or prepared[0].get('conclusion') != 'success' or prepared[0].get('run_id') != run_id
                or prepared[0].get('run_attempt') != attempt or prepared[0].get('head_sha') != producer['headSha']
                or not all(any(step.get('name') == name and step.get('conclusion') == 'success'
                               for step in prepared[0].get('steps', []))
                           for name in ('Retain qualified product manifest', 'Propose the single official release approval'))):
            raise ValueError('Missing successful native release product preparation')
        files = release_artifact.read_manifest(artifact, producer, cached_archive=cached_archive)
        if files != manifest['files']:
            raise ValueError('Immutable products differ from authenticated native product manifest')
    else:
        authenticated = origin_pilot and release_origin.verify(packet, manifest, reference, artifact,
                            controller.collection, api, cached_archive=cached_receipt)
        if not authenticated:
            release_artifact.verify_archive(packet, artifact, controller.REPOSITORY, manifest['files'], cached_archive=cached_archive)
    for channel in CHANNELS:
        directory = packet / ('release-' + channel)
        for name, digest in document['payload']['channels'][channel]['assets'].items():
            if compact and deferred:
                if manifest['files'].get(f'release-{channel}/{name}', {}).get('sha256') != digest:
                    raise ValueError('Qualified product descriptor differs from approved asset: ' + name)
                continue
            path = directory / name
            if path.is_symlink() or not path.is_file() or sha256(path) != digest:
                raise ValueError('Approved product asset mismatch: ' + name)
    return document



def check_signed_packet(packet, proposal, manifest, github=None, *, original_reference=None, cached_products=None):
    document = load_json(packet / 'release-set.json')
    if document.get('payload') != proposal['payload']:
        raise ValueError('Recovery packet differs from approved products')
    payload_digest(document)
    validate_evidence(document)
    producer = manifest['producer']
    api = github or controller.api
    run_id, attempt = producer.get('runId'), producer.get('runAttempt')
    if type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0:
        raise ValueError('Invalid signed recovery producer')
    run = api(f'repos/{controller.REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}')
    if (producer.get('repository') != controller.REPOSITORY
            or producer.get('workflow') != 'publish-release-set.yml'
            or run.get('head_sha') != producer.get('headSha') or run.get('id') != run_id
            or run.get('run_attempt') != attempt
            or not release_handoff.job_display_name(run, 'publish-release-set.yml', 'sign')
            or run.get('head_repository', {}).get('full_name') != controller.REPOSITORY
            or run.get('head_branch') != 'main' or run.get('event') not in ('push', 'workflow_dispatch')
            or run.get('status') != 'completed'):
        raise ValueError('Recovery packet lacks a completed trusted publisher producer')
    jobs = controller.collection(f'repos/{controller.REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}/jobs', 'jobs')
    job_name = release_handoff.job_display_name(run, 'publish-release-set.yml', 'sign')
    signers = [job for job in jobs if job.get('name') == job_name and job.get('conclusion') == 'success']
    if len(signers) != 1:
        raise ValueError('Recovery packet producer did not complete isolated signing')
    if (packet / 'handoff.json').exists():
        if original_reference is None:
            raise ValueError('Metadata recovery requires the approved original product reference')
        release_handoff.hydrate(packet, proposal, original_reference, api=api,
                                collection=controller.collection, verify_signed=signed_inventory, cached_packet=cached_products)
    else:
        signed_inventory(packet, document)
    return document


def report_release_status(message):
    print(message, flush=True)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            summary.write(message + '\n\n')


class ReleaseAuthorityChecks:
    """Restart read-only authority validation once after authenticated throttling."""

    def __init__(self):
        self.retried = False

    def run(self, check, *args, can_wait=True):
        while True:
            try:
                return check(*args)
            except (ValueError, GitHubReadError) as error:
                read_error = error
                while not isinstance(read_error, GitHubReadError) and read_error.__cause__ is not None:
                    read_error = read_error.__cause__
                if not isinstance(read_error, GitHubReadError) or not read_error.rate_limited:
                    raise
                if not read_error.transient or read_error.retry_at is None:
                    report_release_status(
                        'GitHub rate-limited release authority verification without a usable retry time. '
                        'Check the release App quota and retry once it recovers.')
                    raise
                retry_at = read_error.retry_at + 1
                delay = max(0, retry_at - time.time())
                retry_time = datetime.fromtimestamp(retry_at, tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
                if not can_wait or self.retried or delay > AUTHORITY_RETRY_LIMIT_SECONDS:
                    report_release_status(
                        f'GitHub rate-limited release authority verification. Retry after {retry_time}. '
                        'If main advanced, dispatch the publisher on current main with the approved proposal '
                        'and reuse its signed recovery packet when one exists.')
                    raise
                self.retried = True
                report_release_status(
                    f'GitHub rate-limited release authority verification. '
                    f'Restarting the read-only checks at {retry_time}.')
                time.sleep(delay)


def verify_scans(output, document):
    policy = module('release_execution_policy', ROOT / 'scripts/bluebuild/security-policy.py')
    configuration = policy.load_policy(ROOT / 'automation/security/image-policy.json')
    if configuration.get('mode') != 'maintainer-decision':
        raise ValueError('Release-set publication requires completed maintainer-decision cutover')
    receipts = {}
    blocked = []
    historical = {}
    for channel in CHANNELS:
        image = 'ghcr.io/closure-labs/finite@' + document['payload']['channels'][channel]['imageDigest']
        try:
            result = policy.verify(output / ('security-' + channel), image, historical=historical)
        except policy.MaintainerAdmissionDenied as error:
            admission = error.admission
            decision = admission['decision']
            status = admission['status']
            if status in ('rejected', 'revoked'):
                action = 'Obtain an authenticated security decision superseding this disposition for the candidate.'
            elif decision is None:
                action = 'Obtain an authenticated maintainer security decision for this profile and its exact scan.'
            else:
                action = 'Remediate the changed findings or obtain an authenticated decision covering them.'
            critical = sorted({finding['advisory'] for finding in admission['new']
                               if finding['severity'] == 'Critical'})
            report_release_status(
                f'Security admission for {channel} ({image}) is {status}. '
                f'Active decision {decision["proposalHash"] if decision else "absent"}. '
                f'{len(admission["new"])} uncovered findings, {len(admission["worsened"])} worsened findings. '
                + (f'Uncovered Critical advisories include {", ".join(critical[:8])}. ' if critical else '')
                + action)
            blocked.append(channel)
            continue
        except (OSError, ValueError, GitHubReadError) as error:
            raise ValueError(f'Cannot verify security evidence for {channel} ({image}): {error}') from error
        if result.get('admission', {}).get('status') != 'covered':
            raise ValueError(f'{channel} release findings lack current authenticated acceptance')
        receipts[channel] = result['admission']
    if blocked:
        raise ValueError('Release security admission failed for ' + ', '.join(blocked))
    return receipts


def validate_signed(channel, directory, core, derived, document, *, metadata_only=False):
    for name, digest in (derived if metadata_only else {**core, **derived}).items():
        path = directory / name
        if path.is_symlink() or not path.is_file() or sha256(path) != digest:
            raise ValueError('Signed release bytes changed')
    if 'release-set.json' not in derived:
        raise ValueError('Signed evidence must bind the complete approved release payload')
    signed_document = load_json(directory / 'release-set.json')
    if signed_document.get('payload') != document['payload'] or payload_digest(signed_document) != payload_digest(document):
        raise ValueError('Signed release manifest belongs to a different approved payload')
    subprocess.run(['cosign', 'verify-blob', '--key', str(ROOT / 'cosign.pub'),
                    '--bundle', str(directory / 'SHA256SUMS.bundle.json'),
                    str(directory / 'SHA256SUMS')], check=True, timeout=150)
    rows = {}
    for line in (directory / 'SHA256SUMS').read_text().splitlines():
        match = re.fullmatch(r'([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._+-]{0,199})', line)
        if match is None or match[2] in rows:
            raise ValueError('Invalid or duplicate signed checksum entry')
        rows[match[2]] = match[1]
    expected = {**core, **{k: v for k, v in derived.items() if k not in ('SHA256SUMS', 'SHA256SUMS.bundle.json')}}
    if rows != expected:
        raise ValueError('Signed checksums do not cover the exact approved products and evidence')


def signed_inventory(output, document, *, metadata_only=False):
    roots, derived = {}, {}
    for channel in CHANNELS:
        roots[channel] = output / 'signed' / channel
        core = document['payload']['channels'][channel]['assets']
        derived[channel] = {}
        for path in roots[channel].iterdir():
            if path.is_symlink() or not path.is_file():
                raise ValueError('Signed release assets must be regular files')
            if path.name not in core:
                derived[channel][path.name] = sha256(path)
        validate_signed(channel, roots[channel], core, derived[channel], document, metadata_only=metadata_only)
    return roots, derived


def stage_signing(output, document, receipts, *, deferred=False):
    for channel in CHANNELS:
        destination = output / 'signed' / channel
        destination.mkdir(parents=True, exist_ok=False)
        if not deferred:
            for name in document['payload']['channels'][channel]['assets']:
                os.link(output / 'packet' / ('release-' + channel) / name, destination / name)
        for name in ('security-result.json', 'sbom.spdx.json'):
            shutil.copyfile(output / ('security-' + channel) / name, destination / name)
        (destination / 'release-set.json').write_text(json.dumps(document, sort_keys=True, indent=2) + '\n')
        (destination / 'security-admission.json').write_text(json.dumps(receipts[channel], sort_keys=True, indent=2) + '\n')


def compact_handoff(output, document):
    """Keep packet authentication evidence; carry product bytes only in signed/."""
    for channel in CHANNELS:
        for name in document['payload']['channels'][channel]['assets']:
            (output / 'packet' / ('release-' + channel) / name).unlink(missing_ok=True)
    recovered = output / 'packet/signed'
    if recovered.exists():
        shutil.rmtree(recovered)


def sign(output, document, *, metadata_only=False):
    if not os.environ.get('COSIGN_PRIVATE_KEY'):
        raise ValueError('Scoped signing credentials are unavailable')
    for channel in CHANNELS:
        directory = output / 'signed' / channel
        entries = {}
        for path in directory.iterdir():
            if path.is_symlink() or not path.is_file():
                raise ValueError('Unexpected signing asset')
            if path.name not in ('SHA256SUMS', 'SHA256SUMS.bundle.json'):
                entries[path.name] = sha256(path)
        core = document['payload']['channels'][channel]['assets']
        if metadata_only:
            if set(entries) & set(core):
                raise ValueError('Metadata signer must not receive product bytes')
            entries.update(core)
        elif any(entries.get(name) != digest for name, digest in core.items()):
            raise ValueError('Signing assets differ from approved products')
        (directory / 'SHA256SUMS').write_text(''.join(digest + '  ' + name + '\n' for name, digest in sorted(entries.items())))
        subprocess.run(['cosign', 'sign-blob', '--yes', '--key', 'env://COSIGN_PRIVATE_KEY',
                        '--bundle', str(directory / 'SHA256SUMS.bundle.json'), str(directory / 'SHA256SUMS')],
                       check=True, timeout=150)
    signed_inventory(output, document, metadata_only=metadata_only)



def download_execution(output, signed=True, github=None, *, metadata_only=False):
    """Resolve the exact successful producing attempt instead of assuming retry attempt."""
    api = github or controller.api
    run_id, attempt = int(os.environ['GITHUB_RUN_ID']), int(os.environ['GITHUB_RUN_ATTEMPT'])
    run = api(f'repos/{controller.REPOSITORY}/actions/runs/{run_id}')
    if (not release_handoff.job_display_name(run, 'publish-release-set.yml', 'prepare')
            or run.get('head_sha') != os.environ['GITHUB_SHA'] or run.get('head_branch') != 'main'
            or run.get('head_repository', {}).get('full_name') != controller.REPOSITORY):
        raise ValueError('Execution artifact is not from this trusted workflow run')
    prefix = ('signed-' if signed else '') + f'release-execution-{run_id}-'
    if metadata_only and not signed:
        prefix = f'release-signing-request-{run_id}-'
    artifacts = controller.collection(f'repos/{controller.REPOSITORY}/actions/runs/{run_id}/artifacts', 'artifacts')
    candidates = []
    for artifact in artifacts:
        name = artifact.get('name', '')
        if not re.fullmatch(re.escape(prefix) + r'[1-9][0-9]*', name) or artifact.get('expired') is not False:
            continue
        producing_attempt = int(name[len(prefix):])
        binding = artifact.get('workflow_run', {})
        if (producing_attempt > attempt or binding.get('id') != run_id
                or binding.get('head_sha') != os.environ['GITHUB_SHA']
                or type(artifact.get('id')) is not int or artifact['id'] <= 0
                or type(artifact.get('size_in_bytes')) is not int
                or not 0 < artifact['size_in_bytes'] <= 64 * 1024**3
                or not re.fullmatch(r'sha256:[0-9a-f]{64}', artifact.get('digest', ''))):
            raise ValueError('Execution artifact lacks immutable same-run producer binding')
        candidates.append((producing_attempt, artifact))
    if not candidates:
        raise ValueError('No retained exact-byte execution artifact; use immutable signed recovery packet')
    latest = max(value[0] for value in candidates)
    choices = [artifact for producing_attempt, artifact in candidates if producing_attempt == latest]
    if len(choices) != 1:
        raise ValueError('Ambiguous execution artifact attempt')
    artifact = choices[0]
    if metadata_only:
        if artifact['size_in_bytes'] > release_handoff.MAX_BYTES:
            raise ValueError('Signing artifact exceeds 2 GiB')
        identity = {**release_handoff.producer(), 'runAttempt': latest}
        release_handoff.native_preparation(identity, api, controller.collection,
                                           job_name='sign' if signed else 'prepare')
    with archive_read.archive_reader(artifact, controller.REPOSITORY) as archive:
        archive_read.extract(archive, output, max_bytes=release_handoff.MAX_BYTES if metadata_only else archive_read.MAXIMUM)
    if metadata_only:
        release_handoff.inventory(output)
        handoff = load_json(output / 'handoff.json')
        if not signed and handoff.get('preparation') != identity:
            raise ValueError('Signing request differs from its native producing attempt')
    return artifact



def proposal_from_push(github=None, event=None):
    if os.environ.get('GITHUB_EVENT_NAME') != 'push':
        raise ValueError('A release proposal hash is required for manual recovery')
    event = event if event is not None else load_json(os.environ['GITHUB_EVENT_PATH'])
    before, after = event.get('before', ''), os.environ.get('GITHUB_SHA', '')
    if (not re.fullmatch(r'[0-9a-f]{40}', before) or before == '0' * 40
            or not re.fullmatch(r'[0-9a-f]{40}', after)):
        raise ValueError('Automatic release requires an exact existing main push range')
    comparison = (github or controller.api)(f'repos/{controller.REPOSITORY}/compare/{before}...{after}')
    files = comparison.get('files')
    if comparison.get('status') != 'ahead' or not isinstance(files, list) or len(files) >= 300:
        raise ValueError('Cannot establish complete automatic release proposal diff')
    releases = [item for item in files if item.get('filename', '').startswith('automation/decisions/releases/')]
    if len(releases) != 1 or releases[0].get('status') != 'added':
        raise ValueError('Automatic release requires exactly one newly added decision')
    match = re.fullmatch(r'automation/decisions/releases/([0-9a-f]{64})\.json', releases[0]['filename'])
    if match is None:
        raise ValueError('Automatic release path is not a canonical decision identity')
    proposal = load_json(ROOT / releases[0]['filename'])
    if canonical_hash(proposal) != match[1] or proposal.get('kind') != 'release-set':
        raise ValueError('Automatic release proposal differs from its immutable ledger path')
    return match[1]


@contextmanager
def artifact_reader_credentials():
    token = os.environ.get('ARTIFACT_READ_TOKEN')
    if not token:
        raise ValueError('Staging requires the hosted read-only artifact token')
    previous = os.environ.get('GH_TOKEN')
    try:
        os.environ['GH_TOKEN'] = token
        yield
    finally:
        if previous is None:
            os.environ.pop('GH_TOKEN', None)
        else:
            os.environ['GH_TOKEN'] = previous


def materialize_products(output, proposal, reference, *, staged=False, retain_archive=False, original_reference=None, origin_pilot=False):
    if staged:
        if output.is_symlink() or not output.is_dir():
            raise ValueError('Staged execution directory is missing or unsafe')
    else:
        output.mkdir(parents=True, exist_ok=False)
    print('Release phase: authenticate ' + ('staged' if staged else 'downloaded') + ' OCI product packet', flush=True)
    def deferred_products(packet):
        producer = packet['producer']
        if (producer.get('workflow') != 'release-set.yml'
                or producer.get('transport') != release_artifact.MANIFEST_FORMAT):
            return {}
        return {f'release-{channel}/{name}': digest for channel in CHANNELS
                for name, digest in proposal['payload']['channels'][channel]['assets'].items()}

    manifest = decision_packets.fetch(reference, output / 'packet', existing=staged, defer=deferred_products)
    deferred = bool(deferred_products(manifest))
    recovered = manifest.get('producer', {}).get('workflow') == 'publish-release-set.yml'
    cached = output / 'transport' / 'original.zip' if staged or retain_archive else None
    if recovered:
        cache = output / 'transport/products' if staged or retain_archive else None
        document = check_signed_packet(output / 'packet', proposal, manifest,
                                       original_reference=original_reference, cached_products=cache)
        if retain_archive and (output / 'packet/handoff.json').exists():
            # Keep the staged OCI envelope byte-for-byte unchanged. Product
            # links are recreated from the authenticated transport cache later.
            for channel in CHANNELS:
                for name in proposal['payload']['channels'][channel]['assets']:
                    (output / 'packet/signed' / channel / name).unlink()
    else:
        if staged and not origin_pilot and (cached.is_symlink() or not cached.is_file()):
            raise ValueError('Staged original archive is missing or unsafe')
        print('Release phase: authenticate the original native evidence and immutable product inventory', flush=True)
        try:
            document = check_product(output / 'packet', proposal, manifest, cached_archive=cached,
                                     origin_pilot=origin_pilot, reference=reference, deferred=deferred,
                                     cached_receipt=output / 'transport/origin.zip' if staged or retain_archive else None)
        finally:
            if staged:
                cached.unlink(missing_ok=True)
    return document, recovered, deferred


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('identity', 'stage', 'prepare', 'signing-request', 'download', 'check', 'sign', 'persist-signed', 'stage-publication', 'commit-publication', 'publish'))
    parser.add_argument('--proposal-hash', default='')
    parser.add_argument('--packet-ref', default='')
    parser.add_argument('--unsigned', action='store_true')
    parser.add_argument('--metadata-only', action='store_true')
    parser.add_argument('--request-directory', type=Path, default=ROOT / '.bluebuild/release-signing-request')
    parser.add_argument('--staged', action='store_true')
    parser.add_argument('--directory', type=Path, default=ROOT / '.bluebuild/release-execution')
    args = parser.parse_args()
    if args.staged and args.phase != 'prepare':
        parser.error('--staged is only valid for prepare')
    if args.metadata_only and args.phase not in ('download', 'check', 'sign', 'persist-signed'):
        parser.error('--metadata-only is only valid for metadata handoff phases')
    controller.trusted_context()
    if not args.proposal_hash:
        args.proposal_hash = proposal_from_push()
    output = args.directory
    # Sign runs only in a protected job immediately after a separate fresh check;
    # keys never enter the authority or scanner subprocesses.
    if args.phase == 'sign':
        document = load_json(output / 'release-set.json')
        proposal = load_json(ROOT / 'automation/decisions/releases' / (args.proposal_hash + '.json'))
        if canonical_hash(proposal) != args.proposal_hash or proposal['payload'] != document['payload']:
            raise ValueError('Signing product differs from reviewed payload')
        if args.metadata_only:
            release_handoff.validate(output, proposal, load_json(output / 'handoff.json')['productReference'])
        sign(output, document, metadata_only=args.metadata_only)
        return
    authority_checks = ReleaseAuthorityChecks()
    proposal, receipt, initial = authority_checks.run(approved, args.proposal_hash)
    if args.phase == 'identity':
        # Discovery only. Consumers still authenticate native artifact binding;
        # neither this metadata nor the monitor grants release authority.
        identity = {'schema': 1, 'proposalHash': args.proposal_hash,
                    'payloadDigest': canonical_hash(proposal['payload']), 'version': proposal['payload']['version'],
                    'repository': controller.REPOSITORY, 'workflow': 'publish-release-set.yml',
                    'runId': int(os.environ['GITHUB_RUN_ID']), 'runAttempt': int(os.environ['GITHUB_RUN_ATTEMPT']),
                    'headSha': os.environ['GITHUB_SHA']}
        path = ROOT / '.bluebuild/release-execution-identity.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(identity, sort_keys=True) + '\n')
        return
    if args.phase == 'download':
        with artifact_reader_credentials():
            download_execution(output, signed=not args.unsigned, metadata_only=args.metadata_only)
            if args.metadata_only:
                record = release_handoff.validate(output, proposal, initial)
                release_handoff.native_preparation(record['preparation'], controller.api, controller.collection)
                if not args.unsigned:
                    release_handoff.hydrate(output, proposal, initial, api=controller.api,
                                            collection=controller.collection, verify_signed=signed_inventory)
        return
    if args.phase == 'stage':
        # Human approval is checked above using the short-lived App token.
        # Large immutable reads use the job token, whose lifetime covers the job.
        with artifact_reader_credentials():
            document, _, _ = materialize_products(output, proposal, args.packet_ref or initial, retain_archive=True, original_reference=initial)
        (output / 'release-set.json').write_text(json.dumps(document, sort_keys=True, indent=2) + '\n')
        print('Release phase: product staging complete; obtain fresh authority credentials before scanning', flush=True)
    elif args.phase == 'prepare':
        if args.staged:
            document, recovered, deferred = materialize_products(output, proposal, args.packet_ref or initial, staged=True, original_reference=initial)
        else:
            with artifact_reader_credentials():
                document, recovered, deferred = materialize_products(output, proposal, args.packet_ref or initial, original_reference=initial)
        for channel in CHANNELS:
            image = 'ghcr.io/closure-labs/finite@' + document['payload']['channels'][channel]['imageDigest']
            if release_scans.from_packet(output / 'packet', channel, image, output / ('security-' + channel)):
                continue
            print('Release phase: fresh security scan for ' + channel, flush=True)
            try:
                subprocess.run(['bash', str(ROOT / 'scripts/bluebuild/security-run.sh'), image,
                                str(output / ('security-' + channel))], check=True, timeout=3600)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                report_release_status(
                    f'Fresh security scan for {channel} ({image}) did not complete. '
                    'Resolve the scanner failure shown in the job log and retry to obtain a fresh scan.')
                raise
        receipts = authority_checks.run(verify_scans, output, document)
        (output / 'release-set.json').write_text(json.dumps(document, sort_keys=True, indent=2) + '\n')
        if recovered:
            shutil.copytree(output / 'packet/signed', output / 'signed', copy_function=os.link)
        else:
            stage_signing(output, document, receipts, deferred=deferred)
        compact_handoff(output, document)
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
                stream.write('recovered_signed=' + str(recovered).lower() + '\n')
                stream.write('proposal_hash=' + args.proposal_hash + '\n')
    else:
        document = load_json(output / 'release-set.json')
        if document['payload'] != proposal['payload']:
            raise ValueError('Execution payload differs from current human authority')
        validate_evidence(document)
        publication = args.phase in ('stage-publication', 'commit-publication', 'publish')
        # Request construction and signed-packet storage cannot authorize a public
        # write. Preparation and the isolated signer's 'check' own the fresh admission.
        if args.phase == 'check':
            authority_checks.run(verify_scans, output, document)
        if args.phase == 'signing-request':
            release_handoff.create(output, args.request_directory, proposal, initial)
        if args.metadata_only:
            record = release_handoff.validate(output, proposal, initial)
            release_handoff.native_preparation(record['preparation'], controller.api, controller.collection)
        if args.phase == 'persist-signed':
            signed_inventory(output, document, metadata_only=args.metadata_only)
            with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
                packet = Path(temporary)
                shutil.copyfile(output / 'release-set.json', packet / 'release-set.json')
                shutil.copytree(output / 'signed', packet / 'signed', copy_function=os.link)
                if args.metadata_only:
                    shutil.copyfile(output / 'handoff.json', packet / 'handoff.json')
                producer = {'repository': controller.REPOSITORY, 'workflow': 'publish-release-set.yml',
                            'runId': int(os.environ['GITHUB_RUN_ID']),
                            'runAttempt': int(os.environ['GITHUB_RUN_ATTEMPT']),
                            'headSha': os.environ['GITHUB_SHA'], 'artifacts': []}
                reference = decision_packets.push(packet, producer)
                print(json.dumps(reference, sort_keys=True))
                if os.environ.get('GITHUB_STEP_SUMMARY'):
                    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
                        summary.write('Signed exact-byte recovery packet: `' + reference['reference'] + '`\n')
        if publication:
            # execute hashes every local asset against these signed digests.
            # Verify the signed metadata here without reading the ISO parts again.
            roots, derived = signed_inventory(output, document, metadata_only=True)
            client = GitHubClient(controller.REPOSITORY, token=os.environ['RELEASE_PUBLISH_TOKEN'])
            def verify_publication_evidence(channel):
                if channel is not None:
                    # The draft uploads can outlive an approval. Recheck it
                    # before each public release, then verify the remote assets.
                    fresh, _, _ = approved(args.proposal_hash)
                    if fresh['payload'] != document['payload']:
                        raise ValueError('Release authority changed during staging')
                    core = document['payload']['channels'][channel]['assets']
                    validate_signed(channel, roots[channel], core, derived[channel], document, metadata_only=True)
                verify_scans(output, document)

            def publication_guard(*, channel=None):
                started = time.monotonic()
                # A quota delay can outlive the CAS lease. Wait only during
                # preflight, before execute acquires the publication lease.
                authority_checks.run(verify_publication_evidence, channel, can_wait=channel is None)
                boundary = 'paired preflight' if channel is None else 'publish ' + channel
                print(f'Release evidence verified for {boundary} in {time.monotonic() - started:.1f}s', flush=True)
            result = execute(document, client, roots, payload_digest(document),
                             owner=os.environ['GITHUB_RUN_ID'] + '-' + os.environ['GITHUB_RUN_ATTEMPT'],
                             derived_assets=derived, evidence_validator=publication_guard, phase=args.phase)
            print(json.dumps(result, sort_keys=True))
    (output / 'release-authority.json').write_text(json.dumps(receipt, sort_keys=True, indent=2) + '\n')


if __name__ == '__main__':
    main()
