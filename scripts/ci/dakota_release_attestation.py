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
from release_set import GitHubClient


REPOSITORY = 'closure-labs/finite'
WORKFLOW = '.github/workflows/dakota-iso-reconciliation.yml'
TAG = re.compile(r'finite-gnome-pilot-[1-9][0-9]*-[1-9][0-9]*')
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
RECEIPT_LIMIT = 64 * 1024


def verified_receipt(path):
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
            or os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or os.environ.get('GITHUB_WORKFLOW_REF') != f'{REPOSITORY}/{WORKFLOW}@refs/heads/main'
            or not SHA.fullmatch(revision)):
        raise ValueError('Dakota publication requires protected main workflow dispatch')
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True, timeout=15).strip() != revision:
        raise ValueError('Publisher checkout differs from the workflow revision')
    return revision


def require_immutable_releases(token):
    if not token:
        raise ValueError('A read-only release policy token is required for Dakota publication')
    settings = GitHubClient(REPOSITORY, token=token).api('immutable-releases')
    if not isinstance(settings, dict) or settings.get('enabled') is not True:
        raise ValueError('Repository release immutability must be enabled before publication')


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
        require_immutable_releases(settings_token)
        finalize(client, publication)
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            print('tag=' + publication['tag'], file=output)
        print(f'Published https://github.com/{REPOSITORY}/releases/tag/{publication["tag"]}')


if __name__ == '__main__':
    main()
