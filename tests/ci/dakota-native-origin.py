"""Exercise native image promotion using synthetic registry responses only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import dakota_native_origin as origin

IDS = 720, 2, 37
REVISION = 'b' * 40
RAW = b'{"schemaVersion":2}'
DIGEST = 'sha256:' + hashlib.sha256(RAW).hexdigest()
PIN = {'digest': 'sha256:' + 'a' * 64, 'nativeDigest': DIGEST, 'nativeImage': origin.IMAGE}
DISPATCH = {
    'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
    'GITHUB_REF': 'refs/heads/main', 'GITHUB_REF_PROTECTED': 'true',
    'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_WORKFLOW_REF': origin.WORKFLOW,
    'GITHUB_SHA': REVISION, 'GITHUB_ACTOR': 'tester', 'GH_TOKEN': 'fixture',
    'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'fixture', 'ACTIONS_ID_TOKEN_REQUEST_URL': 'fixture',
}


class NativeOriginTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, DISPATCH))
        self.public = origin.isolated_environment(self.work / 'public')
        self.client = Mock()
        self.commands = []
        self.signed = False
        self.manifest = RAW
        self.authenticated = False
        self.producer = self.enterContext(patch.object(origin.qualification, 'verify_producer',
                                                       return_value=(object(), {'dakota.json': PIN})))
        self.enterContext(patch.object(origin.native_layer, 'build',
                                       side_effect=lambda _vendor, dest, *_: dest.touch()))
        self.enterContext(patch.object(origin.vendor_oci, 'extract_layout', return_value='oci:layout:candidate'))
        self.archive = self.enterContext(patch.object(origin.native_layer, 'verify', return_value=DIGEST))
        self.enterContext(patch.object(origin.subprocess, 'run', side_effect=self.registry))

    def registry(self, command, **options):
        self.commands.append(command)
        env = options['env']
        kind = command[:2]
        self.assertNotIn('GH_TOKEN', env)
        self.assertNotIn('fixture', command)
        self.assertEqual('ACTIONS_ID_TOKEN_REQUEST_TOKEN' in env, kind == ['cosign', 'sign'])
        self.assertEqual(options.get('input') is not None, kind == ['skopeo', 'login'])
        if kind == ['bash', 'scripts/dakota/upstream.sh']:
            self.assertEqual(command[2:4], ['base', '--archive'])
            Path(command[-1]).touch()
        elif kind == ['skopeo', 'login']:
            self.assertIn('--password-stdin', command)
            self.assertEqual(command[-1], 'ghcr.io')
            self.assertEqual(options['input'], b'fixture')
            self.authenticated = True
        elif kind == ['skopeo', 'copy']:
            self.assertTrue(self.authenticated)
            self.assertIn('--preserve-digests', command)
            if command[-1].endswith(':stable'):
                self.assertEqual(command[-2], 'docker://' + origin.IMAGE + '@' + DIGEST)
                self.assertTrue(self.signed)
                self.assertEqual(self.producer.call_count, 2)
            else:
                self.assertEqual(command[-2], 'oci:layout:candidate')
                self.assertFalse((self.work / 'vendor.tar').exists())
                self.assertFalse((self.work / 'native.tar').exists())
        elif kind == ['skopeo', 'inspect']:
            self.assertEqual(env, self.public)
            self.assertIn('--no-creds', command)
            self.assertIn('--raw', command)
            return Mock(returncode=0, stdout=self.manifest)
        elif command[0] == 'cosign':
            self.assertIn('qualification=720/2/37', command)
            self.assertIn('vendor=' + PIN['digest'], command)
            self.assertEqual(command[-1], origin.IMAGE + '@' + DIGEST)
            if command[1] == 'verify':
                self.assertEqual(env, self.public)
                self.assertIn('https://github.com/closure-labs/finite/.github/workflows/dakota-native-origin.yml@refs/heads/main', command)
                self.assertIn('https://token.actions.githubusercontent.com', command)
                return Mock(returncode=0 if self.signed else 1)
            self.assertEqual(command[1], 'sign')
            self.assertTrue(self.authenticated)
            self.signed = True
        else:
            self.fail('Unexpected external command')
        return Mock(returncode=0)

    def promote(self):
        origin.promote(self.client, IDS, REVISION, PIN, self.work, self.public)

    def stable_writes(self):
        return [c for c in self.commands if c[:2] == ['skopeo', 'copy'] and c[-1].endswith(':stable')]

    def test_protected_identity(self):
        with patch.object(origin.subprocess, 'check_output', return_value=REVISION) as check:
            self.assertEqual(origin.protected_revision(), REVISION)
            for key in ('GITHUB_ACTIONS', 'GITHUB_REPOSITORY', 'GITHUB_EVENT_NAME', 'GITHUB_REF',
                        'GITHUB_REF_PROTECTED', 'GITHUB_WORKFLOW_REF', 'GITHUB_SHA'):
                with self.subTest(key=key), patch.dict(os.environ, {key: 'unexpected'}), self.assertRaises(ValueError):
                    origin.protected_revision()
            check.return_value = 'c' * 40
            with self.assertRaises(ValueError):
                origin.protected_revision()

    def test_input_boundaries(self):
        self.assertEqual(origin.positive('37'), 37)
        for bad in ('-1', '0', '01', '1.2', '2\n', '3;echo', '3' * 21):
            with self.assertRaises(argparse.ArgumentTypeError):
                origin.positive(bad)
        origin.check_pin(PIN)
        for key, value in (('nativeImage', 'ghcr.io/elsewhere/other'), ('nativeDigest', 'stable'),
                           ('nativeDigest', PIN['digest']), ('digest', None)):
            with self.assertRaises(ValueError):
                origin.check_pin({**PIN, key: value})

    def test_qualify_reuses_the_full_release_candidate_gate(self):
        args = ['origin', 'qualify', '--run', '720', '--attempt', '2', '--pr', '37']
        with (patch.object(sys, 'argv', args), patch.object(origin.subprocess, 'check_output', return_value=REVISION),
              patch.object(origin.qualification, 'stage') as stage):
            current = json.loads((origin.ROOT / 'sources/dakota.json').read_bytes())
            stage.return_value = {'baseManifest': current['nativeDigest']}
            origin.main()
            self.assertEqual(stage.call_args.args[1:5], (*IDS, REVISION))
            stage.return_value = {'baseManifest': current['digest']}
            with self.assertRaises(ValueError):
                origin.main()
        self.assertFalse(self.commands)

    def test_success_does_not_use_credentials_for_public_verification(self):
        self.promote()
        self.assertEqual(len(self.stable_writes()), 1)
        self.assertEqual(self.commands[-2][-1], 'docker://' + origin.IMAGE + ':stable')
        self.assertEqual(self.commands[-1][:2], ['cosign', 'verify'])

    def test_retry_reuses_a_verified_signature(self):
        self.signed = True
        self.promote()
        self.assertFalse(any(c[:2] == ['cosign', 'sign'] for c in self.commands))

    def test_rejected_qualification_stops_before_any_registry_request(self):
        self.producer.side_effect = ValueError('qualification mismatch')
        with self.assertRaises(ValueError):
            self.promote()
        self.assertFalse(self.commands)

    def test_bad_derivation_stops_before_login(self):
        self.archive.return_value = PIN['digest']
        with self.assertRaises(ValueError):
            self.promote()
        self.assertFalse(self.authenticated)

    def test_changed_registry_bytes_cannot_be_promoted(self):
        self.manifest += b' '
        with self.assertRaises(ValueError):
            self.promote()
        self.assertFalse(self.signed)
        self.assertFalse(self.stable_writes())

    def test_drift_while_rebuilding_stops_stable(self):
        self.producer.side_effect = [self.producer.return_value, ValueError('changed main')]
        with self.assertRaises(ValueError):
            self.promote()
        self.assertFalse(self.stable_writes())

    def test_signature_failure_blocks_activation_and_publication(self):
        with patch.object(origin, 'signature_matches', return_value=False):
            with self.assertRaises(ValueError):
                self.promote()
            self.assertFalse(self.stable_writes())
            with self.assertRaises(ValueError):
                origin.verify_origin(PIN, IDS, self.public)

    def test_no_publisher_variables_needed_to_read_origin(self):
        with patch.dict(os.environ, {}, clear=True):
            self.signed = True
            origin.verify_origin(PIN, IDS, self.public)
            self.manifest = b'{}'
            with self.assertRaises(ValueError):
                origin.verify_origin(PIN, IDS, self.public)
        self.assertFalse(self.authenticated)


if __name__ == '__main__':
    unittest.main()
