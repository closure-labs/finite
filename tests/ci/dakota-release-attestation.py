"""Exercise the trust boundary around a Finite GNOME publication receipt."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import dakota_release_attestation as attestation


TAG = 'finite-gnome-pilot-48583721178-1'
QUALIFICATION_SHA = 'b' * 64
PUBLICATION = {
    'schema': 1, 'kind': 'dakota-pilot-publication', 'tag': TAG, 'releaseId': 42,
    'producerRun': 48583721178, 'producerAttempt': 1, 'qualificationPr': 639,
    'sourceRevision': '1' * 40, 'qualificationMerge': '2' * 40,
    'isoSize': 20, 'isoSha256': '3' * 64, 'qualificationSha256': QUALIFICATION_SHA,
    'baseRelease': 'stable-20261208', 'baseManifest': 'sha256:' + '4' * 64,
    'updateManifest': 'sha256:' + '5' * 64,
    'pilotArtifactId': 16432355173, 'pilotArtifactDigest': 'sha256:' + '6' * 64,
    'evidenceArtifactId': 16430706766, 'evidenceArtifactDigest': 'sha256:' + '7' * 64,
    'publisherRun': 44, 'publisherAttempt': 1, 'publisherRevision': 'a' * 40,
    'assets': [{'name': name, 'id': index, 'size': 20, 'sha256': digest}
               for index, (name, digest) in enumerate([
                   ('SHA256SUMS', '8' * 64), ('dakota-iso-qualification.json', QUALIFICATION_SHA),
                   ('finite-gnome-dakota.iso.part00', '3' * 64),
                   ('iso-integrity.json', '9' * 64), ('nix-provisioning.tar.gz', 'a' * 64),
               ], start=1)],
}


class DakotaReleaseAttestationTests(unittest.TestCase):
    def test_embedded_payload_receipt_still_requires_protected_attestation(self):
        current = {**PUBLICATION, 'schema': 2, 'assets': PUBLICATION['assets'][:-1]}
        with tempfile.TemporaryDirectory() as directory, patch.object(attestation.subprocess, 'run') as run:
            path = Path(directory) / attestation.PUBLICATION_ASSET
            path.write_bytes(attestation.publication_bytes(current))
            run.return_value.returncode = 0
            self.assertEqual(attestation.verified_receipt(path), current)
            run.return_value.returncode = 1
            with self.assertRaisesRegex(ValueError, 'lacks verified protected-main provenance'):
                attestation.verified_receipt(path)

    def test_only_canonical_bytes_with_the_protected_hosted_signer_are_accepted(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(attestation.subprocess, 'run') as run:
            path = Path(directory) / attestation.PUBLICATION_ASSET
            path.write_bytes(attestation.publication_bytes(PUBLICATION))
            run.return_value.returncode = 0
            self.assertEqual(attestation.verified_receipt(path), PUBLICATION)
            command = run.call_args.args[0]
            self.assertIn('closure-labs/finite/.github/workflows/dakota-iso-reconciliation.yml', command)
            self.assertIn('refs/heads/main', command)
            self.assertIn(PUBLICATION['publisherRevision'], command)
            self.assertIn('--deny-self-hosted-runners', command)
            self.assertIn('https://slsa.dev/provenance/v1', command)
            run.return_value.returncode = 1
            with self.assertRaisesRegex(ValueError, 'lacks verified protected-main provenance'):
                attestation.verified_receipt(path)
            run.reset_mock()
            path.write_bytes(path.read_bytes().rstrip())
            with self.assertRaisesRegex(ValueError, 'canonical bytes'):
                attestation.verified_receipt(path)
            run.assert_not_called()

    def test_release_marker_is_bound_to_live_numeric_release_and_asset_bytes(self):
        raw = attestation.publication_bytes(PUBLICATION)
        client = Mock(environment={})
        client.api.return_value = {'id': 42, 'assets': [{
            'name': attestation.PUBLICATION_ASSET, 'id': 23, 'size': len(raw),
            'digest': 'sha256:' + hashlib.sha256(raw).hexdigest(),
        }]}

        def download(*_, stdout, **_options):
            stdout.write(raw)
            return Mock(returncode=0)

        with (patch.object(attestation.subprocess, 'run', side_effect=download),
              patch.object(attestation, 'verified_receipt', return_value=PUBLICATION) as verify,
              patch.object(attestation, 'live_publication') as live):
            self.assertEqual(attestation.read_attested_publication(client, TAG), PUBLICATION)
            live.assert_called_once_with(client, PUBLICATION)
            verify.reset_mock()
            live.reset_mock()
            client.api.return_value['assets'][0]['digest'] = 'sha256:' + '0' * 64
            with self.assertRaisesRegex(ValueError, 'differs from its GitHub asset'):
                attestation.read_attested_publication(client, TAG)
            verify.assert_not_called()
            live.assert_not_called()

    def test_unrelated_release_tags_cannot_be_read(self):
        client = Mock()
        with self.assertRaisesRegex(ValueError, 'exact Finite GNOME pilot tag'):
            attestation.read_attested_publication(client, 'finite-0.8.6-dev')
        client.api.assert_not_called()

    def test_finalization_requires_a_read_only_check_that_immutability_is_enabled(self):
        with patch.object(attestation, 'GitHubClient') as github:
            with self.assertRaisesRegex(ValueError, 'read-only release policy token'):
                attestation.require_immutable_releases(None)
            github.assert_not_called()
            github.return_value.api.return_value = {'enabled': False}
            with self.assertRaisesRegex(ValueError, 'immutability must be enabled'):
                attestation.require_immutable_releases('policy-token')
            github.return_value.api.return_value = {'enabled': True}
            attestation.require_immutable_releases('policy-token')
            github.assert_called_with(attestation.REPOSITORY, token='policy-token')
            github.return_value.api.assert_called_with('immutable-releases')


if __name__ == '__main__':
    unittest.main()
