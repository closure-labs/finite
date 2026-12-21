#!/usr/bin/env python3
"""Protect raw-to-sealed provenance and reject disposable signing evidence."""
import argparse
import copy
from contextlib import contextmanager
import hashlib
import importlib.util
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/bluebuild'))
spec = importlib.util.spec_from_file_location('native_handoff', ROOT / 'scripts/bluebuild/native-handoff.py')
handoff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handoff)
fixture = runpy.run_path(str(ROOT / 'tests/bluebuild/native-oci-layer.py'))['fixture']


class Handoff(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        archive = self.work / 'image.tar'
        fixture(archive)
        image = handoff.oci.Image(archive)
        digest = image.index['manifests'][0]['digest']
        image.close()
        self.args = argparse.Namespace(directory=self.work, profile='finite-native', digest=digest,
            revision='a' * 40, identity='v1:' + 'b' * 64, info=self.work / 'info.json',
            archive=archive, receipt=self.work / 'receipt.json')
        self.record = dict(profile='finite-native', publish=True, revision=self.args.revision,
            sourceRevision=self.args.revision, buildIdentity=self.args.identity,
            candidate='candidate-finite-native', qualificationMode='enforce', digest='sha256:' + 'c' * 64)
        self.record_path = self.work / 'finite-native-publication.json'
        self.save(self.record_path, self.record)
        self.reference = self.work / 'finite-native-image-ref.txt'
        self.reference.write_text(handoff.REPOSITORY + '@' + digest + '\n')
        self.info = dict(Digest=digest, Architecture='amd64', Os='linux', Labels={
            'io.finite.profile': 'finite-native', 'io.finite.build-inputs': self.args.identity,
            'io.finite.boot-architecture': 'native-composefs',
            'org.opencontainers.image.revision': self.args.revision,
            'org.opencontainers.image.base.digest': self.record['digest'],
            'org.opencontainers.image.source': 'https://github.com/closure-labs/finite'})
        self.save(self.args.info, self.info)
        signer = handoff.read(ROOT / 'sources/boot-signing.json')
        importer = handoff.read(ROOT / 'sources/native-composefs-verifier.json')
        sha = handoff.oci.sha256(archive)
        self.receipt = dict(schema=1, validationOnly=False, profile='finite-native',
            sourceRevision=self.args.revision, sourceArchiveSha256=sha, archiveSha256=sha,
            certificateDerSha256=signer['certificateDerSha256'],
            importerSha256=importer['bootcSha256'], bootableRootDigest='d' * 128,
            integrity=dict(strictVerity=True, ukis=[dict(path='boot/EFI/Linux/test.efi', sha256='e' * 64)],
                certificateDerSha256=signer['certificateDerSha256'], archiveSha256=sha,
                importerBinarySha256=importer['bootcSha256'], bootableRootDigest='d' * 128))
        self.save(self.args.receipt, self.receipt)

    def save(self, path, value):
        path.write_text(json.dumps(value))

    def test_final_digest_receipt_and_original_root_are_preserved(self):
        handoff.prepare(self.args)
        handoff.finalize(self.args)
        record = handoff.read(self.record_path)
        self.assertEqual(record['digest'], self.record['digest'])
        self.assertEqual(record['bootSeal']['sourceDigest'], self.args.digest)
        self.assertEqual(record['bootSeal']['imageDigest'], self.args.digest)
        self.assertEqual((self.work / 'finite-native-native-seal.json').read_bytes(), self.args.receipt.read_bytes())

    def test_wrong_source_profile_build_and_resume_are_rejected_before_signing(self):
        for field, value in [('publish', False), ('sourceRevision', 'f' * 40),
                             ('buildIdentity', 'v1:' + 'f' * 64), ('resumeOrigin', {}), ('bootSeal', {})]:
            with self.subTest(field=field):
                record = {**self.record, field: value}
                self.save(self.record_path, record)
                with self.assertRaises(ValueError):
                    handoff.prepare(self.args)
                self.assertFalse((self.work / 'finite-native-source.json').exists())

    def test_disposable_or_changed_receipt_cannot_become_production_evidence(self):
        handoff.prepare(self.args)
        cases = [('validationOnly', True), ('validationOnly', 0),
                 ('sourceRevision', 'f' * 40), ('sourceArchiveSha256', 'f' * 64),
                 ('certificateDerSha256', 'f' * 64), ('importerSha256', 'f' * 64),
                 ('archiveSha256', 'f' * 64), ('bootableRootDigest', 'f' * 128)]
        for field, value in cases:
            with self.subTest(field=field):
                self.save(self.args.receipt, {**self.receipt, field: value})
                with self.assertRaises(ValueError):
                    handoff.finalize(self.args)
                self.assertNotIn('bootSeal', handoff.read(self.record_path))
        for field, value in [('strictVerity', False), ('ukis', []), ('importerBinarySha256', 'f' * 64)]:
            receipt = copy.deepcopy(self.receipt)
            receipt['integrity'][field] = value
            self.save(self.args.receipt, receipt)
            with self.subTest(field=field), self.assertRaises(ValueError):
                handoff.finalize(self.args)

    def test_registry_conversion_and_wrong_labels_cannot_rebind_archive(self):
        handoff.prepare(self.args)
        self.args.digest = 'sha256:' + 'f' * 64
        with self.assertRaisesRegex(ValueError, 'manifest digest'):
            handoff.finalize(self.args)
        self.args.digest = self.info['Digest']
        self.info['Labels']['io.finite.boot-architecture'] = 'ostree'
        self.save(self.args.info, self.info)
        with self.assertRaisesRegex(ValueError, 'build identity'):
            handoff.finalize(self.args)

    def test_resume_rechecks_proof_bindings_and_strict_root(self):
        publication = runpy.run_path(str(ROOT / 'scripts/bluebuild/publication.py'))
        handoff.prepare(self.args)
        handoff.finalize(self.args)
        record = handoff.read(self.record_path)
        validate = publication['validate_boot_seal']
        validate(record, self.args.receipt.read_bytes(), self.args.digest, self.args.revision, ROOT)
        for field, value in [('buildIdentity', 'v1:' + 'f' * 64), ('sourceDigest', ''),
                             ('bootableRootDigest', 'optional'), ('validationOnly', True)]:
            changed = copy.deepcopy(record)
            changed['bootSeal'][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate(changed, self.args.receipt.read_bytes(), self.args.digest, self.args.revision, ROOT)

    def test_native_promotion_stays_closed_until_encrypted_native_qualification(self):
        publication = runpy.run_path(str(ROOT / 'scripts/bluebuild/publication.py'))
        recipes = self.work / 'recipes'
        recipes.mkdir()
        (recipes / 'finite-native.yml').write_text('labels:\n  io.finite.boot-architecture: native-composefs\n')
        evidence = self.work / '.bluebuild'
        evidence.mkdir()
        record = {**self.record, 'tags': ['finite-native'], 'publishedDigest': '',
                  'previousDigest': '', 'recoveryReason': ''}
        self.save(evidence / 'finite-native-publication.json', record)
        (evidence / 'finite-native-image-ref.txt').write_bytes(self.reference.read_bytes())
        with patch.dict('os.environ', GITHUB_SHA=self.args.revision), patch('subprocess.run') as run:
            with self.assertRaisesRegex(ValueError, 'dedicated encrypted native qualification'):
                publication['promote']('finite-native', self.work)
            run.assert_not_called()


class NativePromotion(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.module = runpy.run_path(str(ROOT / 'scripts/bluebuild/native-publication.py'))
        self.revision = 'a' * 40
        self.image = 'ghcr.io/closure-labs/finite@sha256:' + 'b' * 64
        self.previous = 'sha256:' + '1' * 64
        self.record = {'revision': self.revision, 'publishedDigest': ''}
        self.seal = {'certificateDerSha256': 'c' * 64, 'bootableRootDigest': 'd' * 128,
                     'integrity': {'ukis': [{'sha256': 'e' * 64}]}}
        self.proof = dict(schema=1, profile='finite-native-dev', image=self.image, producerRun='10',
                          producerAttempt='2', artifact='image-finite-native-dev-10-1', sourceRevision=self.revision,
                          bootCertificateDerSha256=self.seal['certificateDerSha256'],
                          bootableRootDigest=self.seal['bootableRootDigest'], ukis=self.seal['integrity']['ukis'])
        self.acceptance = dict(self.boot(self.proof, '1'), schema=1, validationOnly=False,
                              image=self.image, sourceRevision=self.revision, freshAccepted=True,
                              bootCertificateDerSha256=self.seal['certificateDerSha256'], recoveryKeyUnlock=True,
                              graphicalUnlockBoots={mode: dict(self.boot(self.proof, key), displayManagerActive=True,
                                                               unlockAgent='systemd-ask-password-plymouth.service')
                                                    for mode, key in (('graphical', '5'), ('details', '6'))})
        self.installation = {'payload': self.image, 'validationOnly': False, 'finiteRevision': self.revision,
                             'payloadTag': 'ghcr.io/closure-labs/finite:finite-native-dev'}
        for name, value in (('production-input', self.proof), ('production-acceptance', self.acceptance),
                            ('installation', self.installation)):
            self.save(name, value)

    def save(self, name, value):
        (self.directory / (name + '.json')).write_text(json.dumps(value))

    def boot(self, proof, prefix):
        return dict(profile=proof['profile'], bootableRootDigest=proof['bootableRootDigest'],
                    installedUkiSha256=proof['ukis'][0]['sha256'], bootId=prefix + '0000000-0000-0000-0000-000000000000',
                    loaderPath=r'\EFI\finite\grubx64.efi', secureBoot=True, encryptedRoot=True, selinuxEnforcing=True, efiUpdaterSucceeded=True,
                    persistence={'/etc/finite-validation-persistence': True, '/var/lib/finite-validation-persistence': True})

    def validate(self):
        return self.module['validate_vm'](self.directory, self.record, self.image, '10', '2', self.seal,
                                          'image-finite-native-dev-10-1', profile='finite-native-dev')

    def test_first_release_requires_the_same_run_digest_and_production_facts(self):
        self.validate()
        for key, value in (('validationOnly', True), ('secureBoot', False), ('encryptedRoot', False),
                           ('installedUkiSha256', 'f' * 64), ('image', self.image + '0')):
            with self.subTest(key=key):
                self.save('production-acceptance', {**self.acceptance, key: value})
                with self.assertRaisesRegex(ValueError, 'exact production encrypted Secure Boot receipt'):
                    self.validate()
        self.save('production-acceptance', {**self.acceptance, 'graphicalUnlockBoots': {}})
        with self.assertRaisesRegex(ValueError, 'requires both authenticated graphical unlock modes'):
            self.validate()
        self.save('production-acceptance', self.acceptance)
        for changed in ({'producerAttempt': '1'}, {'artifact': 'image-finite-native-dev-10-2'}):
            self.save('production-input', {**self.proof, **changed})
            with self.assertRaisesRegex(ValueError, 'exact production encrypted Secure Boot receipt'):
                self.validate()

    def test_retained_vm_receipt_requires_the_original_producer_run_and_revision(self):
        self.validate()
        validate = self.module['validate_vm']
        for revision, run in ((self.revision, '11'), ('9' * 40, '10')):
            with self.subTest(revision=revision, run=run):
                record = {**self.record, 'revision': revision}
                with self.assertRaisesRegex(ValueError, 'exact production encrypted Secure Boot receipt'):
                    validate(self.directory, record, self.image, run, self.proof['producerAttempt'],
                             self.seal, self.proof['artifact'], profile=self.proof['profile'])

    def test_channel_update_requires_exact_previous_image_update_and_rollback(self):
        self.record['publishedDigest'] = self.previous
        with self.assertRaises(ValueError):
            self.validate()
        predecessor = {**self.proof, 'image': 'ghcr.io/closure-labs/finite@' + self.previous,
                       'bootableRootDigest': '2' * 128, 'ukis': [{'sha256': '3' * 64}]}
        lifecycle = dict(schema=1, image=self.image, predecessor=predecessor,
                         switchAccepted=True, rollbackAccepted=True,
                         boots={'predecessor': self.boot(predecessor, '2'),
                                'candidate': self.boot(self.proof, '3'),
                                'rollback': self.boot(predecessor, '4')})
        self.save('production-lifecycle', lifecycle)
        with self.assertRaisesRegex(ValueError, 'exact update and rollback evidence'):
            self.validate()
        lifecycle['boots']['candidate'].update(unlockAgent='systemd-ask-password-plymouth.service',
                                               displayManagerActive=True)
        self.save('production-lifecycle', lifecycle)
        self.validate()
        for key, value in (('rollbackAccepted', False), ('predecessor', self.proof), ('boots', {})):
            with self.subTest(key=key):
                self.save('production-lifecycle', {**lifecycle, key: value})
                with self.assertRaisesRegex(ValueError, 'exact update and rollback evidence'):
                    self.validate()
        rollback = lifecycle['boots']['rollback']
        rollback['persistence']['/var/lib/finite-validation-persistence'] = False
        self.save('production-lifecycle', lifecycle)
        with self.assertRaisesRegex(ValueError, 'exact update and rollback evidence'):
            self.validate()

    def test_stable_bootstrap_requires_distinct_reviewed_predecessor_and_nix_persistence(self):
        self.proof.update(profile='finite-native', artifact='image-finite-native-10-1')
        self.acceptance.update(profile='finite-native')
        for facts in self.acceptance['graphicalUnlockBoots'].values():
            facts['profile'] = 'finite-native'
        self.installation['payloadTag'] = 'ghcr.io/closure-labs/finite:finite-native'
        self.save('production-input', self.proof)
        self.save('production-acceptance', self.acceptance)
        self.save('installation', self.installation)
        baseline = json.loads((ROOT / 'sources/native-stable-predecessor.json').read_text())['digest']
        predecessor = dict(self.proof, image='ghcr.io/closure-labs/finite@' + baseline,
                           bootableRootDigest='2' * 128, ukis=[{'sha256': '3' * 64}])
        boots = {'predecessor': self.boot(predecessor, '2'), 'candidate': self.boot(self.proof, '3'),
                 'rollback': self.boot(predecessor, '4')}
        boots['candidate'].update(unlockAgent='systemd-ask-password-plymouth.service', displayManagerActive=True)
        lifecycle = dict(schema=1, image=self.image, predecessor=predecessor,
                         switchAccepted=True, rollbackAccepted=True, boots=boots)
        validate = self.module['validate_vm']
        arguments = (self.directory, self.record, self.image, '10', '2', self.seal, self.proof['artifact'])
        with patch.dict(validate.__globals__, validate_stable_migration=Mock()) as scope:
            self.save('production-lifecycle', lifecycle)
            with self.assertRaisesRegex(ValueError, 'exact update and rollback evidence'):
                validate(*arguments, profile='finite-native')
            for boot in boots.values():
                boot['persistence']['/nix/.finite-validation-persistence'] = True
            self.save('production-lifecycle', lifecycle)
            self.assertEqual(validate(*arguments, profile='finite-native'), (self.proof, self.acceptance, baseline))
            scope['validate_stable_migration'].assert_called_once_with(
                self.directory, self.proof, self.seal, self.acceptance)
            self.record['publishedDigest'] = self.previous
            with self.assertRaisesRegex(ValueError, 'exact update and rollback evidence'):
                validate(*arguments, profile='finite-native')
            predecessor['image'] = 'ghcr.io/closure-labs/finite@' + self.previous
            self.save('production-lifecycle', lifecycle)
            self.assertEqual(validate(*arguments, profile='finite-native'),
                             (self.proof, self.acceptance, self.previous))
            self.record['publishedDigest'] = self.image.split('@')[1]
            with self.assertRaisesRegex(ValueError, 'distinct exact predecessor'):
                validate(*arguments, profile='finite-native')

    def test_stable_btrfs_receipt_matches_the_vm_attempt_and_exact_media(self):
        self.proof['profile'] = 'finite-native'
        self.seal['kernelRelease'] = '7.3.6-300.fc45.x86_64'
        self.acceptance.update(isoSha256='1' * 64, kernelRelease=self.seal['kernelRelease'])
        report = {key: self.proof[key] for key in ('profile', 'image', 'sourceRevision', 'producerRun',
                                                   'producerAttempt', 'artifact', 'bootCertificateDerSha256')}
        report.update(schema=1, validationOnly=False, rescueIsoSha256=self.acceptance['isoSha256'],
                      nativeRootDigest=self.proof['bootableRootDigest'], nativeKernelRelease=self.seal['kernelRelease'],
                      installationManifestSha256=hashlib.sha256((self.directory / 'installation.json').read_bytes()).hexdigest(),
                      boots={'nativeBootNext': {'installedUkiSha256': self.proof['ukis'][0]['sha256']}})
        self.save('migration-acceptance', report)
        validate = self.module['validate_stable_migration']
        with patch('runpy.run_path', return_value={'verify_production_result': Mock()}) as verify:
            validate(self.directory, self.proof, self.seal, self.acceptance)
            verify.return_value['verify_production_result'].assert_called_once_with(report, self.proof)
        for key, value in [('producerAttempt', '3'), ('nativeKernelRelease', 'different'),
                           ('rescueIsoSha256', '2' * 64), ('installationManifestSha256', '3' * 64), ('boots', {})]:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'exact Btrfs migration receipt'):
                self.save('migration-acceptance', {**report, key: value})
                validate(self.directory, self.proof, self.seal, self.acceptance)

    def iso_intent(self):
        return self.module['stable_iso_intent'](
            {**self.record, 'publishedDigest': self.previous}, {**self.proof, 'profile': 'finite-native'},
            {'isoSha256': '1' * 64}, self.directory,
            {'GITHUB_RUN_ATTEMPT': '3', 'NATIVE_ISO_ARTIFACT_ID': '25', 'NATIVE_ISO_ARTIFACT_DIGEST': '2' * 64,
             'FINITE_NATIVE_ISO_AGE_RECIPIENT': 'age1' + 'q' * 58})

    def iso_metadata(self, intent, name=None):
        repo = self.module['transport'].REPOSITORY_ID
        return {'id': 25, 'name': name or intent['artifactName'],
                'digest': 'sha256:' + '2' * 64, 'size_in_bytes': 9 * 1024**3,
                'expired': False, 'created_at': '2026-12-08T08:36:00Z',
                'workflow_run': {'id': 10, 'head_sha': self.revision, 'head_branch': 'main',
                                 'repository_id': repo, 'head_repository_id': repo}}

    def test_stable_iso_receipt_binds_exact_public_media_and_qualification_attempt(self):
        intent = self.iso_intent()
        artifact = self.iso_metadata(intent)
        self.assertEqual(self.module['stable_iso_publication'](intent, artifact), {
            'schema': 1, 'profile': 'finite-native', 'image': self.image, 'sourceRevision': self.revision,
            'producerRun': 10, 'qualificationAttempt': 2, 'promotionAttempt': 3, 'isoSha256': '1' * 64,
            'artifactId': 25, 'artifactName': artifact['name'], 'artifactDigest': artifact['digest'],
        })

    def test_stable_iso_rejects_ciphertext_copied_to_wrong_attempt(self):
        intent = self.iso_intent()
        transport = self.module['transport']
        artifact = self.iso_metadata(intent, transport.ciphertext_name(10, 2))
        for updated, original_job in [(artifact, True), (artifact, False),
                                      ({**artifact, 'name': transport.ciphertext_name(10, 3)}, True)]:
            with self.subTest(updated=updated, original_job=original_job), \
                    patch.object(transport, 'artifact_metadata', return_value=updated), \
                    patch.object(transport, 'step_uploaded', return_value=original_job):
                if original_job and updated == artifact:
                    self.assertEqual(transport.stage_artifact(intent), artifact)
                else:
                    with self.assertRaisesRegex(ValueError, 'exact qualification upload'):
                        transport.stage_artifact(intent)

    @contextmanager
    def promotion(self, *, record, observed, profile='finite-native', operation='promote',
                  durable=None, recovery=None):
        main = self.module['main']
        digest = self.image.split('@')[1]
        publication = self.module['publication']
        transport = self.module['transport']
        intent = self.iso_intent()
        prepared = (record, self.image, digest, self.proof, self.acceptance)
        env = {'GITHUB_ACTIONS': 'true', 'GITHUB_WORKFLOW_REF': self.module['WORKFLOW'],
               'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/main',
               'GITHUB_SHA': self.revision, 'GITHUB_RUN_ID': '10', 'VM_ATTEMPT': '2',
               'GITHUB_RUN_ATTEMPT': '3', 'SEALED_EVIDENCE': self.proof['artifact'],
               'NATIVE_ISO_INTENT_ID': '37', 'NATIVE_ISO_INTENT_DIGEST': 'b' * 64,
               'RUNNER_TEMP': str(self.directory), 'GITHUB_OUTPUT': str(self.directory / 'outputs')}
        args = ['native-publication.py', operation, '--profile', profile,
                '--vm', str(self.directory), '--evidence', str(self.directory)]
        (self.directory / transport.INTENT_FILE).write_text(json.dumps(intent))
        payload = recovery if recovery is not None else {'status': 'absent', 'prior_intent': False}
        (self.directory / 'native-iso-recovery.json').write_text(json.dumps(payload))
        with patch.dict(main.__globals__, prepare=Mock(return_value=prepared), stable_iso_intent=Mock(return_value=intent)), \
                patch.dict('os.environ', env), patch('sys.argv', args), \
                patch('subprocess.run') as command, patch.object(publication, 'promotion_state') as state, \
                patch.object(publication.upstream, 'inspect', side_effect=observed) as inspect, \
                patch.object(transport, 'verify_durable_intent', side_effect=durable) as verified, \
                patch.object(transport, 'verify_plaintext'), patch('builtins.print'):
            yield main, command, state, inspect, verified

    def test_stable_tag_write_and_retry_require_the_durable_verified_intent(self):
        with self.promotion(record=self.record, observed=[None], durable=ValueError('ISO intent changed')) as (main, command, state, _, verified):
            with self.assertRaisesRegex(ValueError, 'ISO intent changed'):
                main()
            verified.assert_called_once()
            self.assertEqual([item.args[0][0] for item in command.call_args_list], ['cosign'])
            state.assert_not_called()
            self.assertFalse((self.directory / 'finite-native-promoted.json').exists())

    def test_stable_promotion_rechecks_predecessor_and_retry_avoids_duplicate_write(self):
        digest = self.image.split('@')[1]
        record = {**self.record, 'publishedDigest': self.previous}
        for current in (self.previous, digest):
            with self.subTest(current=current), self.promotion(record=record,
                    observed=[{'Digest': current}, {'Digest': digest}]) as (main, command, state, _, verified):
                main()
                verified.assert_called_once()
                state.assert_called_once_with({**record, 'publishedDigest': current}, recheck_main=True)
                writes = [call.args[0] for call in command.call_args_list if call.args[0][0] == 'skopeo']
                self.assertEqual(len(writes), int(current != digest))
                if writes:
                    self.assertEqual(writes[0][-2:], ['docker://' + self.image,
                                                      'docker://ghcr.io/closure-labs/finite:finite-native'])
                self.assertFalse((self.directory / 'native-iso-publication.json').exists())

    def test_stable_promotion_never_retags_after_an_earlier_intent(self):
        digest = self.image.split('@')[1]
        record = {**self.record, 'publishedDigest': self.previous}
        with self.promotion(record=record, observed=[{'Digest': self.previous}, {'Digest': digest}],
                recovery={'status': 'absent', 'prior_intent': True}) as (main, command, state, _, _):
            with self.assertRaisesRegex(ValueError, 'previously recorded intent'):
                main()
            self.assertEqual([item.args[0][0] for item in command.call_args_list], ['cosign'])
            state.assert_not_called()

    def test_native_developer_can_only_verify_existing_evidence(self):
        for operation in ('prepare-iso', 'promote', 'record-iso', 'verify'):
            with self.subTest(operation=operation), self.promotion(
                    record=self.record, profile='finite-native-dev', operation=operation,
                    observed=[]) as (main, command, state, inspect, verified):
                if operation == 'verify':
                    main()
                    main.__globals__['prepare'].assert_called_once()
                else:
                    with patch('sys.stderr'), self.assertRaises(SystemExit) as rejected:
                        main()
                    self.assertEqual(rejected.exception.code, 2)
                    main.__globals__['prepare'].assert_not_called()
                command.assert_not_called()
                inspect.assert_not_called()
                state.assert_not_called()
                verified.assert_not_called()

    def test_stable_main_must_remain_current_through_tag_preflight(self):
        promotion = self.module['publication'].promotion_state
        record = {**self.record, 'tags': ['finite-native']}
        current = {'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': self.revision}}
        changed = {**current, 'object': {**current['object'], 'sha': 'f' * 40}}
        with patch.dict(promotion.__globals__, github=Mock(return_value=changed), release_inputs_unchanged=Mock(return_value=False)), \
                patch.object(self.module['publication'].upstream, 'inspect') as inspect:
            with self.assertRaisesRegex(ValueError, 'Main changed release inputs'):
                promotion(record, recheck_main=True)
            inspect.assert_not_called()
        with patch.dict(promotion.__globals__, github=Mock(side_effect=[current, changed])), \
                patch.object(self.module['publication'].upstream, 'inspect', return_value=None):
            with self.assertRaisesRegex(ValueError, 'changed during stable promotion preflight'):
                promotion(record, recheck_main=True)


class PredecessorImportReuse(unittest.TestCase):
    def setUp(self):
        self.module = runpy.run_path(str(ROOT / 'scripts/native-installer/predecessor-integrity.py'))
        self.digest = 'sha256:' + 'a' * 64
        self.sha = 'b' * 40
        self.lock = {'bootcSha256': 'c' * 64}
        self.cert = 'd' * 64
        common = {'schema': 1, 'ukis': [{'sha256': 'e' * 64}], 'archiveSha256': 'f' * 64, 'bootableRootDigest': 'a' * 128}
        self.proof = {**common, 'profile': 'finite-native-dev', 'image': 'ghcr.io/closure-labs/finite@' + self.digest,
                      'sourceRevision': self.sha, 'producerRun': '10', 'producerAttempt': '2',
                      'bootCertificateDerSha256': self.cert}
        self.verified = {**common, 'strictVerity': True, 'validationOnly': False, 'importer': self.lock,
                         'importerBinarySha256': self.lock['bootcSha256'], 'certificateDerSha256': self.cert}

    def read_receipt(self, proof, verified):
        import io
        import zipfile
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as zipped:
            zipped.writestr('production-input.json', json.dumps(proof))
            zipped.writestr('registry-integrity.json', json.dumps(verified))
        with zipfile.ZipFile(buffer) as zipped:
            return self.module['receipt'](zipped, self.digest, self.sha, '10', '2', self.lock, self.cert)

    def test_cached_import_requires_original_digest_attempt_and_verifier(self):
        self.assertEqual(self.read_receipt(self.proof, self.verified), self.verified)
        for change in ({'image': 'different'}, {'producerRun': '9'}, {'producerAttempt': '3'}, {'sourceRevision': 'x'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.read_receipt({**self.proof, **change}, self.verified)
        for change in ({'importer': {}}, {'strictVerity': False}, {'validationOnly': True}, {'certificateDerSha256': 'x'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.read_receipt(self.proof, {**self.verified, **change})

    def test_check_actual_predecessor_oci_bytes_before_using_cached_root(self):
        import hashlib
        import tarfile
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'predecessor.tar'
            fixture(archive)
            img = handoff.oci.Image(archive)
            manifest = img.index['manifests'][0]['digest']
            layer = img.manifest['layers'][0]
            img.close()
            self.assertEqual(self.module['bind_archive'](archive, manifest), hashlib.sha256(archive.read_bytes()).hexdigest())
            with self.assertRaisesRegex(ValueError, 'manifest differs'):
                self.module['bind_archive'](archive, 'sha256:' + '9' * 64)
            with tarfile.open(archive) as source:
                offset = source.getmember(handoff.oci.blob_name(layer)).offset_data
            with archive.open('r+b') as stream:
                stream.seek(offset)
                stream.write(b'X')
            with self.assertRaisesRegex(ValueError, 'layer differs'):
                self.module['bind_archive'](archive, manifest)


class HistoricalSignatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.publication = runpy.run_path(str(ROOT / 'scripts/bluebuild/publication.py'))

    def test_only_exact_historical_profile_and_digest_use_reviewed_keyless_identity(self):
        policy = handoff.read(ROOT / 'sources/legacy-registry-signatures.json')
        authenticate = self.publication['authenticate_predecessor']
        for profile, digest in policy['profiles'].items():
            with patch('subprocess.run') as run:
                authenticate(profile, digest, ROOT)
                command = run.call_args.args[0]
                self.assertIn(policy['certificateIdentity'], command)
                self.assertIn(policy['certificateOidcIssuer'], command)
                self.assertNotIn('--key', command)
            with patch('subprocess.run') as run:
                authenticate(profile, 'sha256:' + 'f' * 64, ROOT)
                self.assertIn('--key', run.call_args.args[0])
                self.assertNotIn('--certificate-identity', run.call_args.args[0])
        with patch('subprocess.run') as run:
            authenticate('finite-native', policy['profiles']['finite-dev'], ROOT)
            self.assertIn('--key', run.call_args.args[0])

    def test_failed_verification_has_no_fallback(self):
        import subprocess
        with patch('subprocess.run', side_effect=subprocess.CalledProcessError(1, 'cosign')) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                self.publication['authenticate_predecessor']('finite-native', 'sha256:' + 'f' * 64, ROOT)
            run.assert_called_once()


if __name__ == '__main__':
    unittest.main()
