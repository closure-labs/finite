"""Verify deterministic local Dakota release staging and fail-closed evidence binding."""
from copy import deepcopy
from datetime import datetime, timezone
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


def fixture():
    pins = {name: json.loads((ROOT / 'sources' / name).read_bytes())
            for name in ('dakota.json', 'native-composefs-verifier.json')}
    pin, importer = pins['dakota.json'], pins['native-composefs-verifier.json']
    certificate = b'test der certificate bytes'
    pin['bootCertificateDerSha256'] = candidate.descriptor(certificate)['sha256']
    base, update = ({'schema': 1, 'variant': role, 'bootType': 'Bls', 'image': pin['image'],
                     'manifestDigest': selected['digest'], 'release': selected['release'],
                     'sourceRevision': selected['revision'],
                     'workflowRevision': selected.get('workflowRevision', selected['revision']),
                     'certificateDerSha256': pin['bootCertificateDerSha256'], 'bootableRootDigest': root * 128,
                     'archiveSha256': archive * 64, 'importerBinarySha256': importer['bootcSha256'],
                     'importerVersion': importer['bootcVersion'],
                     'bootFiles': {'usr/lib/modules/7.3.8/vmlinuz': '1' * 64,
                                   'usr/lib/modules/7.3.8/initramfs.img': '2' * 64,
                                   'usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed': '3' * 64}}
                    for role, selected, root, archive in (('base', pin, 'a', 'c'), ('update', pin['update'], 'b', 'd')))
    inputs = {'schema': 1, 'sourceRevision': ORIGIN.revision, 'runId': str(ORIGIN.run),
              'runAttempt': str(ORIGIN.attempt), 'baseManifest': pin['digest'], 'updateManifest': pin['update']['digest']}
    media = {'manifest_digest': pin['digest'], 'image_reference': pin['image'] + ':stable',
             'image_id': base['bootableRootDigest']}
    cert = pin['bootCertificateDerSha256']
    iso = candidate.descriptor(ISO_BYTES)
    pilot = {'README.md': b'operator instructions', 'inputs.json': encoded(inputs), 'integrity.json': encoded(base),
             'iso/dakota-live.iso': ISO_BYTES, 'iso/dakota-live.json': encoded(media),
             'iso/dakota-live.repart.json': b'[{"partition":1}]', 'nix-provisioning.tar.gz': KIT,
             'nix-provisioning.sha256': (candidate.descriptor(KIT)['sha256'] + '  nix-provisioning.tar.gz\n').encode(),
             'pilot.cer': certificate, 'pilot.pem': ssl.DER_cert_to_PEM_cert(certificate).encode()}
    hashes = lambda name: candidate.descriptor(pilot[name])['sha256']
    pilot['iso/iso-integrity.json'] = encoded({
        'schema': 1, 'kind': 'dakota-type1-live', 'bootType': 'Bls', 'validationOnly': True,
        'imageOrigin': media['image_reference'], 'manifestDigest': pin['digest'], 'sourceRevision': pin['revision'],
        'bootableRootDigest': base['bootableRootDigest'], 'archiveSha256': base['archiveSha256'],
        'certificateDerSha256': cert, 'type1IntegritySha256': hashes('integrity.json'),
        'metadataSha256': hashes('iso/dakota-live.json'), 'repartSha256': hashes('iso/dakota-live.repart.json'),
        'isoSha256': iso['sha256'], 'isoBytes': iso['bytes'],
        'upstream': {'image': pin['image'], 'repository': pin['repository'], 'release': pin['release'], 'revision': pin['revision'],
                     'workflowRevision': base['workflowRevision'], 'baseDigest': pin['digest'],
                     'buildStreamImage': 'registry.gitlab.com/freedesktop-sdk/infrastructure/freedesktop-sdk-docker-images/bst2@sha256:' + '7'*64},
    })
    update_bytes = encoded(update)
    checkpoint = {**inputs, 'repository': candidate.REPOSITORY, 'validationOnly': True, 'kind': 'finite-dakota-prepared-inputs',
                  'files': {**{'pilot/' + name: candidate.descriptor(data) for name, data in pilot.items() if name != 'README.md'},
                            'iso-update-integrity.json': candidate.descriptor(update_bytes),
                            'update.oci.tar': {'bytes': 1024, 'sha256': update['archiveSha256']}}}
    boots = {}
    for index, phase in enumerate(candidate.PHASES):
        source = update if phase == 'updated' else base
        boots[phase] = {'schema': 1, 'phase': phase, 'bootID': f'{index:08d}-0000-0000-0000-000000000000',
                        'espPartUUID': '11111111-1111-1111-1111-111111111111', 'luksUUID': '22222222-2222-2222-2222-222222222222',
                        'secureBoot': True, 'shimValidated': True, 'mokEnrolled': True,
                        'bootType': 'Bls', 'bootloader': 'systemd', 'missingVerityAllowed': False,
                        'rootVerity': source['bootableRootDigest'], 'manifestDigest': source['manifestDigest'],
                        'tpmPresent': phase != 'recovery', 'tpmTokenVerified': phase != 'recovery',
                        'tpmToken': '1', 'tpmKeyslot': '2', 'recoveryKeyslot': '0', 'tpmPCRs': [7],
                        'stagedManifestDigest': update['manifestDigest'] if phase == 'stage' else '',
                        'stagedRootVerity': update['bootableRootDigest'] if phase == 'stage' else '',
                        'rollbackRootVerity': {'updated': base['bootableRootDigest'], 'rolled-back': update['bootableRootDigest']}.get(phase, ''),
                        'rollbackQueued': phase == 'updated',
                        'nix': {'ordinaryUsers': 2, 'daemonActive': True, 'hostNixAbsent': True, 'rootReadOnly': True,
                                'privateNixMount': True, 'witness': '/nix/store/' + 'e' * 32 + '-witness'},
                        'bootFiles': {'kernelSha256': '1'*64, 'initrdSha256': '2'*64, 'loaderSha256': '3'*64, 'shimSha256': '4'*64,
                                      'certificateDerSha256': cert, 'entry': 'bootc_bluefin_dakota-test.conf',
                                      'shimPath': '/EFI/dakota/shimx64.efi', 'loaderPath': '/EFI/dakota/grubx64.efi'}}
    kit = candidate.descriptor(KIT)['sha256']
    qualification = dict(schema=2, isoSha256=iso['sha256'], kitSha256=kit, providers={})
    for provider in ('determinate', 'community'):
        result = dict(schema=1, isoSha256=iso['sha256'], bootTests=deepcopy(boots), updateTransport='verified-local-oci-archive')
        for boot in result['bootTests'].values():
            boot['nix']['provider'] = provider
        identity = dict(schema=1, sourceRevision=ORIGIN.revision, runId=str(ORIGIN.run),
                        runAttempt=str(ORIGIN.attempt), kitSha256=kit, provider=provider)
        qualification['providers'][provider] = dict(stock=dict(**identity, result=result),
                                                   uki=dict(**identity, roundTrip=True, transferResume=True,
                                                            signedNar=True, serviceIsolation=True, liveGc=True,
                                                            appArmorEnforcing=True))
    evidence = {'dakota-iso-qualification.json': encoded(qualification), 'inputs.json': encoded(inputs),
                'iso-update-integrity.json': update_bytes, 'prepared-inputs.json': encoded(checkpoint)}
    pilot['dakota-iso-qualification.json'] = evidence['dakota-iso-qualification.json']
    return pins, pilot, evidence


class DakotaCandidate(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / 'staged'
        self.pins, self.pilot, self.evidence = fixture()
        self.client = Mock()

    def stage(self, corrupt_archive=False):
        raw = dict(enumerate((zip_bytes(self.pilot), zip_bytes(self.evidence)), 1))
        artifacts = [{'id': i, 'size_in_bytes': len(data), 'digest': 'sha256:' + candidate.descriptor(data)['sha256']}
                     for i, data in raw.items()]
        if corrupt_archive:
            artifacts[0]['digest'] = 'sha256:' + 'f' * 64

        def download(command, *, stdout, stderr, timeout, **kwargs):
            artifact_id = int(command[-1].split('/')[-2])
            self.assertEqual(command, ['gh', 'api',
                                       f'repos/{candidate.REPOSITORY}/actions/artifacts/{artifact_id}/zip'])
            # Run the real archive reader with the production transfer budget.
            self.assertEqual(timeout, {1: 1800, 2: 120}[artifact_id])
            self.assertEqual(stderr, subprocess.PIPE)
            stdout.write(raw[artifact_id])
            return subprocess.CompletedProcess(command, 0)

        with patch.object(candidate, 'verify_producer', return_value=(ORIGIN, self.pins, None, *artifacts)), \
                patch.object(candidate, 'verify_qualifiers'), \
                patch.object(archive_read.subprocess, 'run', side_effect=download), patch.object(candidate, 'PART_SIZE', 13):
            return candidate.stage(self.client, ORIGIN.run, ORIGIN.attempt, ORIGIN.pull_request, ORIGIN.merge, self.output)

    def test_stages_exact_flat_assets_and_deterministic_chunks(self):
        result = self.stage()
        actual = sorted(self.output.glob('*.part*'))
        self.assertEqual([file.name for file in actual], [f'{candidate.ISO}.part{i:02d}' for i in range(4)])
        self.assertEqual(b''.join(file.read_bytes() for file in actual), ISO_BYTES)
        self.assertEqual([file.stat().st_size for file in actual], [13, 13, 13, 1])
        self.assertEqual((self.output / 'nix-provisioning.tar.gz').read_bytes(), KIT)
        self.assertEqual(result['isoSha256'], candidate.descriptor(ISO_BYTES)['sha256'])
        self.assertEqual(result['isoSize'], len(ISO_BYTES))
        self.assertEqual((result['producerRun'], result['qualificationPr']), (ORIGIN.run, ORIGIN.pull_request))
        self.assertEqual(result['qualificationSha256'], candidate.descriptor(self.evidence['dakota-iso-qualification.json'])['sha256'])
        sums = (self.output / 'SHA256SUMS').read_text().splitlines()
        self.assertEqual(sums[0], result['isoSha256'] + '  ' + candidate.ISO)
        self.assertEqual(sums[1:], [candidate.descriptor(file.read_bytes())['sha256'] + '  ' + file.name
                                    for file in sorted(self.output.iterdir()) if file.name != 'SHA256SUMS'])

    def test_rejects_expanded_archive_with_changed_iso_and_removes_output(self):
        self.pilot['iso/dakota-live.iso'] = ISO_BYTES[::-1]
        with self.assertRaisesRegex(ValueError, 'ISO bytes differ'):
            self.stage()
        self.assertFalse(self.output.exists())

    def test_rejects_changed_kit_after_streaming_the_iso(self):
        self.pilot['nix-provisioning.tar.gz'] = KIT[::-1]
        with self.assertRaisesRegex(ValueError, 'Nix kit bytes differ'):
            self.stage()
        self.assertFalse(self.output.exists())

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
                self.pilot['dakota-iso-qualification.json'] = self.evidence['dakota-iso-qualification.json'] = encoded(qualification)
                with self.assertRaisesRegex(ValueError, phase):
                    self.stage()
                tests[phase][field] = original
        self.assertFalse(self.output.exists())

    def test_provider_evidence_requires_every_successful_native_job_and_original_receipt(self):
        qualification = json.loads(self.evidence['dakota-iso-qualification.json'])
        times = [f'2026-12-10T16:00:{second:02d}Z' for second in range(60)]
        jobs, artifacts, originals = [], [], {}
        origin = dict(id=ORIGIN.run, head_sha=ORIGIN.revision, head_branch=ORIGIN.branch,
                      head_repository_id=candidate.REPOSITORY_ID, repository_id=candidate.REPOSITORY_ID)
        workflow = yaml.safe_load((ROOT / candidate.WORKFLOW).read_text())['jobs']
        uki = yaml.safe_load((ROOT / workflow['uki']['uses'][2:]).read_text())['jobs']['qualify']
        self.assertEqual(set(workflow['package']['needs']), {'prepare', 'stock', 'uki'})

        def add_job(job, start, provider='', prefix=''):
            name = prefix + job['name'].replace('${{ matrix.provider }}', provider)
            steps = [step['name'] for step in job['steps'] if 'name' in step]
            jobs.append(dict(id=len(jobs) + 1, name=name, started_at=times[start], completed_at=times[start + len(steps)],
                             head_sha=ORIGIN.revision, run_id=ORIGIN.run, run_attempt=1, labels=['ubuntu-24.04'],
                             status='completed', conclusion='success',
                             steps=[dict(name=step, started_at=times[i], completed_at=times[i + 1],
                                         status='completed', conclusion='success') for i, step in enumerate(steps, start)]))
            return next(step['started_at'] for step in jobs[-1]['steps'] if step['name'].startswith('Retain'))

        add_job(workflow['prepare'], 0)
        for provider, targets in qualification['providers'].items():
            uploads = {'stock': add_job(workflow['stock'], 20, provider),
                       'uki': add_job(uki, 20, provider, workflow['uki']['name'] + ' / ')}
            for target, record in targets.items():
                name = f'finite-gnome-{target}-{provider}-{ORIGIN.run}-1'
                artifacts.append(dict(id=len(artifacts) + 1, name=name, expired=False, size_in_bytes=400,
                                      digest='sha256:' + 'a' * 64, workflow_run=origin, created_at=uploads[target],
                                      expires_at='2099-01-01T00:00:00Z'))
                originals[name] = encoded(record)
        self.client.api.return_value = dict(total_count=len(jobs), jobs=jobs)
        context = (candidate.stamp(times[0]), candidate.stamp(times[50])), artifacts
        args = self.client, ORIGIN, context, 1, qualification
        with patch.object(candidate, 'archive') as archive, patch.object(candidate, 'small') as small:
            small.side_effect = lambda *_: originals[archive.call_args.args[0]['name']]
            candidate.verify_qualifiers(*args)
            self.assertEqual(archive.call_count, 4)
            jobs[-1]['conclusion'] = 'skipped'
            with self.assertRaisesRegex(ValueError, 'job did not succeed'):
                candidate.verify_qualifiers(*args)
            jobs[-1]['conclusion'] = 'success'
            installer = next(step for job in jobs if 'community' in job['name']
                             for step in job['steps'] if 'upstream installer' in step['name'])
            installer['conclusion'] = 'skipped'
            with self.assertRaisesRegex(ValueError, 'upstream installer'):
                candidate.verify_qualifiers(*args)
            installer['conclusion'] = 'success'
            originals[artifacts[-1]['name']] = encoded({'replacement': True})
            with self.assertRaisesRegex(ValueError, 'receipt differs'):
                candidate.verify_qualifiers(*args)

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
        with self.assertRaisesRegex(ValueError, 'exact successful native upload'):
            candidate.native_artifact([{**artifact, 'created_at': '2026-12-10T16:00:03Z'}], ORIGIN, 'evidence', window, 4)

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

    def test_git_tree_projection_refuses_partial_inventories(self):
        sha = 'a' * 40
        tree = {'sha': sha, 'truncated': False, 'tree': [{'type': 'blob', 'mode': '100755',
                                                         'path': 'scripts/dakota/test.sh', 'sha': sha},
                                                        {'type': 'blob', 'mode': '100644',
                                                         'path': 'scripts/bluebuild/native_oci.py', 'sha': sha},
                                                        {'type': 'blob', 'mode': '100644',
                                                         'path': 'scripts/ci/dakota_release_candidate.py', 'sha': sha}]}
        self.client.api.return_value = tree
        self.assertEqual(candidate.checkout_tree(self.client, {'tree': {'sha': sha}}),
                         {'scripts/dakota/test.sh': ('100755', sha),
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


if __name__ == '__main__':
    unittest.main()
