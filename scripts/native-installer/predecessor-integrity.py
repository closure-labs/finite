#!/usr/bin/env python3
"""Reuse an independent protected OCI import for the same signed public predecessor."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'scripts/ci'), str(ROOT / 'scripts/bluebuild')]
import archive_read
import native_oci

REPO = 'closure-labs/finite'
PROFILE = 'finite-native-dev'
VM_JOB = 'Verify exact production image and boot its ISO'
WORKFLOWS = {'.github/workflows/native-production-validation.yml': VM_JOB,
             '.github/workflows/build.yml': 'Native production / ' + VM_JOB}
UPLOAD = 'Retain production candidate and VM evidence'
VERIFIER_INPUTS = ['scripts/bluebuild/verify-native-oci.py', 'scripts/bluebuild/native_oci.py',
                   'lib/native-bootc.nix', 'lib/ci-tools.nix', 'sources/native-bootc.json',
                   'sources/native-composefs-verifier.json', 'sources/boot-signing.json', 'flake.lock']


def api(endpoint):
    return json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/actions/{endpoint}'], timeout=10))


def previous_artifacts(revision):
    runs = api(f'runs?branch=main&head_sha={revision}&per_page=100')['workflow_runs']
    protected = [run for run in runs if run.get('path') in WORKFLOWS
                 and run.get('head_sha') == revision and run.get('head_branch') == 'main'
                 and run.get('event') in ('push', 'schedule', 'workflow_dispatch')
                 and run['repository']['full_name'] == run['head_repository']['full_name'] == REPO]
    for run in protected[:4]:
        rid, attempt = run['id'], run['run_attempt']
        jobs = api(f'runs/{rid}/attempts/{attempt}/jobs?per_page=100')['jobs']
        windows = [(step['started_at'], step['completed_at']) for job in jobs
                   if job['name'] == WORKFLOWS[run['path']] and job['conclusion'] == 'success'
                   and job['run_id'] == rid and job['run_attempt'] == attempt and job['head_sha'] == revision
                   for step in job['steps'] if step['name'] == UPLOAD and step['conclusion'] == 'success']
        if len(windows) != 1:
            continue
        name = f'native-production-evidence-{PROFILE}-{rid}-{attempt}'
        matches = api(f'runs/{rid}/artifacts?name={name}&per_page=2')['artifacts']
        if len(matches) != 1:
            continue
        artifact = matches[0]
        source = artifact['workflow_run']
        if (artifact['name'] == name and artifact['expired'] is False and source['id'] == rid
                and source['repository_id'] == source['head_repository_id'] == run['repository']['id']
                and source['head_branch'] == 'main' and source['head_sha'] == revision
                and windows[0][0] <= artifact['created_at'] <= windows[0][1]):
            yield artifact, str(rid), str(attempt)


def receipt(zipped, digest, revision, run, attempt, lock, cert):
    entries = dict(archive_read.members(zipped, max_files=1500, max_bytes=128 * 1024**2))

    def read(name):
        entry = entries[name]
        if entry.file_size > 1024**2:
            raise ValueError('Oversized predecessor receipt')
        return json.loads(zipped.read(entry))

    proof = read('production-input.json')
    verified = read('registry-integrity.json')
    if (proof.get('schema') != 1 or proof.get('profile') != PROFILE
            or proof.get('image') != 'ghcr.io/' + REPO + '@' + digest or proof.get('sourceRevision') != revision
            or proof.get('producerRun') != run or proof.get('producerAttempt') != attempt
            or verified.get('schema') != 1 or verified.get('strictVerity') is not True
            or verified.get('validationOnly') is not False or verified.get('importer') != lock
            or verified.get('importerBinarySha256') not in [lock['bootcSha256'], *lock.get('additionalBootcSha256', [])]
            or proof.get('bootCertificateDerSha256') != cert or verified.get('certificateDerSha256') != cert
            or any(not proof.get(key) or proof[key] != verified.get(key) for key in ('archiveSha256', 'ukis', 'bootableRootDigest'))):
        raise ValueError('Prior import does not authenticate this predecessor and verifier')
    return verified


def bind_archive(path, digest):
    # OCI transports can serialize identical blobs into different outer tars.
    # Authenticate the manifest and each layer before binding the local tar hash.
    image = native_oci.Image(path)
    try:
        if image.index['manifests'][0]['digest'] != digest:
            raise ValueError('Downloaded predecessor manifest differs')
        for layer in image.manifest['layers']:
            member = image.members[native_oci.blob_name(layer)]
            with image.archive.extractfile(member) as stream:
                if member.size != layer['size'] or 'sha256:' + hashlib.file_digest(stream, 'sha256').hexdigest() != layer['digest']:
                    raise ValueError('Downloaded predecessor layer differs')
    finally:
        image.close()
    return native_oci.sha256(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision')
    parser.add_argument('digest')
    parser.add_argument('archive', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if not re.fullmatch('[a-f0-9]{40}', args.revision) or not re.fullmatch('sha256:[a-f0-9]{64}', args.digest):
        raise ValueError('Invalid predecessor identity')
    subprocess.run(['git', 'diff', '--quiet', args.revision, 'HEAD', '--', *VERIFIER_INPUTS], check=True)
    lock = json.loads((ROOT / 'sources/native-composefs-verifier.json').read_bytes())
    cert = json.loads((ROOT / 'sources/boot-signing.json').read_bytes())['certificateDerSha256']
    for artifact, run, attempt in previous_artifacts(args.revision):
        with archive_read.single_archive_reader(artifact, REPO, max_bytes=16 * 1024**2, timeout=15) as stream:
            with zipfile.ZipFile(stream) as zipped:
                verified = receipt(zipped, args.digest, args.revision, run, attempt, lock, cert)
        verified['archiveSha256'] = bind_archive(args.archive, args.digest)
        verified['reusedFrom'] = {'run': run, 'attempt': attempt, 'artifactId': artifact['id']}
        args.output.write_text(json.dumps(verified) + '\n')
        print(f'Reused predecessor import from protected native run {run}, attempt {attempt}', flush=True)
        return
    raise ValueError('No matching native import was retained')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        sys.exit(f'Fresh independent predecessor import required: {error}')
