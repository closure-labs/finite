"""Attest and authenticate the exact Finite GNOME release receipt."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import tempfile

from dakota_release_transport import (PUBLICATION_ASSET, finalize, live_publication,
                                      publication_bytes, publish, validate_publication)
from github_api import get_json
from release_set import GitHubClient


REPOSITORY = 'closure-labs/finite'
WORKFLOW = '.github/workflows/dakota-iso-reconciliation.yml'
TAG = re.compile(r'finite-gnome-pilot-[1-9][0-9]*-[1-9][0-9]*')
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
RECEIPT_LIMIT = 64 * 1024


def verified_receipt(path, *, bundle=None):
    with path.open('rb') as source:
        raw = source.read(RECEIPT_LIMIT + 1)
    if not 0 < len(raw) <= RECEIPT_LIMIT:
        raise ValueError('Invalid Dakota publication receipt size')
    publication = validate_publication(json.loads(raw))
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
    if not TAG.fullmatch(tag):
        raise ValueError('Expected an exact Finite GNOME pilot tag')
    release = client.api(f'releases/tags/{tag}', missing=True)
    if release is None:
        return None
    receipt, = [asset for asset in release['assets'] if asset.get('name') == PUBLICATION_ASSET]
    asset_id, size, digest = receipt.get('id'), receipt.get('size'), receipt.get('digest')
    if (type(asset_id) is not int or asset_id <= 0 or type(size) is not int
            or not 0 < size <= RECEIPT_LIMIT or not isinstance(digest, str) or not DIGEST.fullmatch(digest)):
        raise ValueError('Invalid Finite GNOME release receipt asset metadata')
    with tempfile.TemporaryDirectory(prefix='finite-dakota-receipt-') as directory:
        path = Path(directory) / PUBLICATION_ASSET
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

    def protected_tip(self):
        branch = self.api('branches/main')
        sha = branch.get('commit', {}).get('sha')
        if (branch.get('name') != 'main' or branch.get('protected') is not True
                or not isinstance(sha, str) or not SHA.fullmatch(sha)):
            raise ValueError('Cannot confirm the protected main revision')
        return sha


def require_immutable_releases(reader):
    settings = reader.api('immutable-releases')
    if not isinstance(settings, dict) or settings.get('enabled') is not True:
        raise ValueError('Repository release immutability must be enabled before publication')


def recheck_draft(publication, revision, token):
    """Bind the attested draft to fresh merge, producer and signed-origin evidence."""
    import dakota_native_origin as origin
    from dakota_release_candidate import require, verify_producer

    ids = publication['producerRun'], publication['producerAttempt'], publication['qualificationPr']
    inputs = ('QUALIFICATION_RUN', 'QUALIFICATION_ATTEMPT', 'QUALIFICATION_PR')
    require(publication['publisherRevision'] == revision
            and all(os.environ.get(key) == str(value) for key, value in zip(inputs, ids)),
            'Attested Dakota draft differs from the protected dispatch')
    with tempfile.TemporaryDirectory(prefix='finite-gnome-prepublish-') as directory:
        reader = PolicyReader(token, directory)
        tip = reader.protected_tip()
        # Use the same checks as staging without downloading the ISO again.
        producer, pins, _, pilot, evidence, image = verify_producer(reader, *ids, revision)
        pin = pins['dakota.json']
        origin.check_pin(pin)
        require(producer.revision == publication['sourceRevision'] and producer.merge == publication['qualificationMerge']
                and pin['release'] == publication['baseRelease'] and pin['nativeDigest'] == publication['baseManifest']
                and pin['update']['nativeDigest'] == publication['updateManifest']
                and pilot['id'] == publication['pilotArtifactId'] and pilot['digest'] == publication['pilotArtifactDigest']
                and evidence['id'] == publication['evidenceArtifactId'] and evidence['digest'] == publication['evidenceArtifactDigest']
                and image['size_in_bytes'] == publication['isoSize'] and image['digest'] == 'sha256:' + publication['isoSha256'],
                'Attested Dakota draft differs from the current qualification')
        origin.verify_origin(pin, ids, origin.isolated_environment(Path(directory) / 'public'))
        require_immutable_releases(reader)
        require(reader.protected_tip() == tip, 'Protected main moved during the final Dakota check; retry the draft')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest='operation', required=True)
    prepare = operations.add_parser('stage')
    prepare.add_argument('--run', type=int, required=True)
    prepare.add_argument('--attempt', type=int, required=True)
    prepare.add_argument('--pr', type=int, required=True)
    prepare.add_argument('--assets', type=Path, required=True)
    prepare.add_argument('--receipt', type=Path, required=True)
    release = operations.add_parser('publish')
    release.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    revision = protected_dispatch()
    settings_token = os.environ.pop('FINITE_DAKOTA_SETTINGS_TOKEN', None)
    client = GitHubClient(REPOSITORY)
    if args.operation == 'stage':
        from dakota_release_candidate import stage

        candidate = stage(client, args.run, args.attempt, args.pr, revision, args.assets)
        publisher = {'publisherRun': int(os.environ['GITHUB_RUN_ID']),
                     'publisherAttempt': int(os.environ['GITHUB_RUN_ATTEMPT']), 'publisherRevision': revision}
        publish(client, candidate, args.assets, publisher, args.receipt)
    else:
        publication = verified_receipt(args.receipt)
        finalize(client, publication, recheck=lambda payload: recheck_draft(payload, revision, settings_token))
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            print('tag=' + publication['tag'], file=output)
        print(f'Published https://github.com/{REPOSITORY}/releases/tag/{publication["tag"]}')


if __name__ == '__main__':
    main()
