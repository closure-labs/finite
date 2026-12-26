"""Decision records must identify an exact Native Stable publication."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
from native_iso_reconciliation import validate_publication


PAYLOAD = {
    'schema': 1, 'profile': 'finite-native', 'image': 'ghcr.io/closure-labs/finite@sha256:' + 'e' * 64,
    'sourceRevision': 'a' * 40, 'producerRun': 42, 'qualificationAttempt': 1, 'promotionAttempt': 2,
    'isoSha256': 'f' * 64, 'artifactId': 17, 'artifactName': 'native-production-iso-finite-native-42-1',
    'artifactDigest': 'sha256:' + '0' * 64,
}


class NativeIsoPublication(unittest.TestCase):
    def test_exact_receipt(self):
        self.assertEqual(validate_publication(PAYLOAD), PAYLOAD)
        same_attempt = {**PAYLOAD, 'promotionAttempt': 1}
        self.assertEqual(validate_publication(same_attempt), same_attempt)

    def test_reject_incomplete_or_augmented_records(self):
        for key in PAYLOAD:
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_publication({k: v for k, v in PAYLOAD.items() if k != key})
        with self.assertRaises(ValueError):
            validate_publication({**PAYLOAD, 'extra': 'field'})

    def test_reject_invalid_publication_identity(self):
        for changed in (
            {'schema': True}, {'artifactId': True}, {'producerRun': 0}, {'promotionAttempt': 0},
            {'qualificationAttempt': 3, 'artifactName': 'native-production-iso-finite-native-42-3'},
            {'sourceRevision': 'main'}, {'profile': 'finite-native-dev'},
            {'artifactName': 'native-production-iso-finite-native-42-2'},
            {'image': 'ghcr.io/closure-labs/finite:finite-native'},
            {'image': 'ghcr.io/other/finite@sha256:' + 'e' * 64},
            {'isoSha256': 'f' * 63}, {'artifactDigest': '0' * 64},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                validate_publication({**PAYLOAD, **changed})


if __name__ == '__main__':
    unittest.main()
