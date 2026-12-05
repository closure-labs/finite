#!/usr/bin/env python3
"""Publish only a signed native developer digest accepted by its production VM."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import publication

ROOT = publication.upstream.ROOT
PROFILE = 'finite-native-dev'
REPOSITORY = publication.upstream.REPOSITORY
WORKFLOW = 'closure-labs/finite/.github/workflows/build.yml@refs/heads/main'
BOOT_FLAGS = ('secureBoot', 'encryptedRoot', 'selinuxEnforcing', 'efiUpdaterSucceeded')
BOOT_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


def read(path, binary=False):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 4 * 1024**2:
        raise ValueError(f'Missing or oversized native publication evidence: {path.name}')
    data = path.read_bytes()
    return data if binary else json.loads(data)


def matching_boot(facts, proof):
    return (facts.get('profile') == PROFILE and facts.get('bootableRootDigest') == proof['bootableRootDigest']
            and facts.get('installedUkiSha256') in {uki['sha256'] for uki in proof['ukis']}
            and BOOT_ID.fullmatch(str(facts.get('bootId')))
            and facts.get('loaderPath') == r'\EFI\finite\grubx64.efi'
            and all(facts.get(flag) is True for flag in BOOT_FLAGS))


def validate_vm(directory, record, image, run, attempt, seal, sealed_artifact):
    proof = read(directory / 'production-input.json')
    acceptance = read(directory / 'production-acceptance.json')
    installation = read(directory / 'installation.json')
    if (proof.get('schema') != 1 or proof.get('image') != image or proof.get('profile') != PROFILE
            or proof.get('producerRun') != run or proof.get('producerAttempt') != attempt
            or proof.get('artifact') != sealed_artifact or proof.get('sourceRevision') != record['revision']
            or proof.get('bootCertificateDerSha256') != seal['certificateDerSha256']
            or proof.get('bootableRootDigest') != seal['bootableRootDigest']
            or proof.get('ukis') != seal['integrity']['ukis']
            or installation.get('validationOnly') is not False or installation.get('migrationRehearsal', False)
            or installation.get('payload') != image or installation.get('payloadTag') != REPOSITORY + ':' + PROFILE
            or installation.get('finiteRevision') != record['revision']
            or acceptance.get('schema') != 1 or acceptance.get('validationOnly') is not False
            or acceptance.get('image') != image or acceptance.get('sourceRevision') != record['revision']
            or acceptance.get('bootCertificateDerSha256') != proof['bootCertificateDerSha256']
            or acceptance.get('freshAccepted') is not True or acceptance.get('recoveryKeyUnlock') is not True
            or not matching_boot(acceptance, proof)):
        raise ValueError('Native developer image lacks the exact production encrypted Secure Boot receipt')

    prompts = acceptance.get('graphicalUnlockBoots', {})
    if (set(prompts) != {'graphical', 'details'} or
            any(not matching_boot(boot, proof) or boot.get('displayManagerActive') is not True
                or boot.get('unlockAgent') != 'systemd-ask-password-plymouth.service'
                for boot in prompts.values()) or
            len({acceptance.get('bootId'), *(boot.get('bootId') for boot in prompts.values())}) != 3):
        raise ValueError('Native developer publication requires both authenticated graphical unlock modes')

    previous = record['publishedDigest']
    if previous and previous != image.split('@')[1]:
        lifecycle = read(directory / 'production-lifecycle.json')
        predecessor = lifecycle.get('predecessor', {})
        boots = lifecycle.get('boots', {})
        expected = {'predecessor': predecessor, 'candidate': proof, 'rollback': predecessor}
        if (lifecycle.get('schema') != 1 or lifecycle.get('image') != image
                or lifecycle.get('switchAccepted') is not True or lifecycle.get('rollbackAccepted') is not True
                or predecessor.get('image') != REPOSITORY + '@' + previous
                or predecessor.get('bootCertificateDerSha256') != proof['bootCertificateDerSha256']
                or predecessor.get('bootableRootDigest') == proof['bootableRootDigest']
                or set(boots) != set(expected)
                or any(not matching_boot(boots[name], expected[name]) for name in expected)
                or boots['candidate'].get('unlockAgent') != 'systemd-ask-password-plymouth.service'
                or boots['candidate'].get('displayManagerActive') is not True
                or len({acceptance.get('bootId'), *(boot.get('bootId') for boot in boots.values())}) != 4
                or any(boot.get('persistence') != {'/etc/finite-validation-persistence': True,
                        '/var/lib/finite-validation-persistence': True} for boot in boots.values())):
            raise ValueError('Native developer image lacks exact update and rollback evidence for the public predecessor')


def prepare(evidence, vm, revision, run, attempt, sealed_artifact, root):
    record = read(evidence / f'{PROFILE}-publication.json')
    reference = evidence / f'{PROFILE}-image-ref.txt'
    if reference.is_symlink() or not reference.is_file() or reference.stat().st_size > 256:
        raise ValueError('Invalid native developer image reference')
    image = reference.read_text().strip()
    if not image.startswith(REPOSITORY + '@'):
        raise ValueError('Native developer image must be in the Finite repository')
    digest = publication.upstream.digest(image.split('@')[1])
    recipe = publication.upstream.recipe(PROFILE, root)
    info = publication.upstream.inspect(image)
    publication.validate_candidate(PROFILE, digest, revision, record, image, info, recipe,
                                   publication.upstream.image_identity(PROFILE, root))
    if (record.get('qualify') is not True or record.get('previousDigest') != record['publishedDigest']
            or record.get('recoveryReason') or (info.get('Labels') or {}).get(
                'io.finite.boot-architecture') != 'native-composefs'):
        raise ValueError('Native publication does not match its captured public predecessor')
    receipt = read(evidence / f'{PROFILE}-native-seal.json', binary=True)
    publication.validate_boot_seal(record, receipt, digest, revision, root)
    validate_vm(vm, record, image, run, attempt, json.loads(receipt), sealed_artifact)
    publication.security.verify(evidence / f'security-{PROFILE}', image)
    return record, image, digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('verify', 'promote'))
    parser.add_argument('--evidence', type=Path, default=ROOT / '.bluebuild')
    parser.add_argument('--vm', type=Path, required=True)
    args = parser.parse_args()
    env = os.environ
    if (env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_WORKFLOW_REF') != WORKFLOW
            or env.get('GITHUB_REPOSITORY') != publication.REPOSITORY or env.get('GITHUB_REF') != 'refs/heads/main'):
        parser.error('Native developer publication requires the protected workflow on Finite main')
    record, image, digest = prepare(args.evidence, args.vm, env['GITHUB_SHA'],
                                    env['GITHUB_RUN_ID'], env['VM_ATTEMPT'], env['SEALED_EVIDENCE'], ROOT)
    if args.operation == 'promote':
        subprocess.run(['cosign', 'verify', '--new-bundle-format=false', '--key', str(ROOT / 'cosign.pub'), image],
                       check=True, stdout=subprocess.DEVNULL, timeout=150)
        target = REPOSITORY + ':' + PROFILE
        observed = publication.upstream.inspect(target, allow_missing=True)
        if observed and observed['Digest'] == digest:
            # A previous attempt can finish the registry write before retaining
            # its receipt. Recheck the source and current tag before recording it.
            publication.promotion_state({**record, 'publishedDigest': digest})
        else:
            publication.promotion_state(record)
            subprocess.run(['skopeo', '--command-timeout', '90s', 'copy', '--retry-times', '3', '--all',
                            '--preserve-digests', 'docker://' + image, 'docker://' + target], check=True, timeout=150)
        if publication.upstream.inspect(target)['Digest'] != digest:
            raise ValueError('Promoted native developer tag does not match the tested digest')
        (args.evidence / f'{PROFILE}-promoted.json').write_text(json.dumps(
            {**record, 'image': image, 'accepted': True}, indent=2) + '\n')
    print(image)


if __name__ == '__main__':
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Native developer publication stopped: {error}')
