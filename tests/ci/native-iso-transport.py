#!/usr/bin/env python3
"""Check that qualified Native stable media stays encrypted before publication."""
from contextlib import nullcontext
import hashlib
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import github_api
import native_iso_transport as transport


class NativeIsoTransport(unittest.TestCase):
    def test_readiness_precedes_native_stable_build_work(self):
        jobs = yaml.safe_load((ROOT / '.github/workflows/build.yml').read_text())['jobs']
        steps = jobs['checks']['steps']
        readiness = next(step for step in steps if step.get('name') == 'Check Native stable ISO publication readiness')
        self.assertEqual(readiness['if'], "github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main' && "
                         "github.event_name == 'workflow_dispatch' && inputs.target == 'finite-native'")
        self.assertEqual(readiness['env'], {'FINITE_NATIVE_ISO_AGE_RECIPIENT': '${{ vars.FINITE_NATIVE_ISO_AGE_RECIPIENT }}'})
        self.assertIn('nix shell --file lib/native-iso-age.nix', readiness['run'])
        self.assertTrue(readiness['run'].endswith(' check-readiness'))
        self.assertLess(steps.index(readiness), next(index for index, step in enumerate(steps)
                                                   if step.get('run') == 'python3 scripts/ci/nix-checks.py'))
        for name in ('payload', 'native-tools', 'native-root', 'native-seal', 'native-exact-media'):
            with self.subTest(job=name):
                needs = jobs[name]['needs']
                self.assertIn('checks', needs if isinstance(needs, list) else [needs])

    def test_stable_publication_is_the_first_stable_plaintext_upload(self):
        jobs = yaml.safe_load((ROOT / '.github/workflows/build.yml').read_text())['jobs']
        media = jobs['native-exact-media']
        encrypted = next(step for step in media['steps'] if step.get('id') == 'encrypted-native-iso')
        self.assertTrue(encrypted['with']['path'].endswith(transport.CIPHERTEXT))
        uploads = [step['with']['path'] for step in media['steps']
                   if step.get('uses', '').startswith('actions/upload-artifact@')]
        self.assertEqual(uploads, ['.bluebuild/native-production-evidence/', encrypted['with']['path']])
        self.assertNotIn('native-promote', jobs)
        stable = jobs['native-stable-promote']
        self.assertEqual(stable['environment'], transport.ENVIRONMENT)
        steps = [step.get('name') for step in stable['steps']]
        order = ('Prepare authorized Native stable ISO publication', 'Realize the pinned media transport',
                 'Decrypt and verify the authorized exact ISO locally', 'Retain Native stable ISO intent',
                 'Recheck evidence and update the public tag', 'Upload the official Native stable ISO',
                 'Record the exact official Native stable ISO')
        self.assertEqual([name for name in steps if name in order], list(order))
        [secret_step] = [step for step in stable['steps'] if 'FINITE_NATIVE_ISO_AGE_IDENTITY' in step.get('env', {})]
        self.assertNotIn('nix', secret_step['run'])
        output = next(step for step in stable['steps'] if step.get('id') == 'stable-public-iso')
        self.assertEqual(output['with']['retention-days'], 30)
        self.assertNotIn('overwrite', output['with'])

    def test_environment_must_be_bound_to_main_without_bypass(self):
        environment = {'name': transport.ENVIRONMENT, 'can_admins_bypass': False,
                       'deployment_branch_policy': {'protected_branches': False, 'custom_branch_policies': True}}
        main = {'id': 42, 'name': 'main', 'type': 'branch'}
        listing = {'total_count': 1, 'branch_policies': [main]}
        with patch.object(github_api, 'get_json', side_effect=[environment, listing]) as request:
            transport.require_main_only_environment()
        endpoint = f'repos/{transport.REPOSITORY}/environments/{transport.ENVIRONMENT}'
        self.assertEqual([call.args[0] for call in request.call_args_list],
                         [endpoint, endpoint + '/deployment-branch-policies?per_page=2'])
        for rules in ({**listing, 'total_count': 2}, {**listing, 'total_count': True},
                      {**listing, 'branch_policies': []}, {**listing, 'branch_policies': [{**main, 'name': '*'}]},
                      {**listing, 'branch_policies': [{**main, 'type': 'tag'}]},
                      {**listing, 'branch_policies': [{**main, 'id': None}]}):
            with self.subTest(rules=rules), patch.object(github_api, 'get_json', side_effect=[environment, rules]), \
                    self.assertRaisesRegex(ValueError, 'dedicated main-only environment'):
                transport.require_main_only_environment()

    def test_readiness_uses_only_public_metadata_and_stops_on_missing_or_unprotected_environment(self):
        def response(code, data):
            return subprocess.CompletedProcess([], 0 if code == 200 else 22, f'HTTP/2 {code}\n\n{json.dumps(data)}')

        environment = {'name': transport.ENVIRONMENT, 'can_admins_bypass': False,
                       'deployment_branch_policy': {'protected_branches': False, 'custom_branch_policies': True}}
        listing = {'total_count': 1, 'branch_policies': [{'id': 42, 'name': 'main', 'type': 'branch'}]}
        with patch.object(github_api, 'public_response', side_effect=[response(200, environment), response(200, listing)]) as request:
            transport.require_main_only_environment(public=True)
        endpoint = f'repos/{transport.REPOSITORY}/environments/{transport.ENVIRONMENT}'
        self.assertEqual([call.args[0] for call in request.call_args_list],
                         [endpoint, endpoint + '/deployment-branch-policies?per_page=2'])
        self.assertTrue(all(0 < call.kwargs['timeout'] <= 30 for call in request.call_args_list))
        for bad in (response(404, {}), response(200, {**environment, 'can_admins_bypass': True})):
            with patch.object(github_api, 'public_response', return_value=bad) as request, \
                    self.assertRaisesRegex(ValueError, 'dedicated main-only environment'):
                transport.require_main_only_environment(public=True)
            request.assert_called_once()

    def test_readiness_rejects_a_missing_or_malformed_recipient_before_requests(self):
        with patch.object(sys, 'argv', ['native_iso_transport.py', 'check-readiness']), \
                patch.object(transport, 'require_main_only_environment') as check:
            for recipient in ('', 'age1malformed'):
                with patch.dict(transport.os.environ, {'FINITE_NATIVE_ISO_AGE_RECIPIENT': recipient}), \
                        self.assertRaisesRegex(ValueError, 'dedicated Native stable ISO age recipient'):
                    transport.main()
            check.assert_not_called()

    @unittest.skipUnless(shutil.which('age') and shutil.which('age-keygen'), 'age tools unavailable')
    def test_real_age_roundtrip_binds_exact_bytes_and_recipient(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            media = root / 'media'
            media.mkdir()
            iso = b'fixture ISO bytes that must not be public before admission'
            installation = b'{"profile":"finite-native"}\n'
            iso_sha, installation_sha = tuple(hashlib.sha256(value).hexdigest() for value in (iso, installation))
            (media / transport.ISO).write_bytes(iso)
            (media / 'installation.json').write_bytes(installation)
            (media / 'SHA256SUMS').write_bytes(transport.checksums(iso_sha, installation_sha))
            key_help = subprocess.run(['age-keygen', '-help'], capture_output=True, text=True).stderr
            options = ['-pq=false'] if '-pq' in key_help else []
            key, other = root / 'identity', root / 'different-identity'
            for path in (key, other):
                subprocess.run(['age-keygen', *options, '-o', str(path)], check=True, capture_output=True)
            recipient = subprocess.check_output(['age-keygen', '-y', str(key)], text=True).strip()
            identity = next(line for line in key.read_text().splitlines() if line.startswith('AGE-SECRET-KEY-'))
            wrong = next(line for line in other.read_text().splitlines() if line.startswith('AGE-SECRET-KEY-'))
            transport.validate_recipient(recipient)
            staging = root / 'staging'
            transport.encrypt(media, staging, recipient, iso_sha)
            self.assertEqual([path.name for path in staging.iterdir()], [transport.CIPHERTEXT])
            ciphertext = (staging / transport.CIPHERTEXT).read_bytes()
            self.assertNotIn(iso, ciphertext)
            payload = {'recipient': recipient, 'isoSha256': iso_sha, 'installationSha256': installation_sha}
            archive = BytesIO()
            with zipfile.ZipFile(archive, 'w') as zipped:
                zipped.writestr(transport.CIPHERTEXT, ciphertext)
            output = root / 'official'
            with patch.object(transport, 'stage_artifact', return_value={}), \
                    patch.object(transport.archive_read, 'single_archive_reader', return_value=nullcontext(archive)):
                with self.assertRaisesRegex(ValueError, 'identity differs'):
                    transport.decrypt(payload, media, output, wrong)
                self.assertFalse(output.exists())
                transport.decrypt(payload, media, output, identity)
            self.assertEqual((output / transport.ISO).read_bytes(), iso)
            self.assertEqual((output / 'installation.json').read_bytes(), installation)


if __name__ == '__main__':
    unittest.main()
