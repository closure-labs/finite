#!/usr/bin/env python3
"""Reject mistaken release labels before preparing or signing assets."""
import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('release_request', ROOT / 'scripts/ci/release-request.py')
request = importlib.util.module_from_spec(spec)
spec.loader.exec_module(request)


class RequestTests(unittest.TestCase):
    def test_release_names_include_channel_once(self):
        self.assertEqual(request.canonical_tag('finite', '0.8.1'), 'finite-0.8.1')
        self.assertEqual(request.canonical_tag('finite-dev', '0.8.1'), 'finite-dev-0.8.1')
        with self.assertRaises(ValueError):
            request.validate('finite', 'finite-finite-0.8.1', '0.8.1', '123')

    def test_notes_select_only_current_entry_and_pin_document_links(self):
        changelog = ('## [Unreleased]\n\n- Future work.\n\n## [0.8.1] - 2026-10-15\n\n'
                     '### Changed\n\n- See [migration](docs/v0.8.1-release-plan.md).\n\n'
                     '## [0.8.0] - 2026-10-14\n\n- Historical entry.\n')
        with patch.dict(os.environ, {'RELEASE_SOURCE_SHA': 'a' * 40}):
            notes = request.release_notes('0.8.1', changelog)
            self.assertIn('blob/' + 'a' * 40 + '/docs/v0.8.1-release-plan.md', notes)
            self.assertNotIn('Future work', notes)
            self.assertNotIn('Historical entry', notes)
            for malformed in ('## [Unreleased]\n', '## [0.8.1]\n\n', changelog + '\n## [0.8.1]\n- Duplicate\n'):
                with self.subTest(changelog=malformed), self.assertRaises(ValueError):
                    request.release_notes('0.8.1', malformed)
        with patch.dict(os.environ, {'RELEASE_SOURCE_SHA': 'not-a-revision'}), self.assertRaises(ValueError):
            request.release_notes('0.8.1', changelog)

    def test_tag_lookup_rejects_existing_tag_and_failed_lookup(self):
        tag = 'finite-0.8.1'
        for refs in ('[]', '[{"ref":"refs/tags/finite-0.8.1-rc"}]'):
            with patch.object(request.subprocess, 'check_output', return_value=refs):
                request.require_new_tag(tag)
        for refs in ('{}', '[null]', '[{"ref":"refs/tags/finite-0.8.1"}]'):
            with patch.object(request.subprocess, 'check_output', return_value=refs), self.assertRaises(ValueError):
                request.require_new_tag(tag)
        with patch.object(request.subprocess, 'check_output', side_effect=request.subprocess.CalledProcessError(1, 'gh')):
            with self.assertRaises(request.subprocess.CalledProcessError):
                request.require_new_tag(tag)

    def test_all_channels_reject_a_separate_iso_run(self):
        for channel in request.CHANNELS:
            tag = f'{channel}-0.8.1'
            self.assertEqual(request.validate(channel, tag, '0.8.1', '38639819537'), tag)
            with self.assertRaisesRegex(ValueError, 'Standalone ISO'):
                request.validate(channel, tag, '0.8.1', '38639819537', '38639819538')

    def test_mismatched_or_unsafe_requests(self):
        valid = ['finite-dev', 'finite-dev-0.8.1', '0.8.1', '38639819537', '']
        for index, value in ((0, 'finite-next'), (0, 'finite-dev-next'), (0, 'latest'), (0, ''), (1, 'v0.8.1'),
                             (1, 'finite-0.8.1'), (1, 'finite-dev-0.7.0'),
                             (1, 'finite-finite-dev-0.8.1'), (1, 'finite-dev-next-0.8.1'), (1, '--latest'), (2, '00.8.1'), (2, '0.8.1\n'),
                             (2, '0.8.1-dev'), (3, ''), (3, '0'), (3, '123\n'),
                             (3, '../123'), (3, '1' * 21), (4, '0'), (4, '--help')):
            args = valid.copy()
            args[index] = value
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                request.validate(*args)


if __name__ == '__main__':
    unittest.main()
