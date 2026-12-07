#!/usr/bin/env python3
"""Qualify the Fedora Nix pilot and rollback on one disposable encrypted guest."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NATIVE = ROOT / 'scripts/native-installer'
BASE = 'finite-native'
PILOT = 'finite-native-fedora-nix-pilot'
SCOPE = 'encrypted-nix-roundtrip'
REPOSITORY = 'ghcr.io/closure-labs/finite'
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
ROOT_DIGEST = re.compile(r'[0-9a-f]{128}')
REVISION = re.compile(r'[0-9a-f]{40}')
BOOT_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
BOOT_CHECKS = ('secureBoot', 'selinuxEnforcing', 'encryptedRoot', 'strictVerity')
STORE_CHECKS = {'databaseSchema', 'defaultLink', 'defaultStorePath', 'gcRoot',
                'homeManagerGeneration', 'registeredNarHash'}
NAR_EXPECTED = {'signed': True, 'signed-complete': True, 'unsigned': False, 'wrong-key': False, 'bad-hash': False}

sys.path.insert(0, str(NATIVE))
sys.path.insert(0, str(ROOT / 'scripts/bluebuild'))
import native_oci as oci

ISO = runpy.run_path(str(NATIVE / 'qualify-iso.py'))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def write_context(directory):
    directory.mkdir(mode=0o700)
    paths = [HERE / name for name in ('Roundtrip.Containerfile', 'roundtrip-guest.service',
                                     'roundtrip-guest.py', 'probe.sh', 'first-login-fixture.sh',
                                     'first-login-profile.json')]
    paths.extend([NATIVE / 'serial_records.py', ROOT / 'scripts/bluebuild/check-native-nix-nars.py'])
    for path in paths:
        shutil.copyfile(path, directory / path.name)


def inspect_seal(path, certificate):
    seal = json.loads(path.read_bytes())
    integrity = seal['integrity']
    # The verifier's validationOnly flag describes the importer provenance.
    require(seal['schema'] == 1 and seal['profile'] == BASE and seal['validationOnly'] is True
            and integrity['strictVerity'] is True
            and REVISION.fullmatch(seal['sourceRevision']) and ROOT_DIGEST.fullmatch(seal['bootableRootDigest'])
            and seal['certificateDerSha256'] == integrity['certificateDerSha256'] == certificate
            and all(seal[key] == integrity[key] for key in ('bootableRootDigest', 'archiveSha256'))
            and integrity['ukis'], 'Expected a strict native seal from this disposable certificate')
    return seal


def inputs(args):
    certificate = subprocess.check_output(['openssl', 'x509', '-in', args.certificate, '-outform', 'DER'], timeout=30)
    fingerprint = hashlib.sha256(certificate).hexdigest()
    reviewed = json.loads((ROOT / 'sources/boot-signing.json').read_bytes())
    require(fingerprint != reviewed['certificateDerSha256'], 'The pilot requires a disposable boot certificate')
    base = inspect_seal(args.baseline_seal, fingerprint)
    pilot = inspect_seal(args.pilot_seal, fingerprint)
    require(base['sourceRevision'] == pilot['sourceRevision']
            and base['bootableRootDigest'] != pilot['bootableRootDigest'],
            'Baseline and pilot require distinct roots from the same reviewed revision')
    manifest_path = args.iso.parent / 'installation.json'
    manifest = json.loads(manifest_path.read_bytes())
    iso_hash = ISO['file_sha256'](args.iso)
    sums = (args.iso.parent / 'SHA256SUMS').read_text().splitlines()
    base_digest = manifest['payload'].removeprefix(REPOSITORY + '@')
    require(manifest['schema'] == 1 and manifest['validationOnly'] is True
            and not manifest.get('migrationRehearsal', False)
            and manifest['payloadTag'] == REPOSITORY + ':' + BASE
            and manifest['payload'] == REPOSITORY + '@' + base_digest and DIGEST.fullmatch(base_digest)
            and manifest['finiteRevision'] == base['sourceRevision']
            and sums == [f'{iso_hash}  {args.iso.name}', f"{ISO['file_sha256'](manifest_path)}  installation.json"],
            'Expected an exact disposable Finite Native baseline ISO')
    require(pilot['archiveSha256'] == ISO['file_sha256'](args.pilot_archive),
            'Pilot archive differs from the validation seal')
    with closing(oci.Image(args.pilot_archive)) as image:
        config = image.config
        pilot_digest = image.index['manifests'][0]['digest']
    labels = config['config']['Labels']
    require(config['architecture'] == 'amd64' and config['os'] == 'linux' and DIGEST.fullmatch(pilot_digest)
            and pilot_digest != base_digest and labels['io.finite.profile'] == PILOT
            and labels['io.finite.boot-architecture'] == 'native-composefs'
            and labels['io.finite.validation-only'] == 'true' and labels['io.finite.production-eligible'] == 'false'
            and labels['io.finite.qualification-scope'] == SCOPE
            and labels['org.opencontainers.image.revision'] == pilot['sourceRevision'],
            'Unexpected disposable pilot OCI artifact')
    return base, pilot, base_digest, pilot_digest, iso_hash


def verify_boot(facts, phase, seal, digest):
    pilot = phase == 'pilot'
    store = facts.get('store', {})
    require(facts.get('phase') == phase and facts.get('profile') == (PILOT if pilot else BASE)
            and facts.get('provider') == ('fedora' if pilot else 'determinate')
            and facts.get('imageDigest') == digest and facts.get('rootDigest') == seal['bootableRootDigest']
            and facts.get('installedUkiSha256') in {row['sha256'] for row in seal['integrity']['ukis']}
            and all(facts.get(check) is True for check in BOOT_CHECKS)
            and BOOT_ID.fullmatch(str(facts.get('bootId'))) and set(store) == STORE_CHECKS
            and all(isinstance(value, str) and value for value in store.values()),
            'Guest boot evidence differs from the exact encrypted disposable image or Nix state')


def verify_roundtrip(records, baseline, pilot):
    require(all(records[phase]['store'] == records['baseline']['store'] for phase in ('pilot', 'restored'))
            and len({record['bootId'] for record in records.values()}) == 3,
            'The provider did not preserve the database, default profile, GC root and fixture generation')
    require(records['baseline'].get('transition') == pilot and records['pilot'].get('transition') == baseline,
            'The staged switch and rollback do not identify both exact deployments')
    nar = records['pilot']
    require(type(nar.get('signedNarExit')) is int, 'Missing Fedora signed NAR test result')
    if nar['signedNarExit']:
        return False
    result = nar['signedNar']
    require(result['status'] == 'pass' and result['persistentTrustChanged'] is False
            and result['requireSignatures'] is True and len(result['cases']) == len(NAR_EXPECTED)
            and {case['case']: case['accepted'] for case in result['cases']} == NAR_EXPECTED,
            'The isolated signed NAR and completed resume controls differ')
    return True


def verify_first_login(pilot):
    status = pilot.get('firstLoginExit')
    return type(status) is int and status == 0 and pilot.get('firstLogin') == {
        'scope': 'offline-profile',
        'client': '/usr/bin/nix',
        'store': 'daemon',
        'registeredNarHash': pilot['store']['registeredNarHash'],
    }


def qualify(args):
    for name in ('iso', 'pilot_archive'):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    firmware = Path(os.environ['FINITE_VM_FIRMWARE_DIR']).resolve(strict=True)
    state, evidence = args.state.resolve(), args.evidence.resolve()
    require(all(not re.search(r'[,\r\n]', str(path)) for path in (args.iso, state, evidence, firmware))
            and not evidence.is_relative_to(state) and not state.is_relative_to(evidence),
            'Use independent QEMU-safe state and evidence paths')
    require(os.access('/dev/kvm', os.R_OK | os.W_OK) and ISO['available_mib']() >= 6144,
            'KVM and the normal 3 GiB guest plus 3 GiB host reserve are required')
    base, pilot, base_digest, pilot_digest, iso_hash = inputs(args)
    state.mkdir(mode=0o700)
    evidence.mkdir(mode=0o700)
    disk, variables = state / 'target.qcow2', state / 'OVMF_VARS.fd'
    command = ['virt-fw-vars', '--input', firmware / 'OVMF_VARS_4M.ms.fd', '--output', variables]
    for certificate in dict.fromkeys((args.certificate, args.module_certificate, args.pilot_module_certificate)):
        if certificate is not None:
            command.extend(['--add-mok', ISO['MOK_GUID'], certificate])
    subprocess.run(command, check=True, timeout=30)
    subprocess.run(['qemu-img', 'create', '-f', 'qcow2', disk, '64G'], check=True, timeout=30)
    baseline_identity = {'imageDigest': base_digest, 'rootDigest': base['bootableRootDigest']}
    pilot_identity = {'imageDigest': pilot_digest, 'rootDigest': pilot['bootableRootDigest']}
    staging = state / 'inputs'
    staging.mkdir()
    (staging / 'pilot.oci.tar').hardlink_to(args.pilot_archive)
    (staging / 'pilot.json').write_text(json.dumps({**pilot_identity, 'archiveSha256': pilot['archiveSha256']}))
    media = state / 'pilot.raw'
    ISO['prepare_readonly_inputs'](media, staging, args.pilot_archive.stat().st_size)
    shutil.rmtree(staging)
    common = ISO['qemu_arguments'](firmware, variables, disk, ISO['DISK_SERIAL'])
    password = secrets.token_hex(16)
    with (evidence / 'installer.log').open('xb') as log, ISO['Guest'](
            common + ISO['install_media'](args.iso), log, 2400) as guest:
        guest.expect(rb'Finite native installer[^\r\n]*Secure Boot enabled')
        guest.expect(rb'Type the disk ID "virtio-FINITEQUALIFICATION" to continue:')
        guest.send('virtio-FINITEQUALIFICATION')
        guest.expect(rb'LUKS passphrase \(recovery fallback\):')
        guest.send(password)
        guest.expect(rb'Repeat the passphrase:')
        guest.send(password)
        guest.expect(rb'Installation complete\.')

    records = {}
    for phase, seal, digest in (('baseline', base, base_digest), ('pilot', pilot, pilot_digest),
                                ('restored', base, base_digest)):
        command = common + ['-smbios', 'type=1,serial=finite-nix-roundtrip-' + phase]
        if phase == 'baseline':
            command.extend(['-drive', f'if=none,id=pilot,format=raw,readonly=on,file={media}',
                            '-device', 'virtio-blk-pci,drive=pilot,serial=FINITENIXROUNDTRIP'])
        with (evidence / f'{phase}.log').open('xb') as log, ISO['Guest'](command, log, 1800) as guest:
            guest.expect_unlock()
            guest.send(password)
            facts = guest.record('FINITE_NIX_ROUNDTRIP')
            verify_boot(facts, phase, seal, digest)
            guest.shutdown()
        records[phase] = facts
        if phase == 'baseline':
            media.unlink()
    signed_nar_accepted = verify_roundtrip(records, baseline_identity, pilot_identity)
    first_login_accepted = verify_first_login(records['pilot'])
    report = {'schema': 1, 'scope': SCOPE, 'validationOnly': True, 'authorizesPublication': False,
              'sourceRevision': base['sourceRevision'], 'baselineIsoSha256': iso_hash,
              'pilotArchiveSha256': pilot['archiveSha256'], 'bootCertificateDerSha256': base['certificateDerSha256'],
              'guestMemoryMiB': ISO['MEMORY_MIB'], 'hostReserveMiB': ISO['RESERVE_MIB'], 'vcpu': 2,
              'roundTripAccepted': True, 'signedNarAccepted': signed_nar_accepted,
              'firstLoginAccepted': first_login_accepted, 'boots': records}
    (evidence / 'fedora-nix-roundtrip.json').write_text(json.dumps(report, indent=2) + '\n')
    require(signed_nar_accepted, 'Provider rollback passed, but the isolated signed NAR or completed-resume control failed')
    require(first_login_accepted, 'Provider rollback passed, but the Fedora first-login service failed qualification')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest='command', required=True)
    context = subparsers.add_parser('context', help='write a Docker context for both disposable image overlays')
    context.add_argument('directory', type=Path)
    run = subparsers.add_parser('run', help='boot the exact encrypted validation fixtures sequentially')
    for name in ('iso', 'baseline-seal', 'pilot-archive', 'pilot-seal', 'certificate', 'module-certificate',
                 'state', 'evidence'):
        run.add_argument('--' + name, type=Path, required=True)
    run.add_argument('--pilot-module-certificate', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'context':
            write_context(args.directory)
        else:
            qualify(args)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Fedora Nix round trip stopped. {error}\n')


if __name__ == '__main__':
    main()
