"""Attest and authenticate the exact Finite GNOME release receipt."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from multiprocessing import get_context
import os
from pathlib import Path
import re
import resource
import subprocess
import tempfile
from time import monotonic

from dakota_release_transport import (CANDIDATE_KEYS, FINITE_ASSET, FINITE_IMAGE, PUBLICATION_ASSET, TAG, finalize,
                                      finite_candidate, live_publication, publication_asset, publication_bytes,
                                      publish, release_channel, validate_publication, version)
import dakota_security as security
from github_api import get_json
from release_set import GitHubClient


REPOSITORY = 'closure-labs/finite'
WORKFLOW = '.github/workflows/dakota-iso-reconciliation.yml'
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
RECEIPT_LIMIT = 64 * 1024


def verified_receipt(path, *, bundle=None):
    with path.open('rb') as source:
        raw = source.read(RECEIPT_LIMIT + 1)
    if not 0 < len(raw) <= RECEIPT_LIMIT:
        raise ValueError('Invalid Dakota publication receipt size')
    publication = validate_publication(json.loads(raw))
    if path.name != publication_asset(publication['tag']):
        raise ValueError('Unexpected receipt filename for this publication')
    if raw != publication_bytes(publication):
        raise ValueError('Dakota publication receipt must use canonical bytes')
    token = os.environ.get('FINITE_DAKOTA_ATTESTATION_TOKEN')
    environment = {**os.environ, **({'GH_TOKEN': token} if token else {})}
    result = subprocess.run([
        'gh', 'attestation', 'verify', str(path), '--repo', REPOSITORY,
        '--signer-workflow', f'{REPOSITORY}/{WORKFLOW}', '--source-ref', 'refs/heads/main',
        '--source-digest', publication['publisherRevision'],
        '--deny-self-hosted-runners', '--predicate-type', 'https://slsa.dev/provenance/v1',
        *(['--bundle', str(bundle)] if bundle is not None else []),
    ], env=environment, capture_output=True, timeout=120)
    if result.returncode:
        raise ValueError('Dakota publication receipt lacks verified protected-main provenance')
    return publication


def read_attested_publication(client, tag):
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise ValueError('Expected an exact Finite GNOME pilot tag or Finite CalVer tag')
    name = publication_asset(tag)
    release = client.api(f'releases/tags/{tag}', missing=True)
    if release is None:
        return None
    receipt, = [asset for asset in release['assets'] if asset.get('name') == name]
    asset_id, size, digest = receipt.get('id'), receipt.get('size'), receipt.get('digest')
    if (type(asset_id) is not int or asset_id <= 0 or type(size) is not int
            or not 0 < size <= RECEIPT_LIMIT or not isinstance(digest, str) or not DIGEST.fullmatch(digest)):
        raise ValueError('Invalid Finite GNOME release receipt asset metadata')
    with tempfile.TemporaryDirectory(prefix='finite-dakota-receipt-') as directory:
        path = Path(directory) / name
        with path.open('xb') as output:
            result = subprocess.run([
                'gh', 'api', f'repos/{REPOSITORY}/releases/assets/{asset_id}',
                '-H', 'Accept: application/octet-stream',
            ], env=client.environment, stdout=output, stderr=subprocess.PIPE, timeout=120,
                preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (RECEIPT_LIMIT, RECEIPT_LIMIT)))
        if (result.returncode or path.stat().st_size != size
                or f'sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}' != digest):
            raise ValueError('Downloaded Finite GNOME receipt differs from its GitHub asset')
        publication = verified_receipt(path)
    if publication['tag'] != tag or publication['releaseId'] != release['id']:
        raise ValueError('Attested receipt names a different public release')
    live_publication(client, publication)
    return publication


def protected_dispatch():
    revision = os.environ.get('GITHUB_SHA', '')
    if (os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('GITHUB_REPOSITORY') != REPOSITORY
            or os.environ.get('GITHUB_REF') != 'refs/heads/main'
            or os.environ.get('GITHUB_REF_PROTECTED') != 'true'
            or os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or os.environ.get('GITHUB_WORKFLOW_REF') != f'{REPOSITORY}/{WORKFLOW}@refs/heads/main'
            or not SHA.fullmatch(revision)):
        raise ValueError('Dakota publication requires protected main workflow dispatch')
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True, timeout=15).strip() != revision:
        raise ValueError('Publisher checkout differs from the workflow revision')
    return revision


class PolicyReader:
    """Give qualification checks only a fresh, repository-scoped GET credential."""
    def __init__(self, token, home):
        if not token or token == os.environ.get('GH_TOKEN'):
            raise ValueError('A distinct read-only release policy token is required for Dakota publication')
        self.env = {key: os.environ[key] for key in ('PATH', 'SSL_CERT_FILE', 'NIX_SSL_CERT_FILE') if key in os.environ}
        self.env.update(HOME=str(home), GH_TOKEN=token)

    def api(self, endpoint):
        return get_json(f'repos/{REPOSITORY}/{endpoint}', environment=self.env)


def require_immutable_releases(reader):
    settings = reader.api('immutable-releases')
    if not isinstance(settings, dict) or settings.get('enabled') is not True:
        raise ValueError('Repository release immutability must be enabled before publication')


def previous_release(client, selected):
    _, tag, release_id = selected
    receipt = read_attested_publication(client, tag)
    if not receipt or receipt['tag'] != tag or receipt['releaseId'] != release_id:
        raise ValueError('Previous Finite publication changed during authorization')
    return receipt


def current_approval(reader, publication):
    """A green historical merge cannot resurrect a withdrawn or ineligible review."""
    from decision_controller import authority
    from dakota_release_candidate import stamp

    def api(path):
        return get_json(path, environment=reader.env)

    number = publication['qualificationPr']
    review = authority.approval(api, REPOSITORY, number, publication['sourceRevision'])
    pull = reader.api(f'pulls/{number}')
    if (pull['merged'] is not True or pull['merge_commit_sha'] != publication['qualificationMerge']
            or pull['head']['sha'] != publication['sourceRevision']
            or stamp(review['submitted_at']) > stamp(pull['merged_at'])):
        raise ValueError('The current Finite approval does not cover this merged candidate')


def first_rc(client, tag, rc):
    if not rc or rc[1] != tag + '-rc.1':
        raise ValueError('First stable requires its own latest public RC')
    return previous_release(client, rc)


def verify_rc_audit(client, receipt):
    """Bind the public inventory to a successful inspection of this exact immutable RC."""
    import dakota_release_candidate as candidate

    ref = os.environ.get('RC_AUDIT', '')
    if not re.fullmatch(r'[1-9][0-9]{0,19}:[1-9][0-9]{0,2}', ref):
        raise ValueError('First stable requires an exact RC audit run and attempt')
    # protected_dispatch authenticates the checkout. verify_producer separately
    # checks its ancestry and unchanged qualification inputs against live main.
    revision = os.environ['GITHUB_SHA']
    run, attempt = map(int, ref.split(':'))
    path = f'actions/runs/{run}/attempts/{attempt}'
    candidate.verify_native_run(client.api(path), run, attempt, WORKFLOW, 'workflow_dispatch', revision, 'main')
    jobs = candidate.inventory(client, path + '/jobs', 'jobs')
    job = candidate.native_job(jobs, 'inspect', run, attempt, revision)
    checked = candidate.step_window(job, 'Verify the exact public ISO, signed origin and both inventories')
    uploaded = candidate.step_window(job, 'Retain the verified public inventory')
    if checked[1] > uploaded[0]:
        raise ValueError('RC inventory uploaded before inspection finished')

    # Only the trusted inspect job emits this name, after the full public audit.
    prefix = f"finite-public-{run}-{attempt}-{receipt['tag']}-{receipt['releaseId']}-"
    artifacts = candidate.inventory(client, f'actions/runs/{run}/artifacts', 'artifacts')
    artifact = candidate.selected(artifacts, lambda item: candidate.matches(
        re.escape(prefix) + r'[0-9]{10}', item.get('name')), 'RC audit inventory')
    origin = candidate.Origin(run, attempt, receipt['qualificationPr'], revision, 'main', receipt['qualificationMerge'])
    candidate.native_artifact(artifacts, origin, artifact['name'], uploaded, 4 * security.MAX_FILE)
    deadline = datetime.fromtimestamp(int(artifact['name'].removeprefix(prefix)), timezone.utc)
    security.require_fresh_decision(deadline.isoformat())


def check_first_stable(client, tag, ids):
    """Reject a direct or obsolete first-stable dispatch before reserving any draft."""
    import dakota_published_audit as audit

    if release_channel(tag) != 'stable' or audit.latest_pilot(client, 'stable', allow_missing=True):
        return
    receipt = first_rc(client, tag, audit.latest_pilot(client, 'rc', allow_missing=True))
    if (receipt['producerRun'], receipt['producerAttempt'], receipt['qualificationPr']) != ids:
        raise ValueError('First stable qualification differs from the attested RC')
    verify_rc_audit(client, receipt)


def promotion_authority(client, reader, publication, *, activating=False):
    """Never infer first-cutover authority from a missing or inaccessible release."""
    import dakota_published_audit as audit
    import dakota_release_candidate as candidate

    current_approval(reader, publication)

    def latest(channel):
        if activating and channel == 'stable':
            return audit.latest_pilot(client, channel, allow_missing=True, preceding=(tag, publication['releaseId']))
        return audit.latest_pilot(client, channel, allow_missing=True)

    channel, tag = publication['channel'], publication['tag']
    stable, rc = latest('stable'), latest('rc')
    if stable and version(tag) <= version(stable[1]):
        raise ValueError('Finite publication must advance the stable version')
    if channel == 'rc':
        if rc and version(tag) <= version(rc[1]):
            raise ValueError('Finite publication must advance the RC version')
        return
    if stable is None:
        verified = first_rc(client, tag, rc)

        def assets(receipt):
            return [(item['name'], item['size'], item['sha256']) for item in receipt['assets']]

        if (any(verified[key] != publication[key] for key in CANDIDATE_KEYS | {'nativeImage', 'compatibility'})
                or assets(verified) != assets(publication)):
            raise ValueError('Stable ISO, qualification or asset bytes differ from the attested RC')
        if not activating:
            verify_rc_audit(reader, verified)
    else:
        previous = previous_release(client, stable)
        if (previous.get('schema') != 3 or previous.get('channel') != 'stable'
                or previous.get('nativeImage') != publication['nativeImage']
                or previous.get('compatibility') != publication['compatibility']
                or previous['baseManifest'] not in (publication['updateManifest'], publication['baseManifest'])):
            raise ValueError('Incompatible or non-adjacent Finite predecessor')
        # An immutable release awaiting its public audit is not yet a live
        # upgrade source. Require the last alias and signature independently.
        previous_pin = audit.qualified_pin(client, previous)
        ids = previous['producerRun'], previous['producerAttempt'], previous['qualificationPr']
        with tempfile.TemporaryDirectory() as directory:
            public = audit.origin.isolated_environment(Path(directory) / 'public')
            try:
                audit.origin.verify_origin(previous_pin, ids, public)
            except ValueError:
                if not activating:
                    raise
                # Recovery after the exact alias moved but Latest did not.
                current = audit.qualified_pin(client, publication)
                target = publication['producerRun'], publication['producerAttempt'], publication['qualificationPr']
                audit.origin.verify_origin(current, target, public)
        if candidate.verify_stable_update(reader, publication, previous) is not True:
            raise ValueError('Missing verified direct update or compatible installer evidence')
        live_publication(client, previous)
    if latest('stable') != stable or (stable is None and latest('rc') != rc):
        raise ValueError('Finite publication order changed during authorization')


def recheck_draft(publication, revision, token):
    """Bind the attested draft to fresh merge, producer and signed-origin evidence."""
    import dakota_native_origin as origin
    from dakota_release_candidate import protected_tip, require, verify_producer

    ids = publication['producerRun'], publication['producerAttempt'], publication['qualificationPr']
    inputs = ('QUALIFICATION_RUN', 'QUALIFICATION_ATTEMPT', 'QUALIFICATION_PR')
    require(publication['publisherRevision'] == revision
            and all(os.environ.get(key) == str(value) for key, value in zip(inputs, ids)),
            'Attested Dakota draft differs from the protected dispatch')
    with tempfile.TemporaryDirectory(prefix='finite-gnome-prepublish-') as directory:
        reader = PolicyReader(token, directory)
        tip = protected_tip(reader)
        # Use the same checks as staging without downloading the ISO again.
        producer, pins, _, pilot, evidence, image = verify_producer(reader, *ids, revision)
        pin = pins['dakota.json']
        origin.check_pin(pin)
        require(producer.revision == publication['sourceRevision'] and producer.merge == publication['qualificationMerge']
                and pin['nativeImage'] == publication.get('nativeImage') == FINITE_IMAGE
                and pin['release'] == publication['baseRelease'] and pin['nativeDigest'] == publication['baseManifest']
                and pin['update']['nativeDigest'] == publication['updateManifest']
                and pilot['id'] == publication['pilotArtifactId'] and pilot['digest'] == publication['pilotArtifactDigest']
                and evidence['id'] == publication['evidenceArtifactId'] and evidence['digest'] == publication['evidenceArtifactDigest']
                and image['size_in_bytes'] == publication['isoSize'] and image['digest'] == 'sha256:' + publication['isoSha256'],
                'Attested Dakota draft differs from the current qualification')
        public = origin.isolated_environment(Path(directory) / 'public')
        origin.verify_candidate(pin, ids, public)
        client = GitHubClient(REPOSITORY)
        client.environment = reader.env.copy()
        promotion_authority(client, reader, publication)
        require_immutable_releases(reader)
        require(protected_tip(reader) == tip, 'Protected main moved during the final Dakota check. Retry the draft.')
        security.require_fresh_decision(os.environ['SCAN_EXPIRES_AT'])


def main():
    from dakota_release_candidate import matches, require, stage

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('stage', 'publish'))
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--tag', required=True)
    args = parser.parse_args()
    revision = protected_dispatch()
    version(args.tag)
    require(args.receipt.name == FINITE_ASSET, 'Expected the canonical Finite publication receipt')
    settings_token = os.environ.pop('FINITE_DAKOTA_SETTINGS_TOKEN', None)
    client = GitHubClient(REPOSITORY)
    if args.operation == 'stage':
        ids = [os.environ['QUALIFICATION_' + key] for key in ('RUN', 'ATTEMPT', 'PR')]
        require(all(matches(r'[1-9][0-9]{0,19}', value) for value in ids) and len(ids[1]) <= 3,
                'Expected an exact qualification run, attempt and merged PR')
        run, attempt, pr = map(int, ids)
        check_first_stable(client, args.tag, (run, attempt, pr))
        publisher = {'publisherRun': int(os.environ['GITHUB_RUN_ID']),
                     'publisherAttempt': int(os.environ['GITHUB_RUN_ATTEMPT']), 'publisherRevision': revision}
        with tempfile.TemporaryDirectory(prefix='finite-release-', dir=args.receipt.parent) as directory:
            assets = Path(directory) / 'media'
            # Both paths are read-only. The artifact reader installs file limits
            # via preexec_fn, so it needs its own single-threaded process.
            with ProcessPoolExecutor(max_workers=1, mp_context=get_context('spawn')) as worker:
                media = worker.submit(stage, client, run, attempt, pr, revision, assets)
                started = monotonic()
                scan = security.execute(action='signed', run=run, attempt=attempt, pr=pr, output=Path(directory) / 'scan')
                print(f'Signed candidate inspected in {monotonic() - started:.1f}s', flush=True)
                candidate = media.result()
            security.require_fresh_decision(scan['expiresAt'])
            publish(client, finite_candidate(candidate, args.tag), assets, publisher, args.receipt)
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            print('expires_at=' + scan['expiresAt'], file=output)
    else:
        publication = verified_receipt(args.receipt)
        if publication['tag'] != args.tag:
            raise ValueError('Publication differs from the exact dispatched Finite tag')
        finalize(client, publication, recheck=lambda payload: recheck_draft(payload, revision, settings_token))
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            print('tag=' + publication['tag'], file=output)
            print('release_id=' + str(publication['releaseId']), file=output)
        print(f'Published https://github.com/{REPOSITORY}/releases/tag/{publication["tag"]}')


if __name__ == '__main__':
    main()
