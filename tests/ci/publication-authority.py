#!/usr/bin/env python3
"""Publication authority uses checked policy and separates registry credentials."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ADMISSION = yaml.safe_load((ROOT / '.github/actions/admission-policy/action.yml').read_text())
REVIEW_APP = yaml.safe_load((ROOT / '.github/actions/review-app-token/action.yml').read_text())


class PublicationAuthority(unittest.TestCase):
    def test_checked_admission_policy_cannot_be_overridden_by_an_environment_variable(self):
        script = ADMISSION['runs']['steps'][0]['run']
        self.assertEqual(ADMISSION['outputs']['maintainer']['value'], '${{ steps.policy.outputs.maintainer }}')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'scripts/bluebuild').mkdir(parents=True)
            (root / 'scripts/bluebuild/security-policy.py').symlink_to(ROOT / 'scripts/bluebuild/security-policy.py')
            target = root / 'automation/security/image-policy.json'
            target.parent.mkdir(parents=True)
            original = json.loads((ROOT / 'tests/fixtures/legacy-image-security-policy.json').read_text())
            for decision in (False, True):
                policy = deepcopy(original)
                if decision:
                    import runpy
                    fields = runpy.run_path(str(ROOT / 'scripts/bluebuild/security-policy.py'))['DECISION_FIELDS']
                    policy = {k: v for k, v in policy.items() if k in fields}
                    policy['mode'] = 'maintainer-decision'
                target.write_text(json.dumps(policy))
                output = root / 'output'
                output.unlink(missing_ok=True)
                # Repository variables cannot switch authority mode.
                env = dict(os.environ, GITHUB_OUTPUT=str(output), FINITE_MAINTAINER_DECISION=str(not decision).lower())
                subprocess.run(['bash', '-e', '-c', script], cwd=root, env=env, check=True, capture_output=True)
                self.assertEqual(output.read_text(), 'maintainer=' + str(decision).lower() + '\n')
            target.write_text('{"mode":"maintainer-decision"}')
            result = subprocess.run(['bash', '-e', '-c', script], cwd=root, env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_app_token_is_scoped_and_private_key_is_cleared_even_on_failure(self):
        # The shared action resolves the review-app profile and always clears the key it exported.
        inner = REVIEW_APP['runs']['steps']
        resolve = next(item for item in inner if 'finite-ci-secrets-run' in item.get('run', ''))
        self.assertIn('--profile review-app', resolve['run'])
        self.assertIn('--scope review-app', resolve['run'])
        token = next(item for item in inner if item.get('id') == 'token')
        self.assertEqual(token['with']['repositories'], '${{ github.event.repository.name }}')
        clear = inner[-1]
        self.assertEqual(clear['if'], 'always()')
        self.assertIn('FINITE_REVIEW_PRIVATE_KEY=\\n', clear['run'])
        self.assertLess(inner.index(token), inner.index(clear))

if __name__ == '__main__':
    unittest.main()
