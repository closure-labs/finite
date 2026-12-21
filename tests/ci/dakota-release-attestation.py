"""Exercise the trust boundary around a Finite GNOME publication receipt."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import dakota_native_origin as origin
import dakota_release_attestation as attestation
import dakota_release_candidate as candidate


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
        reader = Mock()
        reader.api.return_value = {'enabled': False}
        with self.assertRaisesRegex(ValueError, 'immutability must be enabled'):
            attestation.require_immutable_releases(reader)
        reader.api.return_value = {'enabled': True}
        attestation.require_immutable_releases(reader)
        reader.api.assert_called_with('immutable-releases')

    def test_final_read_permissions_are_scoped_to_policy_and_producer_metadata(self):
        workflow = yaml.safe_load((candidate.ROOT / attestation.WORKFLOW).read_text())
        steps = workflow['jobs']['publish']['steps']
        policy, = [s for s in steps if s.get('id') == 'policy-token']
        self.assertEqual(policy['uses'], '$/.github/actions/review-app-token')
        self.assertEqual(yaml.safe_load(policy['with']['permissions']),
                         {k: 'read' for k in ('actions', 'administration', 'checks', 'contents', 'pull-requests')})
        publish, = [s for s in steps if s.get('id') == 'published']
        self.assertEqual(publish['env']['FINITE_DAKOTA_SETTINGS_TOKEN'], '${{ steps.policy-token.outputs.token }}')
        for name in ('qualification_run', 'qualification_attempt', 'qualification_pr'):
            self.assertEqual(publish['env'][name.upper()], '${{ inputs.' + name + ' }}')


class DraftRecheckTests(unittest.TestCase):
    def setUp(self):
        self.publication = {**PUBLICATION, 'schema': 2, 'assets': PUBLICATION['assets'][:-1]}
        self.revision = PUBLICATION['publisherRevision']
        self.ids = (48583721178, 1, 639)
        self.enterContext(patch.dict(os.environ, GH_TOKEN='write-token', GITHUB_TOKEN='other-token',
                                     ACTIONS_ID_TOKEN_REQUEST_TOKEN='oidc', DOCKER_CONFIG='/private',
                                     QUALIFICATION_RUN='48583721178', QUALIFICATION_ATTEMPT='1', QUALIFICATION_PR='639'))
        self.pin = {'nativeImage': origin.IMAGE, 'release': PUBLICATION['baseRelease'],
                    'digest': 'sha256:' + 'f' * 64, 'nativeDigest': PUBLICATION['baseManifest'],
                    'update': {'nativeDigest': PUBLICATION['updateManifest']}}
        self.verify = self.enterContext(patch.object(candidate, 'verify_producer'))
        self.verify.return_value = (
            Mock(revision=PUBLICATION['sourceRevision'], merge=PUBLICATION['qualificationMerge']),
            {'dakota.json': self.pin}, None,
            {'id': PUBLICATION['pilotArtifactId'], 'digest': PUBLICATION['pilotArtifactDigest']},
            {'id': PUBLICATION['evidenceArtifactId'], 'digest': PUBLICATION['evidenceArtifactDigest']},
            {'size_in_bytes': PUBLICATION['isoSize'], 'digest': 'sha256:' + PUBLICATION['isoSha256']})
        self.origin = self.enterContext(patch.object(origin, 'verify_origin'))
        self.get = self.enterContext(patch.object(attestation, 'get_json'))
        self.tip = {'name': 'main', 'protected': True, 'commit': {'sha': 'd' * 40}}
        self.get.side_effect = [self.tip, {'enabled': True}, self.tip]

    def test_publish_entry_point_checks_the_verified_receipt_and_keeps_policy_token_out_of_the_writer(self):
        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, GITHUB_ACTIONS='true', GITHUB_REPOSITORY=attestation.REPOSITORY,
                         GITHUB_REF='refs/heads/main', GITHUB_REF_PROTECTED='true', GITHUB_SHA=self.revision,
                         GITHUB_WORKFLOW_REF=f'{attestation.REPOSITORY}/{attestation.WORKFLOW}@refs/heads/main',
                         GITHUB_EVENT_NAME='workflow_dispatch', FINITE_DAKOTA_SETTINGS_TOKEN='read-token',
                         GITHUB_OUTPUT=str(Path(directory) / 'output')),
              patch.object(sys, 'argv', ['publisher', 'publish', '--receipt', 'receipt.json']),
              patch.object(attestation.subprocess, 'check_output', return_value=self.revision),
              patch.object(attestation, 'verified_receipt', return_value=self.publication) as verify,
              patch.object(attestation, 'finalize') as finalize):
            def expose(writer, payload, *, recheck):
                self.assertIs(payload, self.publication)
                self.assertNotIn('FINITE_DAKOTA_SETTINGS_TOKEN', writer.environment)
                self.assertEqual(writer.environment['GH_TOKEN'], 'write-token')
                recheck(payload)

            finalize.side_effect = expose
            with patch.dict(os.environ, GITHUB_REF_PROTECTED='false'):
                with self.assertRaisesRegex(ValueError, 'protected main'):
                    attestation.main()
                verify.assert_not_called()
            self.origin.side_effect = ValueError('missing signed origin')
            with self.assertRaisesRegex(ValueError, 'missing signed origin'):
                attestation.main()
            verify.assert_called_once_with(Path('receipt.json'))
            self.assertEqual(self.verify.call_args.args[0].env['GH_TOKEN'], 'read-token')
            self.assertFalse((Path(directory) / 'output').exists())

    def test_current_origin_and_exact_producer_use_separate_read_only_environments(self):
        attestation.recheck_draft(self.publication, self.revision, 'read-token')
        reader = self.verify.call_args.args[0]
        self.verify.assert_called_once_with(reader, *self.ids, self.revision)
        self.assertEqual(reader.env['GH_TOKEN'], 'read-token')
        self.assertLessEqual(set(reader.env), {'GH_TOKEN', 'HOME', 'PATH', 'SSL_CERT_FILE', 'NIX_SSL_CERT_FILE'})
        self.assertEqual([c.args[0].split('finite/')[1] for c in self.get.call_args_list],
                         ['branches/main', 'immutable-releases', 'branches/main'])
        self.assertTrue(all(c.kwargs['environment'] == reader.env for c in self.get.call_args_list))
        pin, ids, env = self.origin.call_args.args
        self.assertEqual((pin, ids), (self.pin, self.ids))
        self.assertFalse(set(env) & {'GH_TOKEN', 'GITHUB_TOKEN', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN'})
        self.assertNotEqual(env['DOCKER_CONFIG'], '/private')
        self.assertNotEqual(env['HOME'], reader.env['HOME'])

    def test_missing_reader_or_reused_writer_fails_before_remote_access(self):
        for token in (None, '', 'write-token'):
            with self.assertRaisesRegex(ValueError, 'read-only release policy token'):
                attestation.recheck_draft(self.publication, self.revision, token)
        self.get.assert_not_called()
        self.verify.assert_not_called()

    def test_unrelated_dispatch_and_changed_qualification_or_assets_block_publication(self):
        for key in ('producerRun', 'producerAttempt', 'qualificationPr', 'publisherRevision', 'sourceRevision',
                    'qualificationMerge', 'baseManifest', 'updateManifest', 'baseRelease', 'pilotArtifactId',
                    'pilotArtifactDigest', 'evidenceArtifactId', 'evidenceArtifactDigest', 'isoSize', 'isoSha256'):
            self.get.side_effect = [self.tip]
            different = self.publication[key]
            different = different + 1 if isinstance(different, int) else 'f' + different[1:]
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'Attested Dakota draft differs'):
                attestation.recheck_draft({**self.publication, key: different}, self.revision, 'read-token')
        self.origin.assert_not_called()

    def test_stale_approval_alias_or_main_fails_closed(self):
        self.verify.side_effect = ValueError('stale approval')
        with self.assertRaisesRegex(ValueError, 'stale approval'):
            attestation.recheck_draft(self.publication, self.revision, 'read-token')
        self.origin.assert_not_called()
        self.verify.side_effect = None
        self.get.side_effect = [self.tip]
        self.origin.side_effect = ValueError('wrong alias or signature')
        with self.assertRaisesRegex(ValueError, 'wrong alias or signature'):
            attestation.recheck_draft(self.publication, self.revision, 'read-token')
        self.origin.side_effect = None
        for tip in ({**self.tip, 'protected': False}, {**self.tip, 'commit': {'sha': 'e' * 40}}):
            self.get.side_effect = [self.tip, {'enabled': True}, tip]
            with self.assertRaisesRegex(ValueError, 'main'):
                attestation.recheck_draft(self.publication, self.revision, 'read-token')


if __name__ == '__main__':
    unittest.main()
