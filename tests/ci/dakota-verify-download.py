"""Verify current-pilot selection, hosted provenance and local media checks offline."""
import hashlib
from io import StringIO
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_verify_download as download
import dakota_release_transport as transport
import impact

pilot = runpy.run_path(str(ROOT / 'tests/ci/dakota-verify-inventory.py'))['pilot']


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(download.os.environ, GH_HOST='github.com'))
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.publication = pilot()
        self.selected = (123, self.publication['tag'], self.publication['releaseId'])
        self.client = Mock()
        self.iso = self.directory / transport.ISO
        self.iso.write_bytes(b'payload')
        self.receipt = self.directory / transport.PUBLICATION_ASSET
        self.write_files()
        self.run = self.enterContext(patch.object(download.subprocess, 'run'))
        self.run.return_value.returncode = 0
        self.live = self.enterContext(patch.object(transport, 'live_publication'))
        self.latest = self.enterContext(patch.object(download.audit, 'latest_pilot', return_value=self.selected))
        self.enterContext(patch.object(download.audit, 'qualified_pin', return_value='pin'))
        self.enterContext(patch.object(download.audit, 'qualified_source', return_value='foundation'))
        self.providers = self.enterContext(patch.object(download, 'verify_receipts'))

    def write_files(self, schema=4):
        providers = {name: {'stock': {'result': {'schema': schema}}} for name in ('determinate', 'community')}
        files = {'SHA256SUMS': b'checksums', 'iso-integrity.json': b'{}',
                 'dakota-iso-qualification.json': json.dumps({'providers': providers}).encode()}
        for asset in self.publication['assets']:
            name = asset['name']
            raw = files.get(name, self.iso.read_bytes())
            if name in files:
                (self.directory / name).write_bytes(raw)
            asset.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
            if name == 'dakota-iso-qualification.json':
                self.publication['qualificationSha256'] = asset['sha256']
        self.publication['isoSha256'] = hashlib.sha256(self.iso.read_bytes()).hexdigest()
        self.receipt.write_bytes(transport.publication_bytes(self.publication))

    def verify(self, **kwargs):
        return download.verify(self.client, self.selected, self.directory, **kwargs)

    def test_exact_iso_and_qualification_use_normal_hosted_signer(self):
        self.assertEqual(self.verify(iso=self.iso), self.publication)
        command = self.run.call_args.args[0]
        self.assertNotIn('--bundle', command)
        self.assertIn('--deny-self-hosted-runners', command)
        self.assertEqual(command[command.index('--source-digest') + 1], self.publication['publisherRevision'])
        self.assertEqual(self.providers.call_args.args[:4], (self.publication, 'pin', 'foundation', {}))
        self.live.assert_called_once_with(self.client, self.publication)
        self.latest.assert_called_once_with(self.client)

    def test_inline_bundle_uses_same_policy_and_never_accepts_unsigned_data(self):
        repo = {'id': download.REPOSITORY_ID, 'full_name': download.REPOSITORY}
        entry = {'repository_id': repo['id'], 'bundle': {'test': 1}, 'bundle_url': 'unused'}
        self.client.api.side_effect = [repo, {'attestations': [entry]}]

        def reject(command, **kwargs):
            bundle = Path(command[command.index('--bundle') + 1])
            self.assertEqual(json.loads(bundle.read_text()), entry['bundle'])
            self.assertIn('--deny-self-hosted-runners', command)
            self.assertIn('refs/heads/main', command)
            self.assertIn(self.publication['publisherRevision'], command)
            self.assertIn(download.REPOSITORY + '/' + download.attestation.WORKFLOW, command)
            return Mock(returncode=1)

        self.run.side_effect = reject
        with self.assertRaisesRegex(ValueError, 'provenance'):
            self.verify(inline=True)
        self.assertIn(hashlib.sha256(self.receipt.read_bytes()).hexdigest(), self.client.api.call_args.args[0])
        self.live.assert_not_called()

    def test_inline_requires_the_exact_repository_and_inline_bundle(self):
        repo = {'id': download.REPOSITORY_ID, 'full_name': download.REPOSITORY}
        for responses in [[dict(repo, id=9)], [repo, {'attestations': []}],
                          [repo, {'attestations': [{'repository_id': 9, 'bundle': {}}]}],
                          [repo, {'attestations': [{'repository_id': repo['id']}]}]]:
            self.client.api.side_effect = responses
            with self.assertRaises(ValueError):
                self.verify(inline=True)
        self.run.assert_not_called()

    def test_every_support_asset_is_bound_to_the_attestation(self):
        for name in transport.SUPPORT_ASSETS:
            path = self.directory / name
            raw = path.read_bytes()
            path.write_bytes(b'x' * len(raw))
            with self.assertRaisesRegex(ValueError, 'attested publication'):
                self.verify()
            path.write_bytes(raw)
        self.providers.assert_not_called()

    def test_iso_must_be_regular_complete_and_match_the_attested_digest(self):
        for raw in (b'short', b'changed'):
            self.iso.write_bytes(raw)
            with self.assertRaisesRegex(ValueError, 'ISO differs'):
                self.verify(iso=self.iso)
        self.iso.write_bytes(b'payload')
        link = self.directory / 'link'
        link.symlink_to(self.iso)
        with self.assertRaisesRegex(ValueError, 'ISO differs'):
            self.verify(iso=link)

    def test_current_and_new_installed_apparmor_receipts(self):
        for version in (4, 5):
            self.write_files(schema=version)
            self.assertEqual(self.verify(), self.publication)

    def test_reject_historical_stock_evidence(self):
        self.write_files(schema=3)
        with self.assertRaisesRegex(ValueError, 'AppArmor'):
            self.verify()

    def test_reject_stale_withdrawn_or_superseded_release(self):
        with self.assertRaisesRegex(ValueError, 'latest'):
            download.verify(self.client, (123, self.selected[1], 9), self.directory)
        self.live.side_effect = ValueError('withdrawn')
        with self.assertRaisesRegex(ValueError, 'withdrawn'):
            self.verify()
        self.live.side_effect = None
        self.latest.return_value = (124, 'finite-gnome-pilot-124-1', 9)
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.verify()

    def test_cli_distinguishes_discovery_receipts_and_complete_media(self):
        args = ['verify', '--receipts', str(self.directory)]
        for argv, expected in [(['verify'], 'https://'), (args, 'ISO bytes unchecked'),
                               (args + ['--iso', str(self.iso)], 'Verified ISO SHA-256')]:
            with patch.object(sys, 'argv', argv), patch('sys.stdout', new_callable=StringIO) as out:
                download.main()
                self.assertIn(expected, out.getvalue())
                self.assertEqual('Verified ISO SHA-256' in out.getvalue(), '--iso' in argv)
        with patch.object(sys, 'argv', ['verify', '--iso', str(self.iso)]), patch('sys.stderr', StringIO()):
            with self.assertRaises(SystemExit) as error:
                download.main()
            self.assertEqual(error.exception.code, 2)

    def test_check_does_not_build_images(self):
        self.assertEqual(impact.product_plan(['scripts/ci/dakota_verify_download.py']),
                         {'checks': True, 'nix': False, 'profiles': []})
        self.assertIn('python3 tests/ci/dakota-verify-download.py', (ROOT / 'lib/bluebuild-checks.nix').read_text())

    def test_reject_another_github_host_before_making_requests(self):
        with patch.dict(download.os.environ, GH_HOST='example.invalid'), patch.object(sys, 'argv', ['verify']), \
                patch('sys.stderr', StringIO()), self.assertRaises(SystemExit):
            download.main()
        self.latest.assert_not_called()


if __name__ == '__main__':
    unittest.main()
