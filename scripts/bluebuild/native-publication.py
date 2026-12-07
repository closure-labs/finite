#!/usr/bin/env python3
"""Publish only the exact signed native digest accepted by production qualification."""

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

import publication
from github_api import get_metadata, metadata_operation

ROOT = publication.upstream.ROOT
PROFILE = 'finite-native-dev'
STABLE = 'finite-native'
REPOSITORY = publication.upstream.REPOSITORY
WORKFLOW = 'closure-labs/finite/.github/workflows/build.yml@refs/heads/main'
BOOT_FLAGS = ('secureBoot', 'encryptedRoot', 'selinuxEnforcing', 'efiUpdaterSucceeded')
BOOT_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
HASH = re.compile(r'[0-9a-f]{64}')
NATIVE_ISO_UPLOAD = 'Retain the VM-qualified ISO'
NATIVE_VM_JOB = 'Native production / Verify exact production image and boot its ISO'
REPOSITORY_ID = 1293375784
MAX_ISO_ARCHIVE = 64 * 1024**3


def read(path, binary=False):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 4 * 1024**2:
        raise ValueError(f'Missing or oversized native publication evidence: {path.name}')
    data = path.read_bytes()
    return data if binary else json.loads(data)


def matching_boot(facts, proof, profile=PROFILE):
    return (facts.get('profile') == profile and facts.get('bootableRootDigest') == proof['bootableRootDigest']
            and facts.get('installedUkiSha256') in {uki['sha256'] for uki in proof['ukis']}
            and BOOT_ID.fullmatch(str(facts.get('bootId')))
            and facts.get('loaderPath') == r'\EFI\finite\grubx64.efi'
            and all(facts.get(flag) is True for flag in BOOT_FLAGS))


def validate_vm(directory, record, image, run, attempt, seal, sealed_artifact, *, profile=PROFILE, root=ROOT):
    proof = read(directory / 'production-input.json')
    acceptance = read(directory / 'production-acceptance.json')
    installation = read(directory / 'installation.json')
    if (proof.get('schema') != 1 or proof.get('image') != image or proof.get('profile') != profile
            or proof.get('producerRun') != run or proof.get('producerAttempt') != attempt
            or proof.get('artifact') != sealed_artifact or proof.get('sourceRevision') != record['revision']
            or proof.get('bootCertificateDerSha256') != seal['certificateDerSha256']
            or proof.get('bootableRootDigest') != seal['bootableRootDigest']
            or proof.get('ukis') != seal['integrity']['ukis']
            or installation.get('validationOnly') is not False or installation.get('migrationRehearsal', False)
            or installation.get('payload') != image or installation.get('payloadTag') != REPOSITORY + ':' + profile
            or installation.get('finiteRevision') != record['revision']
            or acceptance.get('schema') != 1 or acceptance.get('validationOnly') is not False
            or acceptance.get('image') != image or acceptance.get('sourceRevision') != record['revision']
            or acceptance.get('bootCertificateDerSha256') != proof['bootCertificateDerSha256']
            or acceptance.get('freshAccepted') is not True or acceptance.get('recoveryKeyUnlock') is not True
            or not matching_boot(acceptance, proof, profile)):
        raise ValueError('Native image lacks the exact production encrypted Secure Boot receipt')

    prompts = acceptance.get('graphicalUnlockBoots', {})
    if (set(prompts) != {'graphical', 'details'} or
            any(not matching_boot(boot, proof, profile) or boot.get('displayManagerActive') is not True
                or boot.get('unlockAgent') != 'systemd-ask-password-plymouth.service'
                for boot in prompts.values()) or
            len({acceptance.get('bootId'), *(boot.get('bootId') for boot in prompts.values())}) != 3):
        raise ValueError('Native publication requires both authenticated graphical unlock modes')

    previous = record['publishedDigest']
    if profile == STABLE:
        predecessor_path = ROOT / 'scripts/native-installer/native_predecessor.py'
        previous = runpy.run_path(str(predecessor_path))['stable_predecessor'](previous, image.split('@')[1], root)
    if previous and previous != image.split('@')[1]:
        lifecycle = read(directory / 'production-lifecycle.json')
        predecessor = lifecycle.get('predecessor', {})
        boots = lifecycle.get('boots', {})
        expected = {'predecessor': predecessor, 'candidate': proof, 'rollback': predecessor}
        persistence = {'/etc/finite-validation-persistence': True, '/var/lib/finite-validation-persistence': True}
        if profile == STABLE:
            persistence['/nix/.finite-validation-persistence'] = True
        if (lifecycle.get('schema') != 1 or lifecycle.get('image') != image
                or lifecycle.get('switchAccepted') is not True or lifecycle.get('rollbackAccepted') is not True
                or predecessor.get('image') != REPOSITORY + '@' + previous
                or predecessor.get('bootCertificateDerSha256') != proof['bootCertificateDerSha256']
                or predecessor.get('bootableRootDigest') == proof['bootableRootDigest']
                or set(boots) != set(expected)
                or any(not matching_boot(boots[name], expected[name], profile) for name in expected)
                or boots['candidate'].get('unlockAgent') != 'systemd-ask-password-plymouth.service'
                or boots['candidate'].get('displayManagerActive') is not True
                or len({acceptance.get('bootId'), *(boot.get('bootId') for boot in boots.values())}) != 4
                or any(boot.get('persistence') != persistence for boot in boots.values())):
            raise ValueError('Native image lacks exact update and rollback evidence for the selected predecessor')
    if profile == STABLE:
        validate_stable_migration(directory, proof, seal, acceptance)
    return proof, acceptance, previous


def validate_stable_migration(directory, proof, seal, acceptance):
    report = read(directory / 'migration-acceptance.json')
    identity = ('profile', 'image', 'sourceRevision', 'producerRun', 'producerAttempt', 'artifact',
                'bootCertificateDerSha256')
    boot = report.get('boots', {}).get('nativeBootNext', {})
    if (report.get('schema') != 1 or report.get('validationOnly') is not False
            or any(report.get(key) != proof[key] for key in identity)
            or not HASH.fullmatch(str(acceptance.get('isoSha256')))
            or report.get('rescueIsoSha256') != acceptance['isoSha256']
            or report.get('installationManifestSha256') != hashlib.sha256(
                read(directory / 'installation.json', binary=True)).hexdigest()
            or report.get('nativeRootDigest') != proof['bootableRootDigest']
            or not seal.get('kernelRelease') or report.get('nativeKernelRelease') != seal['kernelRelease']
            or acceptance.get('kernelRelease') != seal['kernelRelease']
            or boot.get('installedUkiSha256') not in {uki['sha256'] for uki in proof['ukis']}):
        raise ValueError('Stable native publication lacks the exact Btrfs migration receipt')
    verify = runpy.run_path(str(ROOT / 'scripts/native-installer/migration_result.py'))['verify_production_result']
    verify(report, proof)


def timestamp(value):
    return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')


def stable_iso_publication(proof, acceptance, env):
    values = (proof.get('producerRun'), proof.get('producerAttempt'), env.get('GITHUB_RUN_ATTEMPT'),
              env.get('NATIVE_ISO_ARTIFACT_ID'))
    if any(not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', value) for value in values):
        raise ValueError('Stable Native ISO requires an exact run, attempt and artifact ID')
    run, qualification_attempt, promotion_attempt, artifact_id = map(int, values)
    upload_digest = (env.get('NATIVE_ISO_ARTIFACT_DIGEST') or '').removeprefix('sha256:')
    iso_sha256 = acceptance.get('isoSha256')
    if (proof.get('profile') != STABLE or qualification_attempt > promotion_attempt or not HASH.fullmatch(upload_digest)
            or not isinstance(iso_sha256, str) or not HASH.fullmatch(iso_sha256)):
        raise ValueError('Stable Native ISO requires an exact artifact and qualified ISO digest')
    name = f'native-production-iso-{STABLE}-{run}-{qualification_attempt}'
    source = proof['sourceRevision']
    prefix = f'repos/{publication.REPOSITORY}/actions'
    with metadata_operation(total=60, max_reads=4):
        pages = get_metadata(f'{prefix}/runs/{run}/attempts/{qualification_attempt}/jobs?per_page=100', collection='jobs')
        jobs = [job for page in pages for job in page['jobs'] if job.get('name') == NATIVE_VM_JOB]
        if len(jobs) != 1:
            raise ValueError('Stable Native ISO requires one original production VM job')
        job = jobs[0]
        if (job.get('run_id') != run or job.get('run_attempt') != qualification_attempt
                or job.get('head_sha') != source or job.get('status') != 'completed' or job.get('conclusion') != 'success'):
            raise ValueError('Stable Native ISO differs from the successful VM attempt')
        uploads = [step for step in job['steps'] if step.get('name') == NATIVE_ISO_UPLOAD]
        if len(uploads) != 1 or uploads[0].get('status') != 'completed' or uploads[0].get('conclusion') != 'success':
            raise ValueError('Stable Native ISO requires a successful original media upload')
        start, end = (timestamp(uploads[0][key]) for key in ('started_at', 'completed_at'))
        artifact = get_metadata(f'{prefix}/artifacts/{artifact_id}')
    binding = {'id': run, 'head_sha': source, 'head_branch': 'main',
               'repository_id': REPOSITORY_ID, 'head_repository_id': REPOSITORY_ID}
    observed = artifact.get('workflow_run') or {}
    if (artifact.get('id') != artifact_id or artifact.get('name') != name or artifact.get('expired') is not False
            or artifact.get('digest') != 'sha256:' + upload_digest or type(artifact.get('size_in_bytes')) is not int
            or not 0 < artifact['size_in_bytes'] <= MAX_ISO_ARCHIVE
            or any(observed.get(key) != value for key, value in binding.items())
            or not start <= timestamp(artifact.get('created_at')) <= end):
        raise ValueError('Stable Native ISO artifact differs from its protected run, upload or checksum')
    return {'schema': 1, 'profile': STABLE, 'image': proof['image'], 'sourceRevision': source, 'producerRun': run,
            'qualificationAttempt': qualification_attempt, 'promotionAttempt': promotion_attempt, 'isoSha256': iso_sha256,
            'artifactId': artifact_id, 'artifactName': name, 'artifactDigest': artifact['digest']}


def prepare(evidence, vm, revision, run, attempt, sealed_artifact, root, profile=PROFILE):
    record = read(evidence / f'{profile}-publication.json')
    reference = evidence / f'{profile}-image-ref.txt'
    if reference.is_symlink() or not reference.is_file() or reference.stat().st_size > 256:
        raise ValueError('Invalid native image reference')
    image = reference.read_text().strip()
    if not image.startswith(REPOSITORY + '@'):
        raise ValueError('Native image must be in the Finite repository')
    digest = publication.upstream.digest(image.split('@')[1])
    recipe = publication.upstream.recipe(profile, root)
    info = publication.upstream.inspect(image)
    publication.validate_candidate(profile, digest, revision, record, image, info, recipe,
                                   publication.upstream.image_identity(profile, root))
    if (record.get('qualify') is not True or record.get('previousDigest') != record['publishedDigest']
            or record.get('recoveryReason') or (info.get('Labels') or {}).get(
                'io.finite.boot-architecture') != 'native-composefs'):
        raise ValueError('Native publication does not match its captured public predecessor')
    receipt = read(evidence / f'{profile}-native-seal.json', binary=True)
    publication.validate_boot_seal(record, receipt, digest, revision, root)
    proof, acceptance, _ = validate_vm(vm, record, image, run, attempt, json.loads(receipt), sealed_artifact,
                                       profile=profile, root=root)
    publication.security.verify(evidence / f'security-{profile}', image)
    return record, image, digest, proof, acceptance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('verify', 'promote'))
    parser.add_argument('--profile', choices=(PROFILE, STABLE), default=PROFILE)
    parser.add_argument('--evidence', type=Path, default=ROOT / '.bluebuild')
    parser.add_argument('--vm', type=Path, required=True)
    args = parser.parse_args()
    env = os.environ
    if (env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_WORKFLOW_REF') != WORKFLOW
            or env.get('GITHUB_REPOSITORY') != publication.REPOSITORY or env.get('GITHUB_REF') != 'refs/heads/main'):
        parser.error('Native publication requires the protected workflow on Finite main')
    record, image, digest, proof, acceptance = prepare(
        args.evidence, args.vm, env['GITHUB_SHA'], env['GITHUB_RUN_ID'], env['VM_ATTEMPT'],
        env['SEALED_EVIDENCE'], ROOT, args.profile)
    if args.operation == 'promote':
        iso_publication = stable_iso_publication(proof, acceptance, env) if args.profile == STABLE else None
        subprocess.run(['cosign', 'verify', '--new-bundle-format=false', '--key', str(ROOT / 'cosign.pub'), image],
                       check=True, stdout=subprocess.DEVNULL, timeout=150)
        target = REPOSITORY + ':' + args.profile
        observed = publication.upstream.inspect(target, allow_missing=True)
        # A prior attempt may have moved the tag without retaining a receipt.
        already_promoted = observed is not None and observed['Digest'] == digest
        state = {**record, 'publishedDigest': digest} if already_promoted else record
        publication.promotion_state(state, recheck_main=args.profile == STABLE)
        if not already_promoted:
            subprocess.run(['skopeo', '--command-timeout', '90s', 'copy', '--retry-times', '3', '--all',
                            '--preserve-digests', 'docker://' + image, 'docker://' + target], check=True, timeout=150)
        if publication.upstream.inspect(target)['Digest'] != digest:
            raise ValueError('Promoted native tag does not match the tested digest')
        verification = {**record, 'image': image, 'accepted': True}
        (args.evidence / f'{args.profile}-promoted.json').write_text(json.dumps(verification, indent=2) + '\n')
        if iso_publication:
            (args.evidence / 'native-iso-publication.json').write_text(json.dumps(iso_publication, indent=2) + '\n')
    print(image)


if __name__ == '__main__':
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Native publication stopped: {error}')
