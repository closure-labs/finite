#!/usr/bin/env python3
"""Publish only the exact signed native digest accepted by production qualification."""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

import publication

ROOT = publication.upstream.ROOT
PROFILE = 'finite-native-dev'
STABLE = 'finite-native'
REPOSITORY = publication.upstream.REPOSITORY
WORKFLOW = 'closure-labs/finite/.github/workflows/build.yml@refs/heads/main'
BOOT_FLAGS = ('secureBoot', 'encryptedRoot', 'selinuxEnforcing', 'efiUpdaterSucceeded')
BOOT_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
HASH = re.compile(r'[0-9a-f]{64}')
XPS_CHECKS = ('secureBoot', 'recoveryKeyUnlock', 'graphicalUnlock', 'legacyBoot', 'nativeUpgrade', 'nativeRollback')
# The first stable receipt predated the predecessor field. Its protected
# qualification and reviewed hardware receipt remain valid as published.
FIRST_STABLE_LIFECYCLE = (
    'sha256:159b6970ceee28e1f28868cdf5df78df84f16e2a6b693b738c7150823153009e',
    'sha256:325aa3b355aef4c2a58402e0b09352ff2137f04589626372851dd2b06964d7b1',
    '47573174725', '1',
)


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


def validate_hardware(proposal, proof, acceptance, digest, predecessor):
    expected = {key: proof[key] for key in ('profile', 'sourceRevision', 'producerRun', 'producerAttempt',
                                            'bootableRootDigest', 'bootCertificateDerSha256')}
    expected.update(digest=digest, isoSha256=acceptance['isoSha256'], machine='Dell XPS')
    body = proposal.get('payload', {})
    lifecycle = (digest, predecessor, proof['producerRun'], proof['producerAttempt'])
    if lifecycle != FIRST_STABLE_LIFECYCLE or 'predecessorDigest' in body:
        expected['predecessorDigest'] = predecessor
    checks = body.get('checks', {})
    if (proposal.get('schema') != 1 or proposal.get('kind') != 'native-xps-acceptance'
            or set(body) != {*expected, 'checks', 'installedUkiSha256'}
            or any(body.get(key) != value for key, value in expected.items())
            or body.get('installedUkiSha256') not in {uki['sha256'] for uki in proof['ukis']}
            or set(checks) != set(XPS_CHECKS) or any(checks[key] is not True for key in XPS_CHECKS)):
        raise ValueError('XPS acceptance does not bind all attended checks to this stable candidate and predecessor')


def authorize_hardware(proof, acceptance, digest, predecessor):
    # The workflow's original attempt remains the immutable artifact source.
    # The live GitHub read resolves an independently reviewed hardware receipt.
    sys.path.insert(0, str(ROOT / 'scripts/ci'))
    spec = importlib.util.spec_from_file_location('stable_hardware_authority', ROOT / 'scripts/ci/decision-authority.py')
    authority = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(authority)
    api = authority.github_api
    bot = os.environ.get('FINITE_REVIEW_BOT_LOGIN')
    authority.validate_context(publication.REPOSITORY, bot)
    endpoint = f'repos/{publication.REPOSITORY}/git/ref/heads/main'
    main = api(endpoint)
    current = main['object']['sha']
    path = 'docs/native-acceptance/' + digest.removeprefix('sha256:') + '.json'
    proposal = authority.document_at(api, publication.REPOSITORY, path, current)
    if authority.proposal_path(proposal) != path:
        raise ValueError('XPS acceptance filename does not match the exact candidate')
    validate_hardware(proposal, proof, acceptance, digest, predecessor)
    number = authority.find_origin_pr(proposal, publication.REPOSITORY, bot)
    receipt = authority.verify_proposal(proposal, number, publication.REPOSITORY, bot)
    if api(endpoint) != main:
        raise ValueError('Main changed while hardware acceptance was authenticated')
    return {**receipt, 'mainRevision': current, 'predecessorDigest': predecessor}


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
    proof, acceptance, predecessor = validate_vm(vm, record, image, run, attempt, json.loads(receipt), sealed_artifact,
                                                 profile=profile, root=root)
    publication.security.verify(evidence / f'security-{profile}', image)
    return record, image, digest, proof, acceptance, predecessor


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
    record, image, digest, proof, acceptance, predecessor = prepare(
        args.evidence, args.vm, env['GITHUB_SHA'], env['GITHUB_RUN_ID'], env['VM_ATTEMPT'],
        env['SEALED_EVIDENCE'], ROOT, args.profile)
    if args.operation == 'promote':
        subprocess.run(['cosign', 'verify', '--new-bundle-format=false', '--key', str(ROOT / 'cosign.pub'), image],
                       check=True, stdout=subprocess.DEVNULL, timeout=150)
        hardware = authorize_hardware(proof, acceptance, digest, predecessor) if args.profile == STABLE else None
        accepted_main = hardware['mainRevision'] if hardware else None
        target = REPOSITORY + ':' + args.profile
        observed = publication.upstream.inspect(target, allow_missing=True)
        if observed and observed['Digest'] == digest:
            # A previous attempt can finish the registry write before retaining
            # its receipt. Recheck the source and current tag before recording it.
            publication.promotion_state({**record, 'publishedDigest': digest}, expected_main=accepted_main)
        else:
            publication.promotion_state(record, expected_main=accepted_main)
            subprocess.run(['skopeo', '--command-timeout', '90s', 'copy', '--retry-times', '3', '--all',
                            '--preserve-digests', 'docker://' + image, 'docker://' + target], check=True, timeout=150)
        if publication.upstream.inspect(target)['Digest'] != digest:
            raise ValueError('Promoted native tag does not match the tested digest')
        verification = {**record, 'image': image, 'accepted': True}
        if hardware:
            verification['hardwareAuthority'] = hardware
        (args.evidence / f'{args.profile}-promoted.json').write_text(json.dumps(verification, indent=2) + '\n')
    print(image)


if __name__ == '__main__':
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Native publication stopped: {error}')
