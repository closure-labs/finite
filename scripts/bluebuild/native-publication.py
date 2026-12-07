#!/usr/bin/env python3
"""Publish only the exact signed native digest accepted by production qualification."""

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
import native_iso_recovery
import native_iso_transport as transport

ROOT = publication.upstream.ROOT
PROFILE = 'finite-native-dev'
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


def stable_iso_intent(record, proof, acceptance, vm, env):
    values = (proof.get('producerRun'), proof.get('producerAttempt'), env.get('GITHUB_RUN_ATTEMPT'),
              env.get('NATIVE_ISO_ARTIFACT_ID'))
    if any(not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', value) for value in values):
        raise ValueError('Stable Native ISO requires an exact run, attempt and encrypted artifact ID')
    run, qualification, promotion, artifact_id = map(int, values)
    ciphertext_digest = 'sha256:' + env.get('NATIVE_ISO_ARTIFACT_DIGEST', '').removeprefix('sha256:')
    return transport.validate_intent({
        'schema': 1, 'kind': 'native-stable-iso-intent', 'profile': STABLE, 'image': proof['image'],
        'sourceRevision': proof['sourceRevision'], 'producerRun': run, 'qualificationAttempt': qualification,
        'promotionAttempt': promotion, 'isoSha256': acceptance['isoSha256'],
        'installationSha256': transport.file_hash(vm / 'installation.json', 1024**2),
        'artifactName': transport.official_name(run, qualification), 'ciphertextArtifactId': artifact_id,
        'ciphertextArtifactDigest': ciphertext_digest, 'previousDigest': record['publishedDigest'],
        'recipient': env.get('FINITE_NATIVE_ISO_AGE_RECIPIENT'),
    })


def stable_iso_publication(intent, artifact):
    if not transport.origin(artifact, intent, name=intent['artifactName']):
        raise ValueError('Official Native stable ISO upload differs from the protected publication intent')
    fields = ('schema', 'profile', 'image', 'sourceRevision', 'producerRun', 'qualificationAttempt',
              'promotionAttempt', 'isoSha256', 'artifactName')
    return {key: intent[key] for key in fields} | {'artifactId': artifact['id'], 'artifactDigest': artifact['digest']}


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
    parser.add_argument('operation', choices=('verify', 'prepare-iso', 'promote', 'record-iso'))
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
    if args.operation != 'verify':
        subprocess.run(['cosign', 'verify', '--new-bundle-format=false', '--key', str(ROOT / 'cosign.pub'), image],
                       check=True, stdout=subprocess.DEVNULL, timeout=150)
        promote(args, record, image, digest, proof, acceptance, env)
    print(image)


def promote(args, record, image, digest, proof, acceptance, env):
    target = REPOSITORY + ':' + args.profile
    observed = publication.upstream.inspect(target, allow_missing=True)
    already_promoted = observed is not None and observed['Digest'] == digest
    state = {**record, 'publishedDigest': digest} if already_promoted else record
    intent_path = args.evidence / transport.INTENT_FILE
    recovery_path = args.evidence / 'native-iso-recovery.json'
    if args.profile == STABLE:
        intent = stable_iso_intent(record, proof, acceptance, args.vm, env)
        if args.operation == 'prepare-iso':
            transport.require_main_only_environment()
            publication.promotion_state(state, recheck_main=True)
            recovery = native_iso_recovery.find_official(intent, current_attempt=int(env['GITHUB_RUN_ATTEMPT']))
            if recovery['status'] == 'unavailable':
                raise ValueError('The previously published Native stable ISO is no longer available')
            if (recovery['status'] != 'absent' or recovery.get('prior_intent')) and not already_promoted:
                raise ValueError('An earlier Native stable ISO intent exists but the tag no longer points to its candidate')
            if recovery['status'] == 'absent':
                transport.stage_artifact(intent)
            intent_path.write_text(json.dumps(intent, indent=2) + '\n')
            recovery_path.write_text(json.dumps(recovery, indent=2) + '\n')
            with open(env['GITHUB_OUTPUT'], 'a') as output:
                print('status=' + recovery['status'], 'name=' + intent['artifactName'], sep='\n', file=output)
            return
        if transport.read_intent(intent_path) != intent:
            raise ValueError('Native stable ISO intent differs from the qualification')
        recovery = read(recovery_path)
        if recovery['status'] == 'recorded':
            if not already_promoted:
                raise ValueError('The Native stable tag advanced after the recorded publication')
            return
        transport.verify_durable_intent(intent, int(env['NATIVE_ISO_INTENT_ID']),
                                        'sha256:' + env['NATIVE_ISO_INTENT_DIGEST'].removeprefix('sha256:'))
        if args.operation == 'record-iso':
            if not already_promoted:
                raise ValueError('Promoted native tag does not match the tested digest')
            if recovery['status'] == 'uploaded':
                artifact = recovery['artifact']
                intent = {**intent, 'promotionAttempt': recovery['artifactAttempt']}
            else:
                artifact_id = int(env['NATIVE_ISO_PUBLIC_ID'])
                artifact = transport.artifact_metadata(artifact_id)
                if (artifact['id'] != artifact_id or artifact['digest'] !=
                        'sha256:' + env['NATIVE_ISO_PUBLIC_DIGEST'].removeprefix('sha256:')):
                    raise ValueError('Official Native stable ISO differs from its completed upload')
            final = stable_iso_publication(intent, artifact)
            (args.evidence / 'native-iso-publication.json').write_text(json.dumps(final, indent=2) + '\n')
            return
        if recovery['status'] == 'absent':
            transport.verify_plaintext(Path(env['RUNNER_TEMP']) / 'native-stable-public-iso',
                                       intent['isoSha256'], intent['installationSha256'])
        elif not already_promoted:
            raise ValueError('Recovered official ISO requires its original promoted digest')
        if recovery.get('prior_intent') and not already_promoted:
            raise ValueError('Native stable tag changed after the previously recorded intent')
    elif args.operation != 'promote':
        raise ValueError('Native ISO publication is only supported for the stable profile')

    publication.promotion_state(state, recheck_main=args.profile == STABLE)
    if not already_promoted:
        subprocess.run(['skopeo', '--command-timeout', '90s', 'copy', '--retry-times', '3', '--all',
                        '--preserve-digests', 'docker://' + image, 'docker://' + target], check=True, timeout=150)
    if publication.upstream.inspect(target)['Digest'] != digest:
        raise ValueError('Promoted native tag does not match the tested digest')
    verification = {**record, 'image': image, 'accepted': True}
    (args.evidence / f'{args.profile}-promoted.json').write_text(json.dumps(verification, indent=2) + '\n')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Native publication stopped: {error}')
