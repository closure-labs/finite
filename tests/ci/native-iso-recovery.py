"""Recover exact protected publication evidence without replacing stable media."""
from contextlib import contextmanager
import hashlib
import io
import json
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


class NativeIsoRecovery(unittest.TestCase):
    def test_retained_receipt_binds_media_to_the_original_qualification(self):
        receipt = {**PUBLICATION, 'promotionAttempt': 2}
        self.assertEqual(worker.reconciliation.validate_publication(receipt), receipt)
        for change in ({'qualificationAttempt': 2}, {'artifactName': 'native-production-iso-finite-native-42-2'},
                       {'artifactId': 0}, {'artifactDigest': ''}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'Invalid exact Native stable ISO'):
                worker.reconciliation.validate_publication({**receipt, **change})

    def test_retained_intent_validates_transport_fields_without_staged_media(self):
        worker.validate_intent(INTENT, 2)
        for change in ({'recipient': ''}, {'ciphertextArtifactId': True}, {'ciphertextArtifactDigest': 'missing'},
                       {'producerRun': True}, {'artifactName': 'other'}, {'installationSha256': 'partial'},
                       {'promotionAttempt': 3}, {'sourceRevision': 'main'}, {'previousDigest': 'unknown'},
                       {'qualificationAttempt': 2}, {'extra': 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                worker.validate_intent({**INTENT, **change}, 2)
        for missing in ('recipient', 'ciphertextArtifactId', 'ciphertextArtifactDigest'):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                worker.validate_intent({key: value for key, value in INTENT.items() if key != missing}, 2)
        with self.assertRaisesRegex(ValueError, 'bounded producer'):
            worker.validate_intent(INTENT, worker.MAX_ATTEMPTS + 1)


@contextmanager
def archive(content):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as zipped:
        for name, data in content.items():
            zipped.writestr(name, data)
    stream.seek(0)
    yield stream


class ArchiveBytes(unittest.TestCase):
    def test_original_intent_archive_must_contain_only_the_historical_record(self):
        exact = {'native-iso-intent.json': json.dumps(INTENT).encode()}
        with patch.object(worker.archive_read, 'single_archive_reader', return_value=archive(exact)):
            self.assertEqual(worker.load_intent(ARTIFACT), INTENT)
        for invalid in ({'unrelated.json': b'{}'}, {**exact, 'extra.json': b'{}'}):
            with (self.subTest(names=list(invalid)),
                  patch.object(worker.archive_read, 'single_archive_reader', return_value=archive(invalid)),
                  self.assertRaises(ValueError)):
                worker.load_intent(ARTIFACT)

    def test_exact_archive_inventory_installation_and_iso(self):
        checksums = (f'{INTENT["isoSha256"]}  {worker.ISO}\n'
                     f'{INTENT["installationSha256"]}  {worker.INSTALLATION}\n').encode()
        exact = {worker.ISO: ISO_BYTES, worker.INSTALLATION: INSTALLATION_BYTES, worker.CHECKSUMS: checksums}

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
