#!/usr/bin/env python3
"""Check retained Native qualification evidence without publishing images or media."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

import publication

ROOT = publication.upstream.ROOT
HISTORICAL_DEV = 'finite-native-dev'
STABLE = 'finite-native'
REPOSITORY = publication.upstream.REPOSITORY
WORKFLOW = 'closure-labs/finite/.github/workflows/build.yml@refs/heads/main'
BOOT_FLAGS = ('secureBoot', 'encryptedRoot', 'selinuxEnforcing', 'efiUpdaterSucceeded')
BOOT_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
HASH = re.compile(r'[0-9a-f]{64}')


def read(path, binary=False):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 4 * 1024**2:
        raise ValueError(f'Missing or oversized native publication evidence: {path.name}')
    data = path.read_bytes()
    return data if binary else json.loads(data)


def matching_boot(facts, proof, profile):
    return (facts.get('profile') == profile and facts.get('bootableRootDigest') == proof['bootableRootDigest']
            and facts.get('installedUkiSha256') in {uki['sha256'] for uki in proof['ukis']}
            and BOOT_ID.fullmatch(str(facts.get('bootId')))
            and facts.get('loaderPath') == r'\EFI\finite\grubx64.efi'
            and all(facts.get(flag) is True for flag in BOOT_FLAGS))


def validate_vm(directory, record, image, run, attempt, seal, sealed_artifact, *, profile, root=ROOT):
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


def verify(evidence, vm, revision, run, attempt, sealed_artifact, root, profile):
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
    validate_vm(vm, record, image, run, attempt, json.loads(receipt), sealed_artifact,
                profile=profile, root=root)
    publication.security.verify(evidence / f'security-{profile}', image)
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('operation', choices=('verify',))
    parser.add_argument('--profile', choices=(STABLE, HISTORICAL_DEV), required=True)
    parser.add_argument('--evidence', type=Path, default=ROOT / '.bluebuild')
    parser.add_argument('--vm', type=Path, required=True)
    args = parser.parse_args()
    env = os.environ
    if (env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_WORKFLOW_REF') != WORKFLOW
            or env.get('GITHUB_REPOSITORY') != publication.REPOSITORY or env.get('GITHUB_REF') != 'refs/heads/main'):
        parser.error('Native evidence verification requires the protected workflow on Finite main')
    image = verify(args.evidence, args.vm, env['GITHUB_SHA'], env['GITHUB_RUN_ID'], env['VM_ATTEMPT'],
                   env['SEALED_EVIDENCE'], ROOT, args.profile)
    print(image)


if __name__ == '__main__':
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Native verification stopped: {error}')
