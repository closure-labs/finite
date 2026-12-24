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

fixtures = runpy.run_path(str(ROOT / 'tests/ci/dakota-verify-inventory.py'))
pilot = fixtures['pilot']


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

    def test_stable_discovery_and_verified_download_require_the_signed_live_alias(self):
        self.publication = fixtures['finite']()
        self.selected = (123, self.publication['tag'], self.publication['releaseId'])
        self.latest.return_value = self.selected
        self.receipt.unlink()
        self.receipt = self.directory / transport.FINITE_ASSET
        self.write_files(schema=6)
        with (patch.object(download.attestation, 'read_attested_publication', return_value=self.publication),
              patch.object(download.audit.origin, 'verify_origin') as registry):
            registry.side_effect = ValueError('stable differs')
            with self.assertRaisesRegex(ValueError, 'stable differs'):
                download.discover(self.client, self.selected, None)
            with self.assertRaisesRegex(ValueError, 'stable differs'):
                self.verify(iso=self.iso)
            self.live.assert_not_called()
            registry.side_effect = None
            download.discover(self.client, self.selected, None)
            self.assertEqual(self.verify(iso=self.iso), self.publication)
            self.assertEqual(registry.call_count, 4)
            self.assertNotIn('GH_TOKEN', registry.call_args.args[2])
            self.assertEqual(registry.call_args.args[:2], ('pin', (123, 1, 42)))

    def test_new_download_names_and_old_qualification_cannot_be_mixed(self):
        self.publication = fixtures['finite']('v2026.12.24.1-rc.1')
        self.selected = (123, self.publication['tag'], self.publication['releaseId'])
        self.latest.return_value = self.selected
        legacy = self.receipt
        self.receipt = self.directory / transport.FINITE_ASSET
        self.write_files(schema=6)
        with self.assertRaisesRegex(ValueError, 'Mixed release'):
            self.verify(channel='rc')
        legacy.unlink()
        with patch.object(download.audit.origin, 'verify_candidate', create=True) as signed:
            signed.side_effect = ValueError('candidate signature differs')
            with self.assertRaisesRegex(ValueError, 'signature differs'):
                self.verify(channel='rc', iso=self.iso)
            signed.side_effect = None
            self.assertEqual(self.verify(channel='rc', iso=self.iso), self.publication)
            self.assertEqual(signed.call_count, 2)
            self.assertNotIn('GH_TOKEN', signed.call_args.args[2])
        self.latest.assert_called_once_with(self.client, 'rc')
        for schema in (4, 5):
            self.write_files(schema=schema)
            with self.assertRaisesRegex(ValueError, 'AppArmor'):
                self.verify(channel='rc')


    def test_reject_another_github_host_before_making_requests(self):
        with patch.dict(download.os.environ, GH_HOST='example.invalid'), patch.object(sys, 'argv', ['verify']), \
                patch('sys.stderr', StringIO()), self.assertRaises(SystemExit):
            download.main()
        self.latest.assert_not_called()


class ChannelDiscovery(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.pilot = {'id': 11, 'tag_name': 'finite-gnome-pilot-123-1', 'draft': False,
                      'author': {'login': 'github-actions[bot]', 'id': 41898282},
                      'immutable': True, 'prerelease': True, 'published_at': '2026-12-20T01:00:00Z'}
        self.rc = {**self.pilot, 'id': 12, 'tag_name': 'v2026.12.24.3-rc.1',
                   'published_at': '2026-12-24T10:00:00Z'}
        self.stable = {**self.pilot, 'id': 13, 'tag_name': 'v2026.12.24.2', 'prerelease': False,
                       'published_at': '2026-12-24T09:00:00Z'}

    def test_stable_precedes_newer_rc_and_pilot_and_explicit_channels_never_fall_back(self):
        self.client.api.return_value = [self.pilot, self.rc, self.stable]
        self.assertEqual(download.audit.latest_pilot(self.client)[1], self.stable['tag_name'])
        self.assertEqual(download.audit.latest_pilot(self.client, 'rc')[1], self.rc['tag_name'])
        self.assertEqual(download.audit.latest_pilot(self.client, 'pilot')[1], self.pilot['tag_name'])
        self.client.api.return_value = [self.pilot, self.rc]
        self.assertEqual(download.audit.latest_pilot(self.client)[1], self.rc['tag_name'])
        with self.assertRaises(ValueError):
            download.audit.latest_pilot(self.client, 'stable')
        self.assertIsNone(download.audit.latest_pilot(self.client, 'stable', allow_missing=True))

    def test_malformed_or_rollback_versions_fail_closed(self):
        later = {**self.stable, 'id': 14, 'published_at': '2026-12-24T11:00:00Z'}
        for change in ({'tag_name': 'v2026.12.24.1'}, {'tag_name': 'v2026.12.24.3-rc.1'},
                       {'tag_name': 'v2026.02.29.3'}, {'tag_name': 'v2026.12.24.03'},
                       {'tag_name': 'v2026.12.24.3', 'author': {}}, {'tag_name': 'v2026.12.24.3', 'immutable': False}):
            self.client.api.return_value = [self.stable, {**later, **change}]
            with self.subTest(change=change), self.assertRaises(ValueError):
                download.audit.latest_pilot(self.client, 'stable', allow_missing=True)
        self.client.api.return_value = [self.stable, {**later, 'tag_name': 'v2026.12.24.10'}]
        self.assertEqual(download.audit.latest_pilot(self.client)[2], 14)

    def test_manual_candidate_audit_verifies_digest_before_and_after_without_using_stable_alias(self):
        audit = download.audit
        publication = {**fixtures['finite'](self.stable['tag_name']), 'releaseId': self.stable['id']}
        pin = dict(nativeDigest=publication['baseManifest'], nativeImage=transport.FINITE_IMAGE,
                   digest='sha256:' + 'a' * 64, release=publication['baseRelease'])
        self.client.api.return_value = [self.pilot, self.rc, self.stable]
        with (patch.object(audit.attestation, 'read_attested_publication', return_value=publication) as read,
              patch.object(audit, 'qualified_pin', return_value=pin),
              patch.object(audit.origin, 'verify_candidate', create=True) as candidate,
              patch.object(audit.origin, 'verify_origin') as origin, patch.object(audit, 'live_publication')):
            with self.assertRaisesRegex(ValueError, 'superseded'):
                audit.audit(self.client, tag='v2026.12.24.1')
            read.assert_not_called()
            note = audit.audit(self.client, tag=self.stable['tag_name'], release_id=13)
            self.assertIn('candidate-' + pin['nativeDigest'][7:], note)
            self.assertEqual(candidate.call_count, 2)
            origin.assert_not_called()
            audit.audit(self.client)
            self.assertEqual(origin.call_count, 2)
            self.assertEqual(candidate.call_count, 2)

    def test_scheduled_health_never_accepts_a_manual_candidate(self):
        audit = download.audit
        env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': audit.REPOSITORY,
               'GITHUB_REF': 'refs/heads/main', 'GITHUB_REF_PROTECTED': 'true',
               'GITHUB_EVENT_NAME': 'schedule', 'RUNNER_TEMP': '/unused',
               'GITHUB_WORKFLOW_REF': f'{audit.REPOSITORY}/.github/workflows/dakota-published-audit.yml@refs/heads/main',
               'FINITE_AUDIT_TAG': self.stable['tag_name']}
        with (patch.dict(audit.os.environ, env, clear=True), patch.object(audit, 'audit') as run,
              self.assertRaisesRegex(ValueError, 'scheduled inventory')):
            audit.main()
        run.assert_not_called()


class DownloadContract(unittest.TestCase):
    def test_check_does_not_build_images(self):
        self.assertEqual(impact.product_plan(['scripts/ci/dakota_verify_download.py']),
                         {'checks': True, 'nix': False, 'profiles': []})
        self.assertIn('python3 tests/ci/dakota-verify-download.py', (ROOT / 'lib/bluebuild-checks.nix').read_text())



if __name__ == '__main__':
    unittest.main()
