#!/usr/bin/env python3
"""The review App issues only scoped credentials."""
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
REVIEW_APP = yaml.safe_load((ROOT / '.github/actions/review-app-token/action.yml').read_text())


class PublicationAuthority(unittest.TestCase):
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
