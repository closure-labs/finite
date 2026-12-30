"""Offline fixtures for the Determinate stable release boundary."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/dakota'))
import determinate_stable as stable


class StableTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.api = 'https://api.github.com/repos/DeterminateSystems'
        self.latest = f'{self.api}/determinate/releases/latest'
        self.source_tag = f'{self.api}/nix-src/releases/tags/v9.6.4'
        self.url = 'https://install.determinate.systems/determinate-nixd/tag/v9.6.4/x86_64-linux'
        self.binary = b'fixture-linux-nixd'
        self.companion = {'type': 'file', 'url': self.url,
                          'narHash': 'sha256-+Rs0sgTaDI0pdibyukV2d5mIcjBipONv6QHV+xLK9l0='}
        self.source = {'type': 'tarball', 'rev': 'b' * 40, 'narHash': 'sha256-' + 'A' * 43 + '=',
                       'url': 'https://api.flakehub.com/f/pinned/DeterminateSystems/nix-src/9.6.4/ff/source.tar.gz'}
        self.responses = {}
        for repo, sha, url in [('determinate', 'a' * 40, self.latest), ('nix-src', 'b' * 40, self.source_tag)]:
            web = f'https://github.com/DeterminateSystems/{repo}'
            self.responses[url] = {'tag_name': 'v9.6.4', 'draft': False, 'prerelease': False,
                                   'target_commitish': 'main', 'html_url': f'{web}/releases/tag/v9.6.4'}
            self.responses[f'{self.api}/{repo}/commits/v9.6.4'] = {'sha': sha, 'html_url': f'{web}/commit/{sha}'}
        lock = 'https://raw.githubusercontent.com/DeterminateSystems/determinate/' + 'a' * 40 + '/flake.lock'
        self.responses[lock] = {'root': 'root', 'nodes': {
            'root': {'inputs': {'nix': 'source', 'determinate-nixd-x86_64-linux': 'companion'}},
            'source': {'locked': self.source}, 'companion': {'locked': self.companion},
        }}

    def resolve(self):
        def fetch(url, limit):
            return self.binary if url == self.url else json.dumps(self.responses[url]).encode()
        with patch.object(stable, 'download', side_effect=fetch):
            return stable.resolve(self.directory)

    def test_latest_checks_only_the_channel_metadata(self):
        with patch.object(stable, 'metadata', return_value=self.responses[self.latest]) as read:
            self.assertEqual(stable.latest(), '9.6.4')
            read.assert_called_once_with(self.latest)

    def test_only_the_exact_companion_can_redirect_once(self):
        object_url = ('https://determinate-nixd20240726165546707700000001.s3.dualstack.us-east-2.amazonaws.com'
                      '/v9.6.4/determinate-nixd-x86_64-linux')
        redirect = stable.ReleaseRedirect().redirect_request
        result = redirect(Request(self.url), None, 307, '', {}, object_url)
        self.assertEqual(result.full_url, object_url)
        for origin, status, destination in [
            (self.latest, 307, object_url), (object_url, 307, object_url),
            (self.url, 302, object_url), (self.url, 307, object_url + '?other'),
            (self.url, 307, object_url.replace('https:', 'http:')),
            (self.url, 307, object_url.replace('amazonaws.com', 'example.org')),
            (self.url, 307, object_url.replace('v9.6.4', 'v9.6.3')),
            (self.url, 307, object_url.replace('x86_64', 'aarch64')),
        ]:
            with self.subTest(origin=origin, status=status, destination=destination), self.assertRaises(ValueError):
                redirect(Request(origin), None, status, '', {}, destination)

    def test_tracks_release_and_verifies_file_nar_before_recording_flat_digest(self):
        value = self.resolve()
        self.assertEqual(value, json.loads((self.directory / 'stable.json').read_bytes()))
        self.assertEqual(value['version'], '9.6.4')
        self.assertEqual(value['architecture'], 'x86_64-linux')
        self.assertEqual(value['nativeBackport'], {'revision': 'b' * 40, 'sourceNarHash': self.source['narHash']})
        self.assertEqual(value['determinateNixd'], {
            'version': '9.6.4', 'url': self.url, 'sha256': hashlib.sha256(self.binary).hexdigest(),
        })
        installed = self.directory / 'determinate-nixd'
        self.assertEqual(installed.read_bytes(), self.binary)
        self.assertEqual(installed.stat().st_mode & 0o777, 0o555)

    def test_rejects_nonstable_or_wrong_releases_and_mismatched_sources(self):
        for record, fields in [
            (self.responses[self.latest], {'draft': True}),
            (self.responses[self.latest], {'prerelease': True}),
            (self.responses[self.latest], {'tag_name': 'v9.6.4-rc.1'}),
            (self.responses[self.latest], {'html_url': 'https://github.com/another/repo/releases/tag/v9.6.4'}),
            (self.responses[self.source_tag], {'prerelease': True}),
            (self.responses[self.source_tag], {'tag_name': 'v9.6.5'}),
            (self.source, {'rev': 'c' * 40}),
            (self.source, {'url': self.source['url'].replace('9.6.4', '9.6.3')}),
            (self.source, {'narHash': 'sha256-unverified'}),
            (self.companion, {'url': self.url.replace('x86_64', 'aarch64')}),
            (self.companion, {'url': self.url.replace('https:', 'http:')}),
        ]:
            with self.subTest(fields=fields), patch.dict(record, fields), self.assertRaises(ValueError):
                self.resolve()
        self.assertFalse(list(self.directory.iterdir()))

    def test_damaged_companion_leaves_no_output(self):
        self.binary += b'changed'
        with self.assertRaisesRegex(ValueError, 'NAR hash'):
            self.resolve()
        self.assertFalse(list(self.directory.iterdir()))

    def test_never_overwrites_a_previous_binary(self):
        target = self.directory / 'determinate-nixd'
        target.write_bytes(b'previous')
        with self.assertRaises(FileExistsError):
            self.resolve()
        self.assertEqual(target.read_bytes(), b'previous')
        self.assertFalse((self.directory / 'stable.json').exists())


if __name__ == '__main__':
    unittest.main()
