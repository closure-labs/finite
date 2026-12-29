"""Verify deterministic local Dakota release staging and fail-closed evidence binding."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))

import archive_read
import dakota_release_candidate as candidate

ORIGIN = candidate.Origin(987, 1, 456, 'a' * 40, 'fix/dakota-qualification/reviewed', 'b' * 40)
ISO_BYTES = b'stock Dakota ISO with more than one part'
KIT = b'opaque provisioning gzip payload'


def encoded(value):
    return json.dumps(value, sort_keys=True).encode() + b'\n'


def zip_bytes(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as zipped:
        for name, data in files.items():
            zipped.writestr(name, data)
    return buffer.getvalue()


def fixture(*, image='ghcr.io/closure-labs/finite-gnome', prior=False):
    pins = {name: json.loads((ROOT / 'sources' / name).read_bytes())
            for name in ('dakota.json', 'native-composefs-verifier.json', 'foundation.json')}
    pin, importer = pins['dakota.json'], pins['native-composefs-verifier.json']
    pin['nativeImage'] = image
    if prior:
        pin.pop('workflowRevision', None)
        pin.update(pin['update'])
        pin['update'] = {**pin['update'], 'nativeDigest': 'sha256:' + '7' * 64, 'release': 'stable-20260101'}
        pin['installerRevision'] = pin['revision']
    foundation = dict(revision=pins['foundation.json']['rev'], preset='bluefin-gnomeos', user='finite-desktop',
                      seeded=True, sessionStore=True, activated=False,
                      apparmor=dict(enforcing=True, denials=0))
    certificate = b'test der certificate bytes'
    pin['bootCertificateDerSha256'] = candidate.descriptor(certificate)['sha256']
    base, update = ({'schema': 1, 'variant': role, 'bootType': 'Bls', 'image': pin['nativeImage'],
                     'vendorManifestDigest': selected['digest'],
                     'manifestDigest': selected['nativeDigest'], 'release': selected['release'],
                     'sourceRevision': selected['revision'],
                     'workflowRevision': selected.get('workflowRevision', selected['revision']),
                     'certificateDerSha256': pin['bootCertificateDerSha256'], 'bootableRootDigest': root * 128,
                     'archiveSha256': archive * 64, 'importerBinarySha256': importer['bootcSha256'],
                     'importerVersion': importer['bootcVersion'],
                     'bootFiles': {f"usr/lib/modules/{selected['kernelRelease']}/vmlinuz": '1' * 64,
                                   f"usr/lib/modules/{selected['kernelRelease']}/initramfs.img": selected['nativeInitrdSha256'],
                                   'usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed': '3' * 64}}
                    for role, selected, root, archive in (('base', pin, 'b' if prior else 'a', 'c'),
                                                          ('update', pin['update'], 'e' if prior else 'b', 'd')))
    inputs = {'schema': 1, 'sourceRevision': ORIGIN.revision, 'runId': str(ORIGIN.run),
              'runAttempt': str(ORIGIN.attempt), 'baseManifest': pin['nativeDigest'], 'updateManifest': pin['update']['nativeDigest']}
    media = {'manifest_digest': pin['nativeDigest'], 'image_reference': pin['nativeImage'] + '@' + pin['nativeDigest'],
             'image_id': base['bootableRootDigest']}
    cert = pin['bootCertificateDerSha256']
    iso = candidate.descriptor(ISO_BYTES)
    kit = candidate.descriptor(KIT)['sha256']
    pilot = {'inputs.json': encoded(inputs), 'integrity.json': encoded(base),
             'iso/dakota-live.iso': ISO_BYTES, 'iso/dakota-live.json': encoded(media),
             'iso/dakota-live.repart.json': b'[{"partition":1}]',
             'pilot.cer': certificate, 'pilot.pem': ssl.DER_cert_to_PEM_cert(certificate).encode()}
    hashes = lambda name: candidate.descriptor(pilot[name])['sha256']
    pilot['iso/iso-integrity.json'] = encoded({
        'schema': 1, 'kind': 'dakota-type1-live', 'bootType': 'Bls', 'validationOnly': True,
        'imageOrigin': media['image_reference'], 'manifestDigest': pin['nativeDigest'], 'sourceRevision': pin['revision'],
        'bootableRootDigest': base['bootableRootDigest'], 'archiveSha256': base['archiveSha256'],
        'certificateDerSha256': cert, 'type1IntegritySha256': hashes('integrity.json'),
        'metadataSha256': hashes('iso/dakota-live.json'), 'repartSha256': hashes('iso/dakota-live.repart.json'),
        'isoSha256': iso['sha256'], 'isoBytes': iso['bytes'], 'nixPayloadSha256': kit,
        'foundationRevision': foundation['revision'], 'foundationArchiveSha256': '4' * 64,
        'upstream': {'image': pin['image'], 'repository': pin['repository'], 'release': pin['release'], 'revision': pin['revision'],
                     'workflowRevision': base['workflowRevision'], 'installerRevision': pin['installerRevision'], 'baseDigest': pin['digest'],
                     'buildStreamImage': 'registry.gitlab.com/freedesktop-sdk/infrastructure/freedesktop-sdk-docker-images/bst2@sha256:' + '7'*64},
    })
    update_bytes = encoded(update)
    checkpoint = {**inputs, 'repository': candidate.REPOSITORY, 'validationOnly': True, 'kind': 'finite-dakota-prepared-inputs',
                  'files': {**{'pilot/' + name: candidate.descriptor(data) for name, data in pilot.items()},
                            'nix-provisioning.tar.gz': candidate.descriptor(KIT),
                            'iso-update-integrity.json': candidate.descriptor(update_bytes),
                            'update.oci.tar': {'bytes': 1024, 'sha256': update['archiveSha256']}}}
    finite = pin['nativeImage'] == candidate.FINITE_IMAGE
    phases = candidate.PHASES
    if finite:
        checkpoint['files']['base.oci.tar'] = {'bytes': 1024, 'sha256': base['archiveSha256']}
        phases += ('forward-stage', 'forward-boot', 'forward-rollback')
    boots = {}
    for index, phase in enumerate(phases):
        source = update if phase in ('updated', 'forward-stage', 'forward-rollback') else base
        staged = {'stage': update, 'forward-stage': base}.get(phase, {})
        rollback = {'updated': base, 'rolled-back': update,
                    'forward-boot': update, 'forward-rollback': base}.get(phase, {})
        boots[phase] = {'schema': 1, 'phase': phase, 'bootID': f'{index:08d}-0000-0000-0000-000000000000',
                        'espPartUUID': '11111111-1111-1111-1111-111111111111', 'luksUUID': '22222222-2222-2222-2222-222222222222',
                        'secureBoot': True, 'shimValidated': True, 'mokEnrolled': True,
                        'bootType': 'Bls', 'bootloader': 'systemd', 'missingVerityAllowed': False,
                        'rootVerity': source['bootableRootDigest'], 'manifestDigest': source['manifestDigest'],
                        'tpmPresent': phase != 'recovery', 'tpmTokenVerified': phase != 'recovery',
                        'tpmToken': '1', 'tpmKeyslot': '2', 'recoveryKeyslot': '0', 'tpmPCRs': [7],
                        'stagedManifestDigest': staged.get('manifestDigest', ''),
                        'stagedRootVerity': staged.get('bootableRootDigest', ''),
                        'rollbackRootVerity': rollback.get('bootableRootDigest', ''),
                        'rollbackQueued': phase in ('updated', 'forward-boot'),
                        'nix': {'payloadSha256': kit, 'ordinaryUsers': 2, 'daemonActive': True,
                                'nativeNixMount': True, 'rootReadOnly': True, 'foundation': foundation.copy(),
                                'privateNixMount': True, 'witness': '/nix/store/' + 'e' * 32 + '-witness'},
                        'bootFiles': {'kernelSha256': '1'*64, 'initrdSha256': next(value for name, value in source['bootFiles'].items() if name.endswith('/initramfs.img')), 'loaderSha256': '3'*64, 'shimSha256': '4'*64,
                                      'certificateDerSha256': cert, 'entry': 'bootc_bluefin_dakota-test.conf',
                                      'shimPath': '/EFI/dakota/shimx64.efi', 'loaderPath': '/EFI/dakota/grubx64.efi'}}
    qualification = dict(schema=2, isoSha256=iso['sha256'], kitSha256=kit, providers={})
    for index, provider in enumerate(('determinate', 'community')):
        result = dict(schema=6 if finite else 5, isoSha256=iso['sha256'], bootTests=deepcopy(boots), updateTransport='verified-local-oci-archive',
                      graphical=dict(installer=True, recoveryPage=True, initialSetup=True, gdmLogin=True, waylandSession=True,
                                     displayHandover=True, liveAccount=True, firstBootLogin=True))
        result['desktop'] = dict(bootID=f'abcdef0{index}-1111-2222-3333-444444444444', isoSha256=iso['sha256'],
                                 provider=provider, foundation=dict(foundation, activated=True, apparmor=dict(
                               enforcing=True, denials=0, nixpkgs=True, flatpak=True, homebrew=True,
                               flatpakLaunch=True, homebrewInstall=True)))
        for boot in result['bootTests'].values():
            boot['nix']['provider'] = provider
            boot['bootID'] = str(index) + boot['bootID'][1:]
        identity = dict(schema=1, sourceRevision=ORIGIN.revision, runId=str(ORIGIN.run),
                        runAttempt=str(ORIGIN.attempt), kitSha256=kit, provider=provider)
        qualification['providers'][provider] = dict(stock=dict(**identity, result=result),
                                                   uki=dict(**identity, roundTrip=True, transferResume=True,
                                                            signedNar=True, serviceIsolation=True, liveGc=True,
                                                            appArmorEnforcing=True))
    evidence = {'dakota-iso-qualification.json': encoded(qualification), 'inputs.json': encoded(inputs),
                'iso-update-integrity.json': update_bytes, 'prepared-inputs.json': encoded(checkpoint)}
    return pins, pilot, evidence


class DakotaCandidate(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / 'staged'
        self.pins, self.pilot, self.evidence = fixture(image=candidate.FINITE_IMAGE)
        self.client = Mock()

    def stage(self, corrupt_archive=False, image=ISO_BYTES, *, verify_only=False, attempt=1, **image_fields):
        origin = replace(ORIGIN, attempt=attempt)
        metadata = dict(self.pilot)
        raw_image = metadata.pop('iso/dakota-live.iso')
        raw = {1: zip_bytes(metadata), 2: zip_bytes(self.evidence)}
        artifacts = [{'id': i, 'size_in_bytes': len(data), 'digest': 'sha256:' + candidate.descriptor(data)['sha256']}
                     for i, data in raw.items()]
        artifacts.append({'id': 3, 'name': f'finite-{ORIGIN.run}-{ORIGIN.attempt}.iso', 'size_in_bytes': len(image),
                          'digest': 'sha256:' + candidate.descriptor(image)['sha256'], **image_fields})
        raw[3] = raw_image
        if corrupt_archive:
            artifacts[0]['digest'] = 'sha256:' + 'f' * 64

        def download(command, *, stdout, stderr, timeout, **kwargs):
            artifact_id = int(command[-1].split('/')[-2])
            self.assertEqual(command, ['gh', 'api',
                                       f'repos/{candidate.REPOSITORY}/actions/artifacts/{artifact_id}/zip'])
            # Run the real archive reader with the production transfer budget.
            if verify_only:
                self.assertNotEqual(artifact_id, 3, 'The origin signer must not fetch the ISO')
            self.assertEqual(timeout, {1: 120, 2: 120, 3: 1800}[artifact_id])
            self.assertEqual(stderr, subprocess.PIPE)
            stdout.write(raw[artifact_id])
            return subprocess.CompletedProcess(command, 0)

        with patch.object(candidate, 'verify_producer', return_value=(origin, self.pins, None, *artifacts)), \
                patch.object(candidate, 'verify_qualifiers'), \
                patch.object(archive_read.subprocess, 'run', side_effect=download), patch.object(candidate, 'PART_SIZE', 13):
            args = self.client, origin.run, origin.attempt, origin.pull_request, origin.merge
            if verify_only:
                return candidate.verify_candidate(*args)
            return candidate.stage(*args, self.output)

    def test_stages_exact_flat_assets_and_deterministic_chunks(self):
        with patch.object(candidate, 'monotonic', side_effect=[2, 7.5]), patch('builtins.print') as log:
            result = self.stage()
        log.assert_any_call('Qualified media verified and staged in 5.5s', flush=True)
        actual = sorted(self.output.glob('*.part*'))
        self.assertEqual([file.name for file in actual], [f'{candidate.ISO}.part{i:02d}' for i in range(4)])
        self.assertEqual(b''.join(file.read_bytes() for file in actual), ISO_BYTES)
        self.assertEqual([file.stat().st_size for file in actual], [13, 13, 13, 1])
        self.assertEqual({file.name for file in self.output.iterdir()},
                         {'SHA256SUMS', 'iso-integrity.json', 'dakota-iso-qualification.json',
                          *(file.name for file in actual)})
        self.assertEqual(result['isoSha256'], candidate.descriptor(ISO_BYTES)['sha256'])
        self.assertEqual(result['isoSize'], len(ISO_BYTES))
        self.assertEqual((result['producerRun'], result['qualificationPr']), (ORIGIN.run, ORIGIN.pull_request))
        self.assertEqual(result['qualificationSha256'], candidate.descriptor(self.evidence['dakota-iso-qualification.json'])['sha256'])
        self.assertEqual((self.output / 'dakota-iso-qualification.json').read_bytes(),
                         self.evidence['dakota-iso-qualification.json'])
        sums = (self.output / 'SHA256SUMS').read_text().splitlines()
        self.assertEqual(sums[0], result['isoSha256'] + '  ' + candidate.ISO)
        self.assertEqual(sums[1:], [candidate.descriptor(file.read_bytes())['sha256'] + '  ' + file.name
                                    for file in sorted(self.output.iterdir()) if file.name != 'SHA256SUMS'])

    def test_finite_pin_stages_only_canonical_iso_names(self):
        image = 'ghcr.io/closure-labs/finite'
        self.pins, self.pilot, self.evidence = fixture(image=image)
        result = self.stage()
        self.assertEqual(result['nativeImage'], image)
        parts = sorted(self.output.glob('*.part*'))
        self.assertEqual([p.name for p in parts], [f'finite.iso.part{i:02d}' for i in range(4)])
        self.assertEqual(b''.join(p.read_bytes() for p in parts), ISO_BYTES)
        sums = (self.output / 'SHA256SUMS').read_text()
        self.assertEqual(sums.splitlines()[0], result['isoSha256'] + '  finite.iso')
        self.assertNotIn('finite-gnome', sums)

    def test_finite_checkpoint_rejects_missing_or_changed_forward_media(self):
        self.pins, self.pilot, self.evidence = fixture(image=candidate.FINITE_IMAGE)
        checkpoint = json.loads(self.evidence['prepared-inputs.json'])
        for value in (None, {'sha256': '0' * 64, 'bytes': 100}, {'sha256': 'c' * 64, 'bytes': candidate.MAX_PILOT + 1}):
            records = deepcopy(checkpoint)
            if value is None:
                del records['files']['base.oci.tar']
            else:
                records['files']['base.oci.tar'] = value
            self.evidence['prepared-inputs.json'] = encoded(records)
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.stage()
            self.assertFalse(self.output.exists())

    def test_forward_switch_boot_and_rollback_are_mandatory_for_both_guests(self):
        self.pins, self.pilot, self.evidence = fixture(image=candidate.FINITE_IMAGE)
        key = 'dakota-iso-qualification.json'
        original = self.evidence[key]
        cases = [('forward-stage', 'manifestDigest', 'sha256:' + '0' * 64),
                 ('forward-stage', 'stagedManifestDigest', ''), ('forward-stage', 'stagedRootVerity', ''),
                 ('forward-boot', 'rollbackQueued', False), ('forward-boot', 'tpmTokenVerified', False),
                 ('forward-boot', 'bootID', '00000000-0000-0000-0000-000000000000'),
                 ('forward-rollback', 'rootVerity', 'f' * 128), ('forward-rollback', 'rollbackRootVerity', ''),
                 ('forward-rollback', 'espPartUUID', '11111111-0000-0000-0000-000000000000')]
        for provider in candidate.providers.PROVIDERS:
            for phase, field, value in cases + [(p, None, None) for p in candidate.providers.FORWARD_PHASES]:
                data = json.loads(original)
                tests = data['providers'][provider]['stock']['result']['bootTests']
                if field is None:
                    del tests[phase]
                else:
                    tests[phase][field] = value
                self.evidence[key] = encoded(data)
                with self.subTest(provider=provider, phase=phase, field=field), self.assertRaises(ValueError):
                    self.stage()
                self.assertFalse(self.output.exists())

    def test_unrecognized_registry_cannot_choose_the_iso_contract(self):
        self.pins, self.pilot, self.evidence = fixture(image='ghcr.io/closure-labs/finite-external')
        with self.assertRaises(ValueError):
            self.stage()
        self.assertFalse(self.output.exists())

    def test_signer_authenticates_metadata_and_prepared_digest_without_fetching_the_iso(self):
        checked, image, receipts = self.stage(verify_only=True)
        self.assertEqual(image['digest'], 'sha256:' + checked['isoSha256'])
        self.assertEqual(checked['baseManifest'], self.pins['dakota.json']['nativeDigest'])
        self.assertEqual(receipts['iso-integrity.json'], self.pilot['iso/iso-integrity.json'])
        with self.assertRaisesRegex(ValueError, 'Complete Dakota ISO download differs'):
            self.stage(verify_only=True, image=ISO_BYTES[::-1])
        self.pilot['integrity.json'] = b'{}'
        with self.assertRaisesRegex(ValueError, 'metadata changed'):
            self.stage(verify_only=True)
        self.assertFalse(self.output.exists())

    def test_rejects_corrupt_raw_iso_and_removes_output(self):
        self.pilot['iso/dakota-live.iso'] = ISO_BYTES[::-1]
        with self.assertRaisesRegex(ValueError, 'archive digest mismatch'):
            self.stage()
        self.assertFalse(self.output.exists())

    def test_raw_download_must_match_the_prepared_iso(self):
        # A packaging retry still needs the raw upload from attempt one.
        _, image, _ = self.stage(attempt=2, verify_only=True)
        self.assertEqual(image['name'], f'finite-{ORIGIN.run}-1.iso')
        for change in (dict(image=ISO_BYTES[::-1]), dict(size_in_bytes=len(ISO_BYTES) + 1),
                       dict(name=f'finite-{ORIGIN.run}-2.iso')):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'Complete Dakota ISO download differs'):
                self.stage(attempt=2, **change)
            self.assertFalse(self.output.exists())

    def test_rejects_an_unbranded_initrd_for_either_deployment(self):
        for variant in ('base', 'update'):
            pin = self.pins['dakota.json']
            selected = pin if variant == 'base' else pin['update']
            receipt = json.loads(self.pilot['integrity.json'] if variant == 'base' else self.evidence['iso-update-integrity.json'])
            receipt['bootFiles'][f"usr/lib/modules/{selected['kernelRelease']}/initramfs.img"] = selected['vendorInitrdSha256']
            with self.subTest(variant=variant), self.assertRaisesRegex(ValueError, 'Type #1 integrity'):
                candidate.exact_type1(receipt, pin, self.pins['native-composefs-verifier.json'], variant)

    def test_rejects_separate_kit_in_pilot_archive(self):
        self.pilot['nix-provisioning.tar.gz'] = KIT
        with self.assertRaisesRegex(ValueError, 'ZIP member'):
            self.stage()
        self.assertFalse(self.output.exists())

    def test_rejects_iso_integrity_for_different_embedded_payload(self):
        name = 'iso/iso-integrity.json'
        iso = json.loads(self.pilot[name])
        checkpoint = json.loads(self.evidence['prepared-inputs.json'])
        iso['nixPayloadSha256'] = candidate.descriptor(KIT[::-1])['sha256']
        self.pilot[name] = encoded(iso)
        checkpoint['files']['pilot/' + name] = candidate.descriptor(self.pilot[name])
        self.evidence['prepared-inputs.json'] = encoded(checkpoint)
        with self.assertRaisesRegex(ValueError, 'Stock Dakota ISO differs'):
            self.stage()
        self.assertFalse(self.output.exists())

    def test_rejects_a_provider_boot_with_different_payload_even_if_packaged(self):
        name = 'dakota-iso-qualification.json'
        for provider in candidate.providers.PROVIDERS:
            for phase in candidate.PHASES:
                with self.subTest(provider=provider, phase=phase):
                    qualification = json.loads(self.evidence[name])
                    boot = qualification['providers'][provider]['stock']['result']['bootTests'][phase]
                    boot['nix']['payloadSha256'] = '0' * 64
                    evidence = {**self.evidence, name: encoded(qualification)}
                    checkpoint = json.loads(evidence['prepared-inputs.json'])['files']
                    metadata = {key: self.pilot[key] for key in candidate.PILOT_METADATA}
                    with self.assertRaisesRegex(ValueError, phase):
                        candidate.exact_media(metadata, evidence, checkpoint, self.pins)

    def test_rejects_wrong_foundation_in_resealed_iso_metadata(self):
        name = 'iso/iso-integrity.json'
        iso = json.loads(self.pilot[name])
        checkpoint = json.loads(self.evidence['prepared-inputs.json'])
        for field, value in (('foundationRevision', 'f' * 40), ('foundationRevision', None),
                             ('foundationArchiveSha256', None), ('foundationArchiveSha256', 'g' * 64)):
            with self.subTest(field=field, value=value):
                changed = dict(iso)
                if value is None:
                    del changed[field]
                else:
                    changed[field] = value
                self.pilot[name] = encoded(changed)
                checkpoint['files']['pilot/' + name] = candidate.descriptor(self.pilot[name])
                self.evidence['prepared-inputs.json'] = encoded(checkpoint)
                with self.assertRaisesRegex(ValueError, 'Foundation'):
                    self.stage()
                self.assertFalse(self.output.exists())

    def test_rechecks_seed_and_fresh_activation_even_when_packaging_succeeded(self):
        name = 'dakota-iso-qualification.json'
        checkpoint = json.loads(self.evidence['prepared-inputs.json'])['files']
        metadata = {key: self.pilot[key] for key in candidate.PILOT_METADATA}
        for provider in candidate.providers.PROVIDERS:
            for phase in (*candidate.PHASES, 'desktop'):
                with self.subTest(provider=provider, phase=phase):
                    qualification = json.loads(self.evidence[name])
                    stock = qualification['providers'][provider]['stock']['result']
                    receipt = stock['desktop'] if phase == 'desktop' else stock['bootTests'][phase]['nix']
                    for field, value in (('revision', 'b' * 40), ('activated', phase != 'desktop'),
                                         ('apparmor', dict(enforcing=False, denials=0))):
                        original = receipt['foundation'][field]
                        receipt['foundation'][field] = value
                        evidence = {**self.evidence, name: encoded(qualification)}
                        with self.assertRaisesRegex(ValueError, phase):
                            candidate.exact_media(metadata, evidence, checkpoint, self.pins)
                        receipt['foundation'][field] = original

    def test_cannot_publish_legacy_or_incomplete_graphical_qualification(self):
        name = 'dakota-iso-qualification.json'
        valid = self.evidence[name]
        for provider in candidate.providers.PROVIDERS:
            for change in ('old-schema', 'missing', 'incomplete', 'non-boolean'):
                with self.subTest(provider=provider, change=change):
                    qualification = json.loads(valid)
                    stock = qualification['providers'][provider]['stock']['result']
                    if change == 'old-schema':
                        stock['schema'] = 1
                    elif change == 'missing':
                        del stock['graphical']
                    elif change == 'incomplete':
                        del stock['graphical']['initialSetup']
                    else:
                        stock['graphical']['gdmLogin'] = 1
                    self.evidence[name] = encoded(qualification)
                    with self.assertRaisesRegex(ValueError, 'graphical'):
                        self.stage()
                    self.assertFalse(self.output.exists())

    def test_cannot_publish_unactivated_installation_or_replayed_desktop_boot(self):
        name = 'dakota-iso-qualification.json'
        qualification = json.loads(self.evidence[name])
        stock = qualification['providers']['determinate']['stock']['result']
        desktop = stock.pop('desktop')
        self.evidence[name] = encoded(qualification)
        with self.assertRaisesRegex(ValueError, 'desktop'):
            self.stage()
        stock['desktop'] = dict(desktop, bootID=stock['bootTests']['rolled-back']['bootID'])
        self.evidence[name] = encoded(qualification)
        with self.assertRaisesRegex(ValueError, 'desktop'):
            self.stage()
        self.assertFalse(self.output.exists())

    def test_rejects_oversized_ci_payload(self):
        checkpoint = json.loads(self.evidence['prepared-inputs.json'])
        checkpoint['files']['nix-provisioning.tar.gz']['bytes'] = candidate.MAX_KIT + 1
        self.evidence['prepared-inputs.json'] = encoded(checkpoint)
        with self.assertRaisesRegex(ValueError, 'exact verified inputs'):
            self.stage()

    def test_rejects_mismatched_raw_zip_or_non_contract_member(self):
        with self.assertRaisesRegex(ValueError, 'archive digest mismatch'):
            self.stage(corrupt_archive=True)
        self.pilot['guest-serial.log'] = b'private guest log'
        with self.assertRaisesRegex(ValueError, 'ZIP member'):
            self.stage()
        self.assertFalse(self.output.exists())

    def test_later_boot_cannot_lose_nix_or_secure_boot_evidence(self):
        qualification = json.loads(self.evidence['dakota-iso-qualification.json'])
        for provider, phase, field in [('determinate', 'updated', 'nix'), ('community', 'recovery', 'secureBoot')]:
            with self.subTest(phase=phase, field=field):
                tests = qualification['providers'][provider]['stock']['result']['bootTests']
                original = tests[phase][field]
                tests[phase][field] = False
                self.evidence['dakota-iso-qualification.json'] = encoded(qualification)
                with self.assertRaisesRegex(ValueError, phase):
                    self.stage()
                tests[phase][field] = original
        self.assertFalse(self.output.exists())

    def qualifier_jobs(self):
        qualification = json.loads(self.evidence['dakota-iso-qualification.json'])
        times = [f'2026-12-10T16:00:{second:02d}Z' for second in range(60)]
        jobs, artifacts, originals = [], [], {}
        origin = dict(id=ORIGIN.run, head_sha=ORIGIN.revision, head_branch=ORIGIN.branch,
                      head_repository_id=candidate.REPOSITORY_ID, repository_id=candidate.REPOSITORY_ID)
        workflow = yaml.safe_load((ROOT / candidate.WORKFLOW).read_text())['jobs']
        self.assertEqual(set(workflow['package']['needs']), {'prepare', 'stock', 'uki'})

        def add_job(job, start, lane=''):
            name = job['name'].replace('${{ matrix.provider }}', lane)
            skip = {'failure()'}
            if name == '${{ matrix.name }}':
                row, = [item for item in job['strategy']['matrix']['include'] if item['lane'] == lane]
                name = row['name']
                skip.add("matrix.lane != 'installer'" if lane == 'installer' else "matrix.lane == 'installer'")
            steps = [step['name'] for step in job['steps'] if 'name' in step and step.get('if') not in skip]
            jobs.append(dict(id=len(jobs) + 1, name=name, started_at=times[start], completed_at=times[start + len(steps)],
                             head_sha=ORIGIN.revision, run_id=ORIGIN.run, run_attempt=1, labels=['ubuntu-24.04'],
                             status='completed', conclusion='success',
                             steps=[dict(name=step, started_at=times[i], completed_at=times[i + 1],
                                         status='completed', conclusion='success') for i, step in enumerate(steps, start)]))
            return next((step['started_at'] for step in jobs[-1]['steps'] if step['name'].startswith('Retain')), None)

        add_job(workflow['prepare'], 0)
        image = next(step for step in jobs[0]['steps'] if step['name'] == 'Retain the prepared Dakota ISO')
        artifacts.append(dict(id=1, name=f'finite-{ORIGIN.run}-1.iso', expired=False, size_in_bytes=len(ISO_BYTES),
                              digest='sha256:' + candidate.descriptor(ISO_BYTES)['sha256'], workflow_run=origin,
                              created_at=image['started_at'], expires_at='2099-01-01T00:00:00Z'))
        self.assertIsNone(add_job(workflow['uki'], 20, 'installer'))
        for provider, targets in qualification['providers'].items():
            uploads = {'stock': add_job(workflow['stock'], 20, provider),
                       'uki': add_job(workflow['uki'], 20, provider)}
            for target, record in targets.items():
                name = f'finite-{target}-{provider}-{ORIGIN.run}-1'
                artifacts.append(dict(id=len(artifacts) + 1, name=name, expired=False, size_in_bytes=400,
                                      digest='sha256:' + 'a' * 64, workflow_run=origin, created_at=uploads[target],
                                      expires_at='2099-01-01T00:00:00Z'))
                originals[name] = encoded(record)
        context = (candidate.stamp(times[0]), candidate.stamp(times[50])), artifacts
        return jobs, context, qualification, originals

    def test_provider_evidence_requires_every_successful_native_job_and_original_receipt(self):
        jobs, context, qualification, originals = self.qualifier_jobs()
        self.client.api.return_value = dict(total_count=len(jobs), jobs=jobs)
        artifacts = context[1]
        args = self.client, ORIGIN, context, 1, qualification
        with patch.object(candidate, 'archive') as archive, patch.object(candidate, 'small') as small:
            small.side_effect = lambda *_: originals[archive.call_args.args[0]['name']]
            candidate.verify_qualifiers(*args)
            self.assertEqual(archive.call_count, 4)
            jobs[-1]['conclusion'] = 'skipped'
            with self.assertRaisesRegex(ValueError, 'job did not succeed'):
                candidate.verify_qualifiers(*args)
            jobs[-1]['conclusion'] = 'success'
            # A valid activation from some other boot cannot replace this stock job's receipt.
            desktop = qualification['providers']['community']['stock']['result']['desktop']
            original = desktop['bootID']
            desktop['bootID'] = '99999999-1111-2222-3333-444444444444'
            with self.assertRaisesRegex(ValueError, 'receipt differs'):
                candidate.verify_qualifiers(*args)
            desktop['bootID'] = original
            originals[artifacts[-1]['name']] = encoded({'replacement': True})
            with self.assertRaisesRegex(ValueError, 'receipt differs'):
                candidate.verify_qualifiers(*args)

    def test_clean_installer_must_succeed_after_preparation_and_before_packaging(self):
        jobs, context, qualification, _ = self.qualifier_jobs()
        prep, installer = jobs[:2]
        self.client.api.return_value = dict(total_count=len(jobs), jobs=jobs)
        args = self.client, ORIGIN, context, 1, qualification
        for step in installer['steps']:
            if step['name'].startswith(('Download', 'Verify', 'Exercise')):
                with self.subTest(step=step['name']), patch.dict(step, conclusion='skipped'), \
                        self.assertRaisesRegex(ValueError, 'step did not complete'):
                    candidate.verify_qualifiers(*args)
        for fields in (dict(started_at=prep['started_at']), dict(completed_at='2026-12-10T16:00:51Z')):
            with self.subTest(fields=fields), patch.dict(installer, fields), \
                    self.assertRaisesRegex(ValueError, 'timing'):
                candidate.verify_qualifiers(*args)

    def test_clean_installer_retries_require_the_latest_job_since_preparation(self):
        jobs, context, qualification, originals = self.qualifier_jobs()
        prep, installer = jobs[:2]
        retry = dict(installer, run_attempt=2, id=27)
        attempts = {1: jobs, 2: [], 3: []}

        def read(path):
            rows = attempts[int(path.split('/attempts/')[1].split('/')[0])]
            return dict(total_count=len(rows), jobs=rows)

        self.client.api.side_effect = read
        args = self.client, replace(ORIGIN, attempt=3), context
        with patch.object(candidate, 'archive') as archive, patch.object(candidate, 'small') as small:
            small.side_effect = lambda *_: originals[archive.call_args.args[0]['name']]
            candidate.verify_qualifiers(*args, 1, qualification)  # Packaging retry only.
            attempts[2] = [retry]
            with patch.dict(installer, conclusion='failure'):
                candidate.verify_qualifiers(*args, 1, qualification)  # Installer fixed on retry.
            for fields in (dict(conclusion='failure'), dict(conclusion='skipped'), dict(run_attempt=1),
                           dict(head_sha='c' * 40), dict(run_id=ORIGIN.run + 1)):
                with self.subTest(fields=fields), patch.dict(retry, fields), \
                        self.assertRaisesRegex(ValueError, 'job did not succeed'):
                    candidate.verify_qualifiers(*args, 1, qualification)
            attempts[2] = [retry, retry]
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                candidate.verify_qualifiers(*args, 1, qualification)
            attempts[2] = [dict(prep, run_attempt=2)]
            with self.assertRaisesRegex(ValueError, 'Missing upstream installer'):
                candidate.verify_qualifiers(*args, 2, qualification)

    def test_never_overwrites_existing_or_linked_destination(self):
        self.output.symlink_to(self.output.with_name('missing'))
        with self.assertRaisesRegex(ValueError, 'new directory'):
            self.stage()
        self.assertTrue(self.output.is_symlink())

    def test_native_artifact_must_be_uploaded_in_the_successful_step_window(self):
        origin = {'id': ORIGIN.run, 'head_sha': ORIGIN.revision, 'head_branch': ORIGIN.branch,
                  'head_repository_id': candidate.REPOSITORY_ID, 'repository_id': candidate.REPOSITORY_ID}
        artifact = {'id': 11, 'name': 'evidence', 'expired': False, 'size_in_bytes': 3,
                    'digest': 'sha256:' + 'a' * 64, 'workflow_run': origin,
                    'created_at': '2026-12-10T16:00:02Z', 'expires_at': '2099-01-01T00:00:00Z'}
        window = (datetime(2026, 12, 10, 16, 0, 0, tzinfo=timezone.utc), datetime(2026, 12, 10, 16, 0, 2, tzinfo=timezone.utc))
        self.assertIs(candidate.native_artifact([artifact], ORIGIN, 'evidence', window, 4), artifact)
        for fields in (dict(created_at='2026-12-10T16:00:03Z'), dict(expired=True), dict(size_in_bytes=0),
                       dict(expires_at='2000-01-01T00:00:00Z'), dict(workflow_run=dict(origin, id=55))):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, 'exact successful native upload'):
                candidate.native_artifact([{**artifact, **fields}], ORIGIN, 'evidence', window, 4)
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            candidate.native_artifact([artifact, artifact], ORIGIN, 'evidence', window, 4)

    def test_retries_must_use_the_latest_prepared_iso_without_falling_back(self):
        jobs, (window, artifacts), _, _ = self.qualifier_jobs()
        prep, raw = jobs[0], artifacts[0]
        attempts = {1: jobs, 2: []}

        def read(path):
            rows = attempts[int(path.split('/attempts/')[1].split('/')[0])]
            return dict(total_count=len(rows), jobs=rows)

        self.client.api.side_effect = read
        args = self.client, replace(ORIGIN, attempt=3), [], artifacts, window
        self.assertIs(candidate.prepared_image(*args), raw)
        retry = dict(prep, run_attempt=2, id=27)
        attempts[2] = [retry]
        with self.assertRaisesRegex(ValueError, 'Missing or ambiguous'):
            candidate.prepared_image(*args)  # Only attempt one's ISO exists.
        newer = dict(raw, id=28, name=f'finite-{ORIGIN.run}-2.iso')
        artifacts.append(newer)
        self.assertIs(candidate.prepared_image(*args), newer)
        upload = next(step for step in retry['steps'] if step['name'] == 'Retain the prepared Dakota ISO')
        checked = next(step for step in retry['steps'] if step['name'] == 'Check the raw upload against the sealed image')
        for row, change in ((retry, dict(conclusion='failure')), (retry, dict(run_attempt=1)),
                            (upload, dict(conclusion='skipped')), (upload, dict(started_at=prep['started_at'])),
                            (checked, dict(conclusion='failure')), (checked, dict(started_at=upload['started_at'])),
                            (newer, dict(expired=True)), (newer, dict(created_at=prep['started_at']))):
            with self.subTest(change=change), patch.dict(row, change), self.assertRaises(ValueError):
                candidate.prepared_image(*args)
        attempts[2] = [retry, retry]
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            candidate.prepared_image(*args)
        attempts.update({1: [], 2: []})
        with self.assertRaisesRegex(ValueError, 'Missing Dakota preparation'):
            candidate.prepared_image(*args)

    def test_package_must_verify_the_original_raw_image_after_the_provider_jobs(self):
        package = yaml.safe_load((ROOT / candidate.WORKFLOW).read_text())['jobs']['package']
        times = [f'2026-12-10T16:00:{second:02d}Z' for second in range(60)]
        repo = {'id': candidate.REPOSITORY_ID, 'full_name': candidate.REPOSITORY}
        native = dict(id=ORIGIN.run, head_sha=ORIGIN.revision, head_branch=ORIGIN.branch,
                      head_repository_id=repo['id'], repository_id=repo['id'])
        passed = dict(status='completed', conclusion='success')
        run = dict(**native, **passed, run_attempt=1, workflow_id=447967996, path=candidate.WORKFLOW,
                   event='push', repository=repo, head_repository=repo, created_at=times[0], updated_at=times[46])
        pull = dict(number=ORIGIN.pull_request, state='closed', merged=True, merge_commit_sha=ORIGIN.merge,
                    head=dict(ref=ORIGIN.branch, sha=ORIGIN.revision, repo=repo), base=dict(ref='main', repo=repo))
        jobs, (_, artifacts), _, _ = self.qualifier_jobs()
        steps = []
        for i, step in enumerate(package['steps'], 32):
            if 'name' not in step:
                continue
            steps.append(dict(**passed, name=step['name'], started_at=times[i], completed_at=times[i+1]))
            if not step.get('uses', '').startswith('actions/upload-artifact@'):
                continue
            options = step['with']
            self.assertIsNot(options.get('archive'), False)
            name = options['name']
            name = name.replace('${{ github.run_id }}', str(ORIGIN.run)).replace('${{ github.run_attempt }}', '1')
            artifacts.append(dict(id=i, name=name, expired=False, size_in_bytes=400, digest='sha256:' + 'a' * 64,
                                  workflow_run=native, created_at=times[i], expires_at='2099-01-01T00:00:00Z'))
        job = dict(**passed, name=package['name'], id=31, head_sha=ORIGIN.revision, run_id=ORIGIN.run,
                   run_attempt=1, labels=['ubuntu-24.04'], started_at=times[31], completed_at=times[45], steps=steps)
        jobs.append(job)
        args = self.client, ORIGIN.run, 1, ORIGIN.pull_request, ORIGIN.merge
        with patch.object(candidate, 'verify_merge', return_value=(self.pins, candidate.stamp(times[49]))):
            self.client.api.side_effect = [run, pull, dict(total_count=len(jobs), jobs=jobs),
                                           dict(total_count=len(artifacts), artifacts=artifacts)]
            self.assertEqual(candidate.verify_producer(*args)[-1]['name'], f'finite-{ORIGIN.run}-1.iso')
            next(step for step in steps if step['name'] == 'Verify and link the complete qualified ISO')['conclusion'] = 'skipped'
            self.client.api.side_effect = [run, pull, dict(total_count=len(jobs), jobs=jobs)]
            with self.assertRaisesRegex(ValueError, 'Verify and link'):
                candidate.verify_producer(*args)

    def test_native_run_refuses_forks_and_wrong_attempts(self):
        repository = {'id': candidate.REPOSITORY_ID, 'full_name': candidate.REPOSITORY}
        native = {'id': ORIGIN.run, 'run_attempt': ORIGIN.attempt, 'event': 'push', 'path': candidate.WORKFLOW,
                  'head_sha': ORIGIN.revision, 'head_branch': ORIGIN.branch, 'repository': repository,
                  'head_repository': repository, 'status': 'completed', 'conclusion': 'success'}
        expected = ORIGIN.run, ORIGIN.attempt, candidate.WORKFLOW, 'push', ORIGIN.revision, ORIGIN.branch
        candidate.verify_native_run(native, *expected)
        for replacement in ({'head_repository': {**repository, 'id': 42}}, {'run_attempt': 2},
                            {'path': '.github/workflows/different.yml'}, {'conclusion': 'failure'}):
            with self.assertRaisesRegex(ValueError, 'exact successful same-repository'):
                candidate.verify_native_run({**native, **replacement}, *expected)

    def test_merge_authority_scopes_inventory_on_busy_commits(self):
        merged = candidate.stamp('2026-12-16T17:48:03Z')
        check = dict(name='Maintainer decision authority', head_sha=ORIGIN.merge, status='completed',
                     conclusion='success', app=dict(id=5384448, slug='cl-decider'),
                     output=dict(summary='Eligible human approval verified for governed changes.'),
                     completed_at='2026-12-16T17:47:31Z')
        path = (f'commits/{ORIGIN.merge}/check-runs?check_name=Maintainer%20decision%20authority'
                '&app_id=5384448&filter=latest&per_page=100')
        # The first page of the unfiltered endpoint is incomplete even if it
        # happens to contain the required check.
        busy = dict(total_count=111, check_runs=[check] + [{} for _ in range(99)])
        self.client.api.side_effect = lambda url: dict(total_count=1, check_runs=[check]) if url == path else busy
        candidate.verify_merge_authority(self.client, ORIGIN.merge, merged)
        self.client.api.assert_called_once_with(path)

        self.client.api.side_effect = None
        self.client.api.return_value = busy
        with self.assertRaisesRegex(ValueError, 'Incomplete Dakota GitHub check_runs inventory'):
            candidate.verify_merge_authority(self.client, ORIGIN.merge, merged)
        for checks in ([], [check, check], [dict(check, head_sha=ORIGIN.revision)],
                       [dict(check, app=dict(id=15368, slug='cl-decider'))],
                       [dict(check, app=dict(id=5384448, slug='other'))],
                       [dict(check, name='CI gate')], [dict(check, status='in_progress')],
                       [dict(check, conclusion='failure')], [dict(check, output={})],
                       [dict(check, completed_at='2026-12-16T17:48:04Z')]):
            with self.subTest(checks=checks), self.assertRaisesRegex(ValueError, 'maintainer authority'):
                self.client.api.return_value = dict(total_count=len(checks), check_runs=checks)
                candidate.verify_merge_authority(self.client, ORIGIN.merge, merged)

    def test_all_desktop_probes_are_immutable_qualification_inputs(self):
        sha = 'd' * 40
        probes = ['tests/integration/' + name for name in
                  ('gnome-flatpak.sh', 'gnome-flatpak-frame.py', 'gnome-homebrew.sh')]
        self.client.api.return_value = {'sha': sha, 'truncated': False, 'tree': [
            {'type': 'blob', 'mode': '100644', 'path': path, 'sha': sha} for path in probes]}
        self.assertEqual(set(candidate.checkout_tree(self.client, {'tree': {'sha': sha}})), set(probes))

    def test_qualification_binds_the_root_flake_and_the_actions_actually_used(self):
        jobs = yaml.safe_load((ROOT / candidate.WORKFLOW).read_text())['jobs']
        actions = {step['uses'][2:] + '/action.yml' for job in jobs.values() for step in job['steps']
                   if step.get('uses', '').startswith('$/.github/actions/')}
        sha = 'b' * 40
        paths = actions | {'flake.nix', 'flake.lock', '.github/actions/setup-gitleaks/action.yml',
                           '.github/actions/review-app-token/action.yml', 'scripts/ci/ci-options.py'}
        self.client.api.return_value = {'sha': sha, 'truncated': False, 'tree': [
            {'type': 'blob', 'mode': '100644', 'path': path, 'sha': sha} for path in paths]}
        self.assertEqual(set(candidate.checkout_tree(self.client, {'tree': {'sha': sha}})),
                         actions | {'flake.nix', 'flake.lock'})

    def test_git_tree_projection_refuses_partial_inventories(self):
        sha = 'a' * 40
        tree = {'sha': sha, 'truncated': False, 'tree': [{'type': 'blob', 'mode': '100755',
                                                         'path': 'scripts/dakota/test.sh', 'sha': sha},
                                                        {'type': 'blob', 'mode': '100644',
                                                         'path': 'scripts/bluebuild/native_oci.py', 'sha': sha},
                                                        {'type': 'blob', 'mode': '100644',
                                                         'path': 'sources/foundation.json', 'sha': sha},
                                                        {'type': 'blob', 'mode': '100644',
                                                         'path': 'scripts/ci/dakota_release_candidate.py', 'sha': sha}]}
        self.client.api.return_value = tree
        self.assertEqual(candidate.checkout_tree(self.client, {'tree': {'sha': sha}}),
                         {'scripts/dakota/test.sh': ('100755', sha),
                          'sources/foundation.json': ('100644', sha),
                          'scripts/bluebuild/native_oci.py': ('100644', sha)})
        tree['truncated'] = True
        with self.assertRaisesRegex(ValueError, 'Incomplete Git tree'):
            candidate.checkout_tree(self.client, {'tree': {'sha': sha}})

    def test_a_resumed_publisher_requires_exact_forward_ancestry(self):
        original, current = 'a' * 40, 'b' * 40
        self.client.api.return_value = {'status': 'ahead', 'merge_base_commit': {'sha': original}}
        candidate.require_ancestor(self.client, original, current, 'different source')
        self.client.api.assert_called_once_with(f'compare/{original}...{current}')
        self.client.api.return_value = {'status': 'diverged', 'merge_base_commit': {'sha': original}}
        with self.assertRaisesRegex(ValueError, 'different source'):
            candidate.require_ancestor(self.client, original, current, 'different source')


class StableUpdate(unittest.TestCase):
    def setUp(self):
        import dakota_published_audit as audit

        self.reader = Mock(env={'HOME': '/read-only'})
        self.now, self.old = {}, {}
        self.pins, self.payloads = {}, {}
        key = 'dakota-iso-qualification.json'
        for item, prior in ((self.now, False), (self.old, True)):
            pins, _, evidence = fixture(image=candidate.FINITE_IMAGE, prior=prior)
            pins['dakota-uki-verifier.json'] = json.loads((ROOT / 'sources/dakota-uki-verifier.json').read_bytes())
            pin, raw = pins['dakota.json'], evidence[key]
            self.pins[prior], self.payloads[prior] = pins, raw
            item.update(schema=3, nativeImage=pin['nativeImage'], channel='stable', compatibility='finite-1',
                        producerRun=ORIGIN.run, producerAttempt=ORIGIN.attempt, sourceRevision=ORIGIN.revision,
                        qualificationMerge='c' * 40 if prior else ORIGIN.merge,
                        isoSha256=candidate.descriptor(ISO_BYTES)['sha256'],
                        qualificationSha256=candidate.descriptor(raw)['sha256'],
                        baseManifest=pin['nativeDigest'], updateManifest=pin['update']['nativeDigest'])
        self.old.update(assets=[dict(name=key, id=23, size=len(self.payloads[True]), sha256=self.old['qualificationSha256'])])
        self.raw = zip_bytes(fixture(image=candidate.FINITE_IMAGE)[2])
        self.digest = 'sha256:' + hashlib.sha256(self.raw).hexdigest()
        self.now.update(evidenceArtifactId=5, evidenceArtifactDigest=self.digest)
        self.metadata = dict(id=5, name='finite-qualification-987-1', digest=self.digest,
                             size_in_bytes=len(self.raw), expired=False)
        self.api = {'actions/artifacts/5': self.metadata,
                    'compare/' + self.old['qualificationMerge'] + '...' + self.now['qualificationMerge']:
                        dict(status='ahead', merge_base_commit={'sha': self.old['qualificationMerge']})}
        self.reader.api.side_effect = self.api.__getitem__

        def source(reader, item, path):
            self.assertIs(reader, self.reader)
            return self.pins[item is self.old][path.removeprefix('sources/')]

        def download(command, **kwargs):
            if command[0] == 'gh':
                self.assertEqual(command[-1], 'repos/closure-labs/finite/actions/artifacts/5/zip')
                self.assertEqual(kwargs['env'], self.reader.env)
                kwargs['stdout'].write(self.raw)
            else:
                self.assertEqual(command[0], 'curl')
                self.assertNotIn('GH_TOKEN', kwargs['env'])
                self.assertEqual(command[-1], 'https://api.github.com/repos/closure-labs/finite/releases/assets/23')
                kwargs['stdout'].write(self.payloads[True])
            return subprocess.CompletedProcess(command, 0)

        self.enterContext(patch.object(audit, 'qualified_source', side_effect=source))
        self.enterContext(patch.object(audit, 'qualified_pin', side_effect=lambda reader, item: source(reader, item, audit.PIN_PATH)))
        self.enterContext(patch.object(subprocess, 'run', side_effect=download))

    def verify(self):
        return candidate.verify_stable_update(self.reader, self.now, self.old)

    def test_exact_signed_predecessor_and_both_provider_measurements(self):
        self.assertIs(self.verify(), True)
        for which, field, value in [('dakota.json', 'bootCertificateDerSha256', 'f' * 64),
                                    ('dakota.json', 'release', 'stable-20260101'),
                                    ('dakota.json', 'nativeDigest', 'sha256:' + '1' * 64),
                                    ('dakota-uki-verifier.json', 'bootcSha256', 'f' * 64),
                                    ('native-composefs-verifier.json', 'bootcVersion', 'changed')]:
            with self.subTest(field=field), patch.dict(self.pins[True][which], {field: value}), self.assertRaises(ValueError):
                self.verify()
        for provider in candidate.providers.PROVIDERS:
            previous = json.loads(self.payloads[True])
            previous['providers'][provider]['stock']['result']['bootTests']['begin']['bootFiles']['shimSha256'] = 'a' * 64
            with patch.object(candidate, 'previous_proof', return_value=encoded(previous)), patch.dict(
                    self.old, qualificationSha256=candidate.descriptor(encoded(previous))['sha256']), self.assertRaises(ValueError):
                self.verify()

    def test_same_manifest_refresh_keeps_bootc_and_all_image_inputs(self):
        self.pins[True] = deepcopy(self.pins[False])
        self.pins[True]['dakota.json']['installerRevision'] = '1' * 40
        self.old.update({k: self.now[k] for k in ('baseManifest', 'updateManifest', 'qualificationSha256')})
        with patch.object(candidate, 'previous_proof', return_value=self.payloads[False]):
            self.assertIs(self.verify(), True)
            with patch.dict(self.pins[False]['dakota.json'], kernelRelease='other'), self.assertRaises(ValueError):
                self.verify()
            with patch.dict(self.pins[True]['dakota-uki-verifier.json'], bootcSha256='f' * 64), self.assertRaises(ValueError):
                self.verify()

    def test_missing_replaced_or_foreign_evidence_denies_promotion(self):
        for record, change in ((self.metadata, {'expired': True}), (self.metadata, {'id': 42}),
                               (self.metadata, {'name': 'other'}), (self.now, {'evidenceArtifactDigest': 'bad'}),
                               (self.now, {'qualificationSha256': '0' * 64}), (self.old, {'compatibility': 'other'}),
                               (self.old, {'channel': 'rc'}), (self.old, {'qualificationSha256': '0' * 64})):
            with self.subTest(field=list(change)), patch.dict(record, change), self.assertRaises(ValueError):
                self.verify()
        with patch.object(self, 'raw', self.raw[::-1]), self.assertRaises(ValueError):
            self.verify()
        with patch.dict(self.payloads, {True: self.payloads[True][::-1]}), self.assertRaises(ValueError):
            self.verify()


class PublisherEligibility(unittest.TestCase):
    """Exercise verify_merge across a reviewed merge, publisher checkout and newer live main."""

    def setUp(self):
        base, self.checkout, self.live = 'c' * 40, 'd' * 40, 'e' * 40
        branch = f'gh-readonly-queue/main/pr-{ORIGIN.pull_request}-{base}'
        repository = dict(id=candidate.REPOSITORY_ID, full_name=candidate.REPOSITORY)
        self.pull = dict(merged_at='2026-12-16T17:48:03Z')
        passed = dict(status='completed', conclusion='success', head_sha=ORIGIN.merge)
        finish = '2026-12-16T17:47:31Z'
        review = dict(state='COMMENTED', commit_id=ORIGIN.revision, submitted_at='2026-12-16T16:00:00Z',
                      body='/decider approve ' + ORIGIN.revision)
        check = dict(**passed, name='Maintainer decision authority', app=dict(id=5384448, slug='cl-decider'),
                     output=dict(summary='Eligible human approval verified for governed changes.'), completed_at=finish)
        run = dict(**passed, id=42, run_attempt=1, workflow_id=309269603, event='merge_group',
                   path='.github/workflows/build.yml', head_branch=branch, updated_at=finish,
                   repository=repository, head_repository=repository)
        jobs = [dict(**passed, id=i, name=name, run_id=42, run_attempt=1, labels=['ubuntu-24.04'],
                     started_at='2026-12-16T17:30:00Z', completed_at=finish)
                for i, name in enumerate(('CI gate', 'Nix and runtime contracts'), 1)]
        self.api = {
            f'pulls/{ORIGIN.pull_request}/reviews?per_page=100': [review],
            f'commits/{ORIGIN.merge}/check-runs?check_name=Maintainer%20decision%20authority'
            '&app_id=5384448&filter=latest&per_page=100': dict(total_count=1, check_runs=[check]),
            f'actions/workflows/build.yml/runs?event=merge_group&head_sha={ORIGIN.merge}&per_page=100':
                dict(total_count=1, workflow_runs=[run]),
            'actions/runs/42/attempts/1': run,
            'actions/runs/42/attempts/1/jobs?per_page=100': dict(total_count=2, jobs=jobs),
            'branches/main': dict(name='main', protected=True, commit=dict(sha=self.live)),
        }
        for ancestor, descendant in ((ORIGIN.merge, self.checkout), (self.checkout, self.live), (ORIGIN.merge, self.live)):
            self.api[f'compare/{ancestor}...{descendant}'] = dict(status='ahead', merge_base_commit=dict(sha=ancestor))

        blobs = []
        inputs = ['sources/dakota.json', 'sources/native-composefs-verifier.json', 'sources/foundation.json',
                  candidate.WORKFLOW, 'scripts/dakota/qualify-iso-home.sh']
        if (ROOT / 'sources/dakota-security.json').exists():
            inputs.append('sources/dakota-security.json')
        for path in inputs:
            raw = (ROOT / path).read_bytes()
            sha = hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest()
            blobs.append(dict(type='blob', path=path, mode='100644', sha=sha))
        self.trees = {}
        for index, sha in enumerate((ORIGIN.revision, ORIGIN.merge, self.checkout, self.live), 1):
            tree = str(index) * 40
            entries = deepcopy(blobs)
            entries.append(dict(type='blob', path='docs/dakota-physical-pilot.md', mode='100644', sha=sha))
            self.trees[sha] = {entry['path']: entry for entry in entries}
            self.api['git/commits/' + sha] = dict(sha=sha, tree=dict(sha=tree))
            self.api[f'git/trees/{tree}?recursive=1'] = dict(sha=tree, truncated=False, tree=entries)
        self.api['git/commits/' + ORIGIN.merge]['parents'] = [dict(sha=base), dict(sha=ORIGIN.revision)]
        self.client = Mock()
        self.client.api.side_effect = self.api.__getitem__

    def test_fresh_and_resumed_publication_allow_unrelated_main_changes(self):
        for checkout in (self.live, self.checkout, ORIGIN.merge):
            with self.subTest(checkout=checkout):
                pins, merged = candidate.verify_merge(self.client, ORIGIN, self.pull, checkout)
                self.assertEqual(pins['foundation.json'], json.loads((ROOT / 'sources/foundation.json').read_bytes()))
                self.assertEqual(merged, candidate.stamp(self.pull['merged_at']))

    def test_changed_qualification_inputs_block_publication_even_on_an_old_checkout(self):
        self.trees[self.live]['scripts/dakota/qualify-iso-home.sh']['sha'] = 'f' * 40
        with self.assertRaisesRegex(ValueError, 'inputs changed on protected main'):
            candidate.verify_merge(self.client, ORIGIN, self.pull, self.live)
        with self.assertRaisesRegex(ValueError, 'inputs changed since the original publisher checkout'):
            candidate.verify_merge(self.client, ORIGIN, self.pull, self.checkout)

    def test_review_policy_must_match_even_when_all_remote_trees_agree(self):
        path = 'sources/dakota-security.json'
        for revision, tree in self.trees.items():
            if path in tree:
                tree[path]['sha'] = 'f' * 40
            else:
                sha = self.api['git/commits/' + revision]['tree']['sha']
                entries = self.api[f'git/trees/{sha}?recursive=1']['tree']
                entries.append(dict(type='blob', path=path, mode='100644', sha='f' * 40))
        with self.assertRaisesRegex(ValueError, 'Security policy differs'):
            candidate.verify_merge(self.client, ORIGIN, self.pull, self.live)

    def test_changed_publisher_checkout_is_rejected_even_if_live_main_matches_again(self):
        self.trees[self.checkout][candidate.WORKFLOW]['mode'] = '100755'
        with self.assertRaisesRegex(ValueError, 'inputs changed on protected main'):
            candidate.verify_merge(self.client, ORIGIN, self.pull, self.checkout)

    def test_matching_inputs_cannot_replace_either_ancestry_check(self):
        for parent, child in ((ORIGIN.merge, self.checkout), (self.checkout, self.live)):
            comparison = self.api[f'compare/{parent}...{child}']
            with self.subTest(ancestor=parent), patch.dict(comparison, status='diverged'):
                with self.assertRaisesRegex(ValueError, 'not an ancestor'):
                    candidate.verify_merge(self.client, ORIGIN, self.pull, self.checkout)


if __name__ == '__main__':
    unittest.main()
