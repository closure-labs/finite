"""Carry the exact qualified Native stable ISO as ciphertext across Actions jobs."""
import argparse
from datetime import datetime
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

import archive_read
import github_api
from github_api import get_metadata, metadata_operation


REPOSITORY = 'closure-labs/finite'
REPOSITORY_ID = 1293375784
IMAGE = 'ghcr.io/' + REPOSITORY
ISO = 'finite-native-installer-finite-native.iso'
CIPHERTEXT = ISO + '.age'
RECIPIENT = re.compile(r'age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}')
IDENTITY = re.compile(r'AGE-SECRET-KEY-1[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}')
HASH = re.compile(r'[0-9a-f]{64}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
REVISION = re.compile(r'[0-9a-f]{40}')
LIMIT = 16 * 1024**3
VM_JOB = 'Native production / Verify exact production image and boot its ISO'
STAGING_STEP = 'Retain encrypted Native stable media'
INTENT_NAME = 'native-stable-iso-intent'
INTENT_FILE = 'native-iso-intent.json'
ENVIRONMENT = 'native-iso-publication'


def positive(value):
    return type(value) is int and 0 < value < 10**20


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def official_name(run, attempt):
    return f'native-production-iso-finite-native-{run}-{attempt}'


def ciphertext_name(run, attempt):
    return f'native-production-iso-encrypted-finite-native-{run}-{attempt}'


def checksums(iso, installation):
    return f'{iso}  {ISO}\n{installation}  installation.json\n'.encode()


def file_hash(path, limit=LIMIT):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError(f'Missing or oversized Native stable ISO input: {path.name}')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_plaintext(directory, iso_sha256, installation_sha256):
    checksum = directory / 'SHA256SUMS'
    if (checksum.is_symlink() or not checksum.is_file() or checksum.stat().st_size > 1024
            or checksum.read_bytes() != checksums(iso_sha256, installation_sha256)
            or file_hash(directory / 'installation.json', 1024**2) != installation_sha256
            or file_hash(directory / ISO) != iso_sha256):
        raise ValueError('Native stable ISO bytes differ from the exact qualified media')


def validate_recipient(recipient):
    if not matches(RECIPIENT, recipient):
        raise ValueError('Configure the dedicated Native stable ISO age recipient')
    subprocess.run(['age', '--encrypt', '--recipient', recipient], input=b'',
                   stdout=subprocess.DEVNULL, check=True, timeout=10)


def encrypt(directory, output, recipient, iso_sha256):
    verify_plaintext(directory, iso_sha256, file_hash(directory / 'installation.json', 1024**2))
    output.mkdir(mode=0o700)
    subprocess.run(['age', '--encrypt', '--recipient', recipient, '--output',
                    str(output / CIPHERTEXT), str(directory / ISO)], check=True, timeout=600)


def origin(artifact, intent, *, name):
    binding = artifact.get('workflow_run') or {}
    return (artifact.get('name') == name and positive(artifact.get('id'))
            and positive(artifact.get('size_in_bytes')) and artifact['size_in_bytes'] <= LIMIT
            and matches(DIGEST, artifact.get('digest')) and artifact.get('expired') is False
            and binding.get('id') == intent['producerRun'] and binding.get('head_sha') == intent['sourceRevision']
            and binding.get('head_branch') == 'main'
            and binding.get('repository_id') == binding.get('head_repository_id') == REPOSITORY_ID)


def artifact_metadata(artifact_id):
    return get_metadata(f'repos/{REPOSITORY}/actions/artifacts/{artifact_id}')


def require_main_only_environment(*, public=False):
    endpoint = f'repos/{REPOSITORY}/environments/{ENVIRONMENT}'
    with metadata_operation(total=30, max_reads=2) as operation:
        read = operation.read
        if public:
            read = partial(github_api.get_json, public=True, missing=True, deadline=operation.deadline)
        environment = read(endpoint)
        if (not isinstance(environment, dict) or environment.get('name') != ENVIRONMENT
                or environment.get('can_admins_bypass') is not False
                or environment.get('deployment_branch_policy') != {
                    'protected_branches': False, 'custom_branch_policies': True}):
            raise ValueError('Native ISO publication requires the dedicated main-only environment')
        listing = read(endpoint + '/deployment-branch-policies?per_page=2')
    policies = listing.get('branch_policies') if isinstance(listing, dict) else None
    if (not isinstance(policies, list) or len(policies) != 1
            or type(listing.get('total_count')) is not int or listing['total_count'] != 1
            or not isinstance(policies[0], dict) or not positive(policies[0].get('id'))
            or (policies[0].get('name'), policies[0].get('type')) != ('main', 'branch')):
        raise ValueError('Native ISO publication requires the dedicated main-only environment')


def timestamp(value):
    return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')


def step_uploaded(artifact, intent, attempt, job_name, step_name):
    url = f'repos/{REPOSITORY}/actions/runs/{intent["producerRun"]}/attempts/{attempt}/jobs?per_page=100'
    with metadata_operation(total=60, max_reads=4):
        pages = get_metadata(url, collection='jobs')
    jobs = [job for page in pages for job in page['jobs'] if job.get('name') == job_name]
    if len(jobs) != 1:
        return False
    job = jobs[0]
    uploads = [step for step in job['steps'] if step.get('name') == step_name]
    if (job.get('run_id') != intent['producerRun'] or job.get('run_attempt') != attempt
            or job.get('head_sha') != intent['sourceRevision'] or job.get('status') != 'completed'
            or job.get('conclusion') != 'success' or len(uploads) != 1
            or uploads[0].get('status') != 'completed' or uploads[0].get('conclusion') != 'success'):
        return False
    return timestamp(uploads[0]['started_at']) <= timestamp(artifact['created_at']) <= timestamp(uploads[0]['completed_at'])


def read_intent(path):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size < 32768:
        raise ValueError('Missing or oversized Native stable ISO intent')
    return validate_intent(json.loads(path.read_bytes()))


def validate_intent(intent):
    keys = {'schema', 'kind', 'profile', 'image', 'sourceRevision', 'producerRun', 'qualificationAttempt',
            'promotionAttempt', 'isoSha256', 'installationSha256', 'artifactName', 'ciphertextArtifactId',
            'ciphertextArtifactDigest', 'previousDigest', 'recipient'}
    if (not isinstance(intent, dict) or set(intent) != keys or type(intent['schema']) is not int
            or intent['schema'] != 1 or intent['kind'] != 'native-stable-iso-intent' or intent['profile'] != 'finite-native'
            or not isinstance(intent['image'], str) or not intent['image'].startswith(IMAGE + '@')
            or not matches(DIGEST, intent['image'].removeprefix(IMAGE + '@'))
            or not matches(REVISION, intent['sourceRevision'])
            or not all(positive(intent[k]) for k in ('producerRun', 'qualificationAttempt',
                                                   'promotionAttempt', 'ciphertextArtifactId'))
            or intent['qualificationAttempt'] > intent['promotionAttempt']
            or not matches(HASH, intent['isoSha256']) or not matches(HASH, intent['installationSha256'])
            or intent['artifactName'] != official_name(intent['producerRun'], intent['qualificationAttempt'])
            or not matches(DIGEST, intent['ciphertextArtifactDigest'])
            or (intent['previousDigest'] != '' and not matches(DIGEST, intent['previousDigest']))
            or not matches(RECIPIENT, intent['recipient'])):
        raise ValueError('Invalid Native stable ISO intent')
    return intent


def stage_artifact(intent):
    artifact = artifact_metadata(intent['ciphertextArtifactId'])
    name = ciphertext_name(intent['producerRun'], intent['qualificationAttempt'])
    if (not origin(artifact, intent, name=name) or artifact['id'] != intent['ciphertextArtifactId']
            or artifact['digest'] != intent['ciphertextArtifactDigest']
            or not step_uploaded(artifact, intent, intent['qualificationAttempt'], VM_JOB, STAGING_STEP)):
        raise ValueError('Encrypted Native stable ISO does not originate from the exact qualification upload')
    return artifact


def verify_durable_intent(intent, artifact_id, digest):
    if not positive(artifact_id) or not matches(DIGEST, digest):
        raise ValueError('Missing durable Native stable ISO intent receipt')
    artifact = artifact_metadata(artifact_id)
    name = f'{INTENT_NAME}-{intent["producerRun"]}-{intent["promotionAttempt"]}'
    if (not origin(artifact, intent, name=name) or artifact['id'] != artifact_id
            or artifact['digest'] != digest):
        raise ValueError('Native stable ISO intent archive has the wrong upload identity')
    with archive_read.single_archive_reader(artifact, REPOSITORY, max_bytes=32768, timeout=90) as archive:
        with zipfile.ZipFile(archive) as zipped:
            items = list(archive_read.members(zipped, max_files=1, max_bytes=32768))
            if len(zipped.infolist()) != 1 or len(items) != 1 or items[0][0] != INTENT_FILE:
                raise ValueError('Unexpected durable Native stable ISO intent archive inventory')
            if json.loads(b''.join(archive_read.chunks(zipped, items[0][1]))) != intent:
                raise ValueError('Durable Native stable ISO intent changed before the tag write')


def decrypt(intent, evidence, output, identity):
    if not matches(IDENTITY, identity):
        raise ValueError('Configure the dedicated Native stable ISO age identity')
    artifact = stage_artifact(intent)
    output.mkdir(mode=0o700)
    try:
        with tempfile.TemporaryDirectory(prefix='finite-iso-identity-') as directory:
            key = Path(directory) / 'age-identity'
            key.touch(mode=0o600, exist_ok=False)
            key.write_text(identity + '\n')
            public = subprocess.check_output(['age-keygen', '-y', str(key)], text=True, timeout=10).strip()
            if public != intent['recipient']:
                raise ValueError('Native stable ISO age identity differs from the qualified transport recipient')
            with archive_read.single_archive_reader(artifact, REPOSITORY, max_bytes=LIMIT, timeout=1800) as archive:
                with zipfile.ZipFile(archive) as zipped:
                    items = list(archive_read.members(zipped, max_files=1, max_bytes=LIMIT))
                    if len(zipped.infolist()) != 1 or len(items) != 1 or items[0][0] != CIPHERTEXT:
                        raise ValueError('Unexpected encrypted Native stable ISO archive inventory')
                    with subprocess.Popen(['age', '--decrypt', '--identity', str(key), '--output',
                                           str(output / ISO)], stdin=subprocess.PIPE) as age:
                        try:
                            for chunk in archive_read.chunks(zipped, items[0][1]):
                                age.stdin.write(chunk)
                            age.stdin.close()
                            if age.wait(timeout=600):
                                raise ValueError('Native stable ISO decryption failed')
                        except BaseException:
                            age.kill()
                            raise
        for name in ('SHA256SUMS', 'installation.json'):
            shutil.copyfile(evidence / name, output / name)
        verify_plaintext(output, intent['isoSha256'], intent['installationSha256'])
    except BaseException:
        shutil.rmtree(output)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('check-readiness', 'check-recipient', 'encrypt', 'decrypt'))
    parser.add_argument('--evidence', type=Path, default=Path('.bluebuild/native-production-evidence'))
    parser.add_argument('--media', type=Path, default=Path('.bluebuild/native-iso'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--intent', type=Path, default=Path('.bluebuild') / INTENT_FILE)
    args = parser.parse_args()
    if args.operation == 'decrypt':
        identity = os.environ.pop('FINITE_NATIVE_ISO_AGE_IDENTITY', '').removesuffix('\n')
        decrypt(read_intent(args.intent), args.evidence, args.output, identity)
    else:
        recipient = os.environ.get('FINITE_NATIVE_ISO_AGE_RECIPIENT')
        validate_recipient(recipient)
        if args.operation == 'check-readiness':
            require_main_only_environment(public=True)
        elif args.operation == 'encrypt':
            proof = json.loads((args.evidence / 'production-acceptance.json').read_bytes())
            encrypt(args.media, args.output, recipient, proof['isoSha256'])


if __name__ == '__main__':
    main()
