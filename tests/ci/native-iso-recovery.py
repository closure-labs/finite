"""Recover exact protected publication evidence without replacing stable media."""
from contextlib import contextmanager
import hashlib
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zipfile


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import native_iso_recovery as worker


ISO_BYTES = b'qualified-media-image'
INSTALLATION_BYTES = b'{"validationOnly":false}\n'
REPOSITORY = worker.REPOSITORY
PRODUCER = 42
SOURCE = 'a' * 40
REPOSITORY_ID = worker.transport.REPOSITORY_ID
ARTIFACT = {
    'id': 17, 'name': 'native-production-iso-finite-native-42-1', 'digest': 'sha256:' + '0' * 64,
    'size_in_bytes': 9000, 'expired': False, 'created_at': '2026-12-07T12:01:01Z',
    'workflow_run': {'id': PRODUCER, 'repository_id': REPOSITORY_ID, 'head_repository_id': REPOSITORY_ID,
                     'head_branch': 'main', 'head_sha': SOURCE},
}
INTENT = {
    'schema': 1, 'kind': 'native-stable-iso-intent', 'profile': 'finite-native',
    'image': 'ghcr.io/' + REPOSITORY + '@sha256:' + 'e' * 64, 'sourceRevision': SOURCE,
    'producerRun': PRODUCER, 'qualificationAttempt': 1, 'promotionAttempt': 2,
    'isoSha256': hashlib.sha256(ISO_BYTES).hexdigest(),
    'installationSha256': hashlib.sha256(INSTALLATION_BYTES).hexdigest(),
    'artifactName': ARTIFACT['name'], 'ciphertextArtifactId': 16,
    'ciphertextArtifactDigest': 'sha256:' + 'c' * 64, 'previousDigest': 'sha256:' + 'b' * 64,
    'recipient': 'age1' + 'q' * 58,
}
PUBLICATION = {key: INTENT[key] for key in worker.IDENTITY_FIELDS} | {
    'schema': 1, 'promotionAttempt': 1, 'artifactId': ARTIFACT['id'], 'artifactDigest': ARTIFACT['digest'],
}
INTENT_ARTIFACT = {**ARTIFACT, 'id': 18, 'name': 'native-stable-iso-intent-42-1',
                   'created_at': '2026-12-07T12:00:01Z'}
REPO = {'id': REPOSITORY_ID, 'full_name': REPOSITORY}
RUN = {'id': PRODUCER, 'path': worker.RUN_PATH, 'head_branch': 'main', 'head_sha': SOURCE,
       'repository': REPO, 'head_repository': REPO, 'event': 'workflow_dispatch', 'status': 'completed'}
JOB = {'name': worker.reconciliation.PUBLISH_JOB, 'run_id': PRODUCER, 'head_sha': SOURCE, 'status': 'completed'}
STEPS = [{
    'name': name, 'status': 'completed', 'conclusion': 'success',
    'started_at': f'2026-12-07T12:0{minute}:00Z', 'completed_at': f'2026-12-07T12:0{minute}:02Z',
} for minute, name in enumerate((worker.INTENT_STEP, worker.UPLOAD_STEP))]


class NativeIsoRecovery(unittest.TestCase):
    def setUp(self):
        self.media = []
        self.live_media = ARTIFACT
        self.intent_artifacts = []
        self.steps = STEPS
        self.run = RUN
        for attribute, target, name, options in (
            ('publication', worker.reconciliation, 'publication_for', {'return_value': None}),
            ('collection', worker.reconciliation.decisions, 'collection', {'side_effect': self.get_collection}),
            ('api', worker.reconciliation.decisions, 'api', {'side_effect': self.get_run}),
            ('live', worker, 'GitHubClient', {}),
            ('archive', worker, 'verify_archive', {}),
            ('intent_archive', worker, 'load_intent', {'return_value': {**INTENT, 'promotionAttempt': 1}}),
        ):
            mock = patch.object(target, name, **options)
            value = mock.start()
            self.addCleanup(mock.stop)
            setattr(self, attribute, value)
        self.live.return_value.api.side_effect = lambda *args, **kwargs: self.live_media

    def get_run(self, endpoint):
        return {**self.run, 'run_attempt': int(endpoint.rsplit('/', 1)[1])}

    def get_collection(self, endpoint, key):
        if key == 'jobs':
            return [{**JOB, 'run_attempt': int(endpoint.split('/')[-2]), 'steps': self.steps}]
        if endpoint.endswith('?name=' + INTENT_ARTIFACT['name']):
            return self.intent_artifacts
        if endpoint.endswith('?name=' + ARTIFACT['name']):
            return self.media
        self.assertIn('artifacts?name=native-stable-iso-intent-42-', endpoint)
        return []

    def find(self, *, qualified=INTENT, current_attempt=2):
        return worker.find_official(qualified, current_attempt=current_attempt)

    def test_retained_receipt_binds_media_to_the_original_qualification(self):
        receipt = {**PUBLICATION, 'promotionAttempt': 2}
        self.assertEqual(worker.reconciliation.validate_publication(receipt), receipt)
        for change in ({'qualificationAttempt': 2}, {'artifactName': 'native-production-iso-finite-native-42-2'},
                       {'artifactId': 0}, {'artifactDigest': ''}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'Invalid exact Native stable ISO'):
                worker.reconciliation.validate_publication({**receipt, **change})

    def test_retained_ciphertext_requires_the_original_qualification_upload(self):
        transport = worker.transport
        name = transport.ciphertext_name(PRODUCER, INTENT['qualificationAttempt'])
        artifact = {**ARTIFACT, 'name': name, 'id': INTENT['ciphertextArtifactId'],
                    'digest': INTENT['ciphertextArtifactDigest']}
        with (patch.object(transport, 'artifact_metadata', return_value=artifact) as metadata,
              patch.object(transport, 'step_uploaded', return_value=True) as uploaded):
            self.assertEqual(transport.stage_artifact(INTENT), artifact)
            uploaded.assert_called_once_with(artifact, INTENT, INTENT['qualificationAttempt'],
                                             transport.VM_JOB, transport.STAGING_STEP)
            uploaded.return_value = False
            with self.assertRaisesRegex(ValueError, 'exact qualification upload'):
                transport.stage_artifact(INTENT)
            uploaded.return_value = True
            metadata.return_value = {**artifact, 'name': transport.ciphertext_name(PRODUCER, INTENT['promotionAttempt'])}
            with self.assertRaisesRegex(ValueError, 'exact qualification upload'):
                transport.stage_artifact(INTENT)

    def test_initial_attempt_has_no_outcome_and_no_archive_read(self):
        self.assertEqual(self.find(qualified={**INTENT, 'promotionAttempt': 1}, current_attempt=1),
                         {'status': 'absent', 'prior_intent': False})
        self.publication.assert_not_called()
        self.archive.assert_not_called()

    def test_final_record_is_terminal_without_reading_the_original_iso(self):
        self.publication.return_value = (PUBLICATION, RUN)
        self.assertEqual(self.find(), {'status': 'recorded', 'publication': PUBLICATION, 'prior_intent': True})
        self.collection.assert_not_called()
        self.archive.assert_not_called()

    def test_mismatched_final_record_stops_recovery(self):
        self.publication.return_value = ({**PUBLICATION, 'isoSha256': '9' * 64}, RUN)
        with self.assertRaisesRegex(ValueError, 'Prior.*publication differs'):
            self.find()
        self.collection.assert_not_called()

    def test_interrupted_final_receipt_requires_verified_official_archive_on_retry(self):
        self.publication.return_value = worker.reconciliation.InterruptedReceipt(PUBLICATION)
        with patch.object(worker.reconciliation, 'recover_original_upload',
                          return_value=(PUBLICATION, RUN, ARTIFACT)) as recover:
            self.assertEqual(self.find(), {'status': 'uploaded', 'artifact': ARTIFACT,
                                           'artifactAttempt': 1, 'prior_intent': True})
            recover.assert_called_once_with(42, 1, interrupted=PUBLICATION, expected_intent=INTENT)
            recover.return_value = None
            self.assertEqual(self.find(), {'status': 'unavailable', 'prior_intent': True})

    def test_conflicting_interrupted_and_terminal_receipts_stop_retry(self):
        self.publication.side_effect = [worker.reconciliation.InterruptedReceipt(PUBLICATION),
                                        ({**PUBLICATION, 'artifactId': 89}, RUN)]
        with self.assertRaisesRegex(ValueError, 'Conflicting prior Native stable ISO publications'):
            self.find(qualified={**INTENT, 'promotionAttempt': 3}, current_attempt=3)
        self.collection.assert_not_called()

    def test_authenticates_prior_intent_provenance_before_marking_it_established(self):
        self.intent_artifacts = [INTENT_ARTIFACT]
        self.steps = STEPS[:1]
        self.assertEqual(self.find(), {'status': 'absent', 'prior_intent': True})
        self.intent_archive.assert_called_once_with(INTENT_ARTIFACT)
        self.intent_archive.return_value = {**INTENT, 'promotionAttempt': 1, 'recipient': 'age1' + 'p' * 58}
        with self.assertRaisesRegex(ValueError, 'intent conflicts'):
            self.find()

    def test_matches_one_prior_successful_or_interrupted_upload_then_hashes_bytes(self):
        self.media = [ARTIFACT]
        for result in ('success', 'failure', 'cancelled'):
            with self.subTest(result=result):
                self.archive.reset_mock()
                self.steps = [STEPS[0], {**STEPS[1], 'conclusion': result}]
                interrupted = result != 'success'
                self.intent_artifacts = [INTENT_ARTIFACT] if interrupted else []
                self.assertEqual(self.find(), {'status': 'uploaded', 'artifact': ARTIFACT,
                                               'artifactAttempt': 1, 'prior_intent': interrupted})
                self.archive.assert_called_once_with(ARTIFACT, INTENT)

    def test_interrupted_upload_requires_intent_from_the_same_attempt(self):
        self.media = [ARTIFACT]
        self.steps = [STEPS[0], {**STEPS[1], 'conclusion': 'failure'}]
        with self.assertRaisesRegex(ValueError, 'not bound to one original upload window'):
            self.find()
        self.archive.assert_not_called()

    def test_expired_or_deleted_upload_is_terminal(self):
        self.assertEqual(self.find(), {'status': 'unavailable', 'prior_intent': False})
        self.live_media = {**ARTIFACT, 'expired': True}
        self.media = [self.live_media]
        self.assertEqual(self.find(), {'status': 'unavailable', 'prior_intent': False})
        self.archive.assert_not_called()

    def test_absent_after_an_interrupted_upload_cannot_be_republished(self):
        self.intent_artifacts = [INTENT_ARTIFACT]
        for result in ('failure', 'cancelled'):
            with self.subTest(result=result):
                self.steps = [STEPS[0], {**STEPS[1], 'conclusion': result}]
                self.assertEqual(self.find(), {'status': 'unavailable', 'prior_intent': True})
        self.archive.assert_not_called()

    def test_bad_origin_or_wrong_time_never_reads_the_archive(self):
        for change in ({'created_at': '2026-12-07T12:02:00Z'},
                       {'workflow_run': {**ARTIFACT['workflow_run'], 'head_sha': '9' * 40}}):
            with self.subTest(change=change):
                self.live_media = {**ARTIFACT, **change}
                self.media = [self.live_media]
                with self.assertRaisesRegex(ValueError, 'not bound to one original upload window'):
                    self.find()
        self.archive.assert_not_called()

    def test_duplicate_or_changed_artifact_does_not_recover(self):
        self.media = [ARTIFACT, {**ARTIFACT, 'id': 19}]
        with self.assertRaisesRegex(ValueError, 'Ambiguous existing'):
            self.find()
        self.media = [ARTIFACT]
        self.live.return_value.api.side_effect = [ARTIFACT, None]
        with self.assertRaisesRegex(ValueError, 'changed during archive verification'):
            self.find()

    def test_invalid_and_unbounded_intents_read_no_github_state(self):
        for changed in ({'producerRun': True}, {'artifactName': 'other'}, {'installationSha256': 'partial'},
                        {'promotionAttempt': 3}, {'sourceRevision': 'main'}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.find(qualified={**INTENT, **changed})
        with self.assertRaisesRegex(ValueError, 'bounded producer'):
            self.find(current_attempt=worker.MAX_ATTEMPTS + 1)
        self.publication.assert_not_called()
        self.collection.assert_not_called()


class ArchiveBytes(unittest.TestCase):
    def test_exact_archive_inventory_installation_and_iso(self):
        checksums = (f'{INTENT["isoSha256"]}  {worker.ISO}\n'
                     f'{INTENT["installationSha256"]}  {worker.INSTALLATION}\n').encode()
        exact = {worker.ISO: ISO_BYTES, worker.INSTALLATION: INSTALLATION_BYTES, worker.CHECKSUMS: checksums}

        @contextmanager
        def archive(content):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w') as zipped:
                for name, data in content.items():
                    zipped.writestr(name, data)
            stream.seek(0)
            yield stream

        for changed, error in (({}, None), ({worker.ISO: b'other'}, 'ISO bytes'),
                               ({worker.INSTALLATION: b'{}'}, 'installation metadata'),
                               ({worker.CHECKSUMS: b'bad'}, 'checksums'),
                               ({'unrelated.txt': b'x'}, 'Unsafe Actions ZIP member')):
            with (self.subTest(changed=changed),
                  patch.object(worker.archive_read, 'single_archive_reader',
                               side_effect=lambda *args, **kwargs: archive({**exact, **changed}))):
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        worker.verify_archive(ARTIFACT, INTENT)
                else:
                    worker.verify_archive(ARTIFACT, INTENT)


if __name__ == '__main__':
    unittest.main()
