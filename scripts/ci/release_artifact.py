"""Authenticate release packet bytes against their original Actions ZIP."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import zipfile

import decision_packets
from archive_read import MAXIMUM, archive_reader, chunks, members


def bound_artifact(repository, run_id, attempt, revision, collection, *, prefix="release-set-packet"):
    expected = f'{prefix}-{run_id}-{attempt}'
    artifacts = collection(f'repos/{repository}/actions/runs/{run_id}/artifacts', 'artifacts')
    matches = [item for item in artifacts if item.get('name') == expected and item.get('expired') is False]
    if len(matches) != 1:
        raise ValueError('Missing or ambiguous original release product artifact')
    artifact = matches[0]
    binding = artifact.get('workflow_run', {})
    if (type(artifact.get('id')) is not int or artifact['id'] <= 0
            or type(artifact.get('size_in_bytes')) is not int or not 0 < artifact['size_in_bytes'] <= MAXIMUM
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', artifact.get('digest', ''))
            or binding.get('id') != run_id or binding.get('head_sha') != revision):
        raise ValueError('Original release artifact lacks immutable producer binding')
    return artifact


def verify_archive(directory, artifact, repository='closure-labs/finite', expected_files=None, *, cached_archive=None):
    """Stream hashes; never extract or execute artifact product content."""
    directory = Path(directory)
    with archive_reader(artifact, repository, cached_archive) as archive:
        files = {}
        with zipfile.ZipFile(archive) as zipped:
            for name, entry in members(zipped, max_files=decision_packets.MAX_FILES):
                if entry.file_size <= 0:
                    raise ValueError('Empty original product archive member')
                digest = hashlib.sha256()
                for chunk in chunks(zipped, entry):
                    digest.update(chunk)
                files[name] = {'sha256': digest.hexdigest(), 'size': entry.file_size}
        local = {}
        for path in directory.rglob('*'):
            if path.is_symlink():
                raise ValueError('Links in release product packet')
            if path.is_dir():
                continue
            name = path.relative_to(directory).as_posix()
            if name == 'decision-packet.json':
                continue
            decision_packets.safe_name(name)
            if not path.is_file():
                raise ValueError('Nonregular product packet member')
            local[name] = {'sha256': decision_packets.file_hash(path), 'size': path.stat().st_size}
        if local != files or (expected_files is not None and files != expected_files):
            raise ValueError('Product packet differs from authenticated original Actions archive')
        return files


MANIFEST_MEMBER = 'release-product-manifest.json'
MANIFEST_PREFIX = 'release-set-manifest'
MANIFEST_FORMAT = 'qualified-product-manifest-v1'
MANIFEST_LIMIT = 1024 * 1024


def product_manifest(producer, files):
    return {'schema': 1, 'kind': MANIFEST_FORMAT, 'runId': producer['runId'],
            'runAttempt': producer['runAttempt'], 'sourceRevision': producer['headSha'], 'files': files}


def read_manifest(artifact, producer, *, cached_archive=None):
    """Authenticate the small native record before trusting its product hashes."""
    if not 0 < artifact['size_in_bytes'] <= MANIFEST_LIMIT:
        raise ValueError('Qualified product manifest exceeds native artifact size limit')
    with archive_reader(artifact, producer['repository'], cached_archive) as archive:
        with zipfile.ZipFile(archive) as zipped:
            entries = list(members(zipped, max_files=1, max_bytes=MANIFEST_LIMIT))
            if len(entries) != 1 or entries[0][0] != MANIFEST_MEMBER:
                raise ValueError('Qualified product manifest has unexpected archive members')
            receipt = decision_packets.decode_json(b''.join(chunks(zipped, entries[0][1])))
    if (not isinstance(receipt, dict) or type(receipt.get('schema')) is not int
            or type(receipt.get('runId')) is not int or type(receipt.get('runAttempt')) is not int
            or not isinstance(receipt.get('files'), dict) or not receipt['files']
            or receipt != product_manifest(producer, receipt['files'])):
        raise ValueError('Qualified product manifest differs from its native producer')
    return receipt['files']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Write native evidence for the immutable release products')
    parser.add_argument('products', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    identity = {'runId': int(os.environ['GITHUB_RUN_ID']), 'runAttempt': int(os.environ['GITHUB_RUN_ATTEMPT']),
                'headSha': os.environ['GITHUB_SHA']}
    document = product_manifest(identity, decision_packets.inventory(args.products))
    args.output.write_text(json.dumps(document, sort_keys=True) + '\n')
