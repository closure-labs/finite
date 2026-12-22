"""Current hosted jobs must not stage, decrypt or publish Native Stable media."""
from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]


class RetiredNativeIsoTransport(unittest.TestCase):
    def check_workflow(self, source):
        for retired in ('finite_native_iso_age_identity', 'finite_native_iso_age_recipient',
                        'scripts/ci/native_iso_transport.py', 'scripts/bluebuild/native-publication.py',
                        'lib/native-iso-age.nix'):
            self.assertNotIn(retired, source.casefold())
        for job in yaml.safe_load(source)['jobs'].values():
            environment = job.get('environment', '')
            if isinstance(environment, dict):
                environment = environment['name']
            self.assertNotIn('native-iso-publication', environment.casefold())
            for step in job.get('steps', []):
                if step.get('uses', '').casefold().startswith('actions/upload-artifact@'):
                    upload = step['with']
                    for retired in ('native-production-iso-', 'native-stable-iso-intent-',
                                    'native-stable-iso-publication-'):
                        self.assertNotIn(retired, upload.get('name', '').casefold())
                    for retired in ('native-stable-public-iso', '.bluebuild/native-iso',
                                    'finite-native-installer-finite-native.iso'):
                        self.assertNotIn(retired, upload['path'].casefold())

    def test_hosted_jobs_cannot_decrypt_or_upload_native_media(self):
        directory = ROOT / '.github/workflows'
        workflows = [path for path in directory.iterdir() if path.suffix in ('.yml', '.yaml')]
        self.assertTrue(workflows)
        for path in workflows:
            with self.subTest(workflow=path.name):
                self.check_workflow(path.read_text())

    def test_environment_name_and_mapping_are_both_checked(self):
        for value in ('native-iso-publication', '{name: Native-ISO-Publication, url: https://example.org}'):
            with self.subTest(value=value), self.assertRaisesRegex(AssertionError, 'native-iso-publication'):
                self.check_workflow('jobs:\n  writer:\n    environment: ' + value)
        self.check_workflow('jobs:\n  reader:\n    environment: {name: release}')

    def test_retired_key_references_and_uploads_are_rejected(self):
        for setting in ('IDENTITY', 'RECIPIENT'):
            with self.subTest(setting=setting), self.assertRaisesRegex(AssertionError, 'finite_native_iso_age_'):
                self.check_workflow('jobs:\n  writer:\n    env:\n      FINITE_NATIVE_ISO_AGE_' + setting + ': unused')
        for name, path in (('native-production-iso-encrypted-finite-native-42-1', 'ciphertext'),
                           ('archive', 'out/finite-native-installer-finite-native.iso')):
            step = {'uses': 'actions/upload-artifact@fixture', 'with': {'name': name, 'path': path}}
            with self.subTest(name=name), self.assertRaises(AssertionError):
                self.check_workflow(yaml.safe_dump({'jobs': {'writer': {'steps': [step]}}}))


if __name__ == '__main__':
    unittest.main()
