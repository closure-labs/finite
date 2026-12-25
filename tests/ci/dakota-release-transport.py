"""Check the Dakota release transport entirely against a fake GitHub API."""
from copy import deepcopy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import dakota_release_transport as release


def digest(content):
    return hashlib.sha256(content).hexdigest()


class GitHub:
    repository = release.REPOSITORY

    def __init__(self):
        self.record = None
        self.inventory = {}
        self.uploaded = {}
        self.tag = None
        self.creations = []
        self.promotions = []
        self.id = 42
        self.next_asset_id = 100
        self.fail_upload = None
        self.uncertain_creation = False
        self.uncertain_upload = None
        self.uncertain_promotion = False
        self.starters = {}
        self.removed = []
        self.changed_asset = None

    def api(self, endpoint, method='GET', data=None, missing=False):
        if endpoint.startswith('releases?') and method == 'GET':
            return [deepcopy(self.record)] if self.record else []
        if endpoint == 'releases' and method == 'POST':
            self.creations.append(deepcopy(data))
            self.record = {'id': self.id, **data, 'immutable': False,
                           'author': {'login': 'github-actions[bot]', 'id': 41898282}}
            if self.uncertain_creation:
                raise RuntimeError('lost the creation response')
            return deepcopy(self.record)
        if endpoint == f'releases/{self.id}' and method == 'PATCH':
            assert data == {'draft': False, 'prerelease': False, 'make_latest': 'false'}
            self.record.update(**data, immutable=True)
            self.promotions.append((self.id, False))
            self.tag = self.record['target_commitish']
            return deepcopy(self.record)
        if endpoint == f'releases/{self.id}' and method == 'GET' and (self.record is not None or missing):
            return deepcopy(self.record)
        raise AssertionError((endpoint, method, missing))

    def tag_target(self, _tag):
        return self.tag

    def assets(self, release_id):
        assert release_id == self.id
        return deepcopy(self.inventory)

    def upload(self, release_id, path):
        assert release_id == self.id and self.record['draft'] and path.name not in self.inventory
        if path.name == self.fail_upload:
            raise RuntimeError('temporary upload error')
        asset_id = self.next_asset_id
        self.next_asset_id += 1
        if self.starters.get(path.name, 0):
            self.starters[path.name] -= 1
            self.inventory[path.name] = {'id': asset_id, 'name': path.name,
                                         'state': 'starter', 'digest': None, 'size': 0}
            raise RuntimeError('upload left a starter placeholder')
        content = path.read_bytes()
        self.uploaded[path.name] = content
        self.inventory[path.name] = {'id': asset_id, 'name': path.name,
                                     'state': 'uploaded', 'digest': digest(content), 'size': len(content)}
        if path.name == self.uncertain_upload:
            raise RuntimeError('lost the upload response')

    def get_asset(self, asset_id):
        item = next((item for item in self.inventory.values() if item['id'] == asset_id), None)
        if self.changed_asset == asset_id and item is not None:
            return {**item, 'size': 1}
        return deepcopy(item)

    def delete_asset(self, asset_id):
        item = self.get_asset(asset_id)
        assert self.record['draft'] and not self.record['immutable'] and release.starter_asset(item)
        del self.inventory[item['name']]
        self.removed.append((item['name'], asset_id))

    def publish(self, release_id, *, prerelease):
        assert release_id == self.id and self.record['draft'] and prerelease is True
        self.promotions.append((release_id, prerelease))
        self.record.update(draft=False, immutable=True)
        self.tag = self.record['target_commitish']
        if self.uncertain_promotion:
            raise RuntimeError('lost the finalization response')


class DakotaTransportTests(unittest.TestCase):
    def setUp(self):
        self.scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.directory = Path(self.scratch) / 'staged'
        self.directory.mkdir()
        self.receipt = Path(self.scratch) / 'local-receipt.json'
        self.enterContext(patch.object(release, 'PART_BYTES', 4))
        self.client = GitHub()
        self.recheck = Mock()
        self.publisher = {'publisherRun': 91, 'publisherAttempt': 1, 'publisherRevision': 'd' * 40}
        self.files = {
            release.ISO + '.part00': b'abcd', release.ISO + '.part01': b'efg',
            'dakota-iso-qualification.json': b'{"schema":1}\n', 'iso-integrity.json': b'{"schema":1}\n',
        }
        self.candidate = {'producerRun': 84, 'producerAttempt': 2, 'qualificationPr': 639,
                          'sourceRevision': 'a' * 40, 'qualificationMerge': 'b' * 40, 'isoSize': 7,
                          'isoSha256': digest(b'abcdefg'), 'baseManifest': 'sha256:' + '1' * 64,
                          'updateManifest': 'sha256:' + '2' * 64, 'baseRelease': 'stable-20261208',
                          'pilotArtifactId': 1, 'pilotArtifactDigest': 'sha256:' + '3' * 64,
                          'evidenceArtifactId': 2, 'evidenceArtifactDigest': 'sha256:' + '4' * 64,
                          'qualificationSha256': digest(self.files['dakota-iso-qualification.json'])}
        checksums = f"{self.candidate['isoSha256']}  {release.ISO}\n" + ''.join(
            f'{digest(contents)}  {name}\n' for name, contents in sorted(self.files.items()))
        self.files['SHA256SUMS'] = checksums.encode()
        for name, content in self.files.items():
            (self.directory / name).write_bytes(content)

    def stage(self, publisher=None):
        return release.publish(self.client, self.candidate, self.directory, publisher or self.publisher, self.receipt)

    def finite(self, tag):
        self.candidate = release.finite_candidate({**self.candidate, 'nativeImage': release.FINITE_IMAGE}, tag)
        for path in self.directory.glob(release.ISO + '.part*'):
            path.rename(path.with_name(path.name.replace(release.ISO, release.FINITE_ISO)))
        checksums = self.directory / 'SHA256SUMS'
        checksums.write_text(checksums.read_text().replace(release.ISO, release.FINITE_ISO))

    def test_finite_rc_preserves_qualified_assets_and_is_idempotent(self):
        self.finite('v2026.12.24.1-rc.1')
        payload = self.stage()
        self.assertEqual(payload['schema'], 3)
        self.assertEqual(payload['channel'], 'rc')
        self.assertEqual(payload['compatibility'], 'finite-1')
        self.assertEqual(payload['tag'], 'v2026.12.24.1-rc.1')
        self.assertEqual(payload['nativeImage'], 'ghcr.io/closure-labs/finite')
        self.assertEqual(self.receipt.read_bytes(), self.client.uploaded['finite-publication.json'])
        self.assertNotIn(release.PUBLICATION_ASSET, self.client.uploaded)
        self.assertIn('--channel rc --receipts . --iso finite.iso', self.client.record['body'])
        self.assertIn('/actions/runs/84/attempts/2', self.client.record['body'])
        self.assertNotIn('finite-gnome', self.client.record['body'])
        self.assertIn('finite.iso.part00', self.client.uploaded)
        self.assertEqual(self.stage(), payload)
        item = release.finalize(self.client, payload, recheck=self.recheck)
        self.assertTrue(item['prerelease'])
        self.assertEqual(self.client.promotions, [(42, True)])
        self.assertEqual(release.finalize(self.client, payload, recheck=self.recheck), item)
        self.recheck.assert_called_once_with(payload)

    def test_stable_does_not_move_latest_before_public_audit(self):
        self.finite('v2026.12.24.10')
        payload = self.stage()
        self.assertEqual(payload['channel'], 'stable')
        self.assertNotEqual(payload['qualificationMerge'], payload['publisherRevision'])
        self.assertEqual(self.client.record['target_commitish'], payload['publisherRevision'])
        self.assertEqual(payload['qualificationMerge'], self.candidate['qualificationMerge'])
        self.assertFalse(self.client.record['prerelease'])
        self.assertEqual(self.client.record['make_latest'], 'false')
        self.recheck.side_effect = ValueError('approval withdrawn')
        with self.assertRaisesRegex(ValueError, 'approval withdrawn'):
            release.finalize(self.client, payload, recheck=self.recheck)
        self.assertEqual(self.client.promotions, [])
        self.recheck.side_effect = None
        item = release.finalize(self.client, payload, recheck=self.recheck)
        self.assertTrue(item['immutable'])
        self.assertFalse(item['prerelease'])
        self.assertEqual(self.client.promotions, [(42, False)])
        self.assertEqual(self.client.tag, payload['publisherRevision'])
        self.client.tag = payload['qualificationMerge']
        with self.assertRaises(ValueError):
            release.live_publication(self.client, payload)
        self.client.tag = payload['publisherRevision']
        self.client.record['prerelease'] = True
        with self.assertRaises(ValueError):
            release.live_publication(self.client, payload)

    def test_publication_formats_channels_and_calver_cannot_be_mixed(self):
        with self.assertRaises(ValueError):
            release.finite_candidate(self.candidate, 'v2026.12.24.1')
        for tag in (None, 'v2026.02.29.1', 'v2026.12.24.0', 'v2026.12.24.01',
                    'v2026.12.24.1-rc.2', 'finite-gnome-pilot-84-2', 'v2026.12.24.1/../../other'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                release.finite_candidate({**self.candidate, 'nativeImage': release.FINITE_IMAGE}, tag)
        self.finite('v2026.12.24.1-rc.1')
        payload = self.stage()
        for key, value in [('compatibility', 'finite-2'), ('nativeImage', release.PILOT_IMAGE),
                           ('schema', 2), ('kind', release.KIND), ('tag', 'v2026.12.24.1'),
                           ('channel', 'stable'), ('tag', 'finite-gnome-pilot-84-2')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                release.validate_publication({**payload, key: value})
        wrong = deepcopy(payload)
        next(a for a in wrong['assets'] if a['name'].endswith('part00'))['name'] = release.ISO + '.part00'
        with self.assertRaises(ValueError):
            release.validate_publication(wrong)

    def test_exact_draft_and_receipt_can_be_finalized_only_after_staging(self):
        payload = self.stage()
        self.assertTrue(self.client.record['draft'])
        self.assertEqual(self.client.creations[0]['make_latest'], 'false')
        self.assertIn(f"/blob/{self.publisher['publisherRevision']}/docs/dakota-physical-pilot.md",
                      self.client.creations[0]['body'])
        notes = self.client.creations[0]['body']
        self.assertIn('sudo /etc/finite-nix/select-provider community', notes)
        self.assertIn('finite-gnome-dakota-84-2.iso', notes)
        self.assertIn('/actions/runs/84)', notes)
        self.assertNotIn('nix-provisioning.tar.gz', notes)
        self.assertEqual(payload['schema'], 2)
        self.assertEqual(payload['tag'], 'finite-gnome-pilot-84-2')
        self.assertEqual([item['name'] for item in payload['assets']], sorted(self.files))
        self.assertEqual(self.receipt.read_bytes(), self.client.uploaded[release.PUBLICATION_ASSET])
        self.assertEqual(self.receipt.read_bytes(), release.publication_bytes(payload))
        self.assertTrue(self.receipt.read_bytes().endswith(b'}\n'))
        self.assertNotIn(release.PUBLICATION_ASSET, [item['name'] for item in payload['assets']])
        with self.assertRaises(ValueError):
            release.live_publication(self.client, payload)
        self.client.uncertain_promotion = True
        item = release.finalize(self.client, payload, recheck=self.recheck)
        self.assertTrue(item['immutable'])
        self.assertEqual(self.client.tag, self.candidate['qualificationMerge'])
        self.assertEqual(self.stage({**self.publisher, 'publisherRun': 92, 'publisherAttempt': 2}), payload)
        self.assertEqual(release.finalize(self.client, payload, recheck=self.recheck), item)
        self.recheck.assert_called_once_with(payload)
        self.assertEqual(self.client.promotions, [(self.client.id, True)])
        self.assertEqual(len(self.client.creations), 1)

    def test_failed_recheck_never_promotes_and_a_retry_rechecks_the_unchanged_draft(self):
        payload = self.stage()
        self.recheck.side_effect = RuntimeError('qualification changed')
        with self.assertRaisesRegex(RuntimeError, 'qualification changed'):
            release.finalize(self.client, payload, recheck=self.recheck)
        self.assertTrue(self.client.record['draft'])
        self.assertEqual(self.client.promotions, [])
        self.recheck.side_effect = None
        release.finalize(self.client, payload, recheck=self.recheck)
        self.assertEqual(self.recheck.call_count, 2)
        self.assertEqual(self.client.promotions, [(self.client.id, True)])

    def test_assets_are_checked_again_after_external_qualification_checks(self):
        payload = self.stage()
        self.recheck.side_effect = lambda _: self.client.inventory.pop('SHA256SUMS')
        with self.assertRaises(ValueError):
            release.finalize(self.client, payload, recheck=self.recheck)
        self.assertTrue(self.client.record['draft'])
        self.assertEqual(self.client.promotions, [])

    def test_historical_publication_keeps_its_exact_inventory(self):
        payload = self.stage()
        kit = {'name': 'nix-provisioning.tar.gz', 'id': 9000, 'size': 3, 'sha256': digest(b'kit')}
        legacy = {**payload, 'schema': 1, 'assets': [*payload['assets'], kit]}
        self.assertEqual(release.validate_publication(legacy), legacy)
        for wrong in ({**legacy, 'schema': 2}, {**payload, 'schema': 1}):
            with self.assertRaisesRegex(ValueError, 'invalid asset inventory'):
                release.validate_publication(wrong)
        with self.assertRaisesRegex(ValueError, 'legacy Dakota pilot draft'):
            release.finalize(self.client, legacy, recheck=self.recheck)
        self.assertEqual(self.client.promotions, [])
        self.client.record.update(draft=False, immutable=True)
        self.client.tag = legacy['qualificationMerge']
        self.client.inventory[kit['name']] = {'id': kit['id'], 'name': kit['name'], 'state': 'uploaded',
                                              'digest': kit['sha256'], 'size': kit['size']}
        receipt = release.publication_bytes(legacy)
        self.client.inventory[release.PUBLICATION_ASSET].update(digest=digest(receipt), size=len(receipt))
        self.assertEqual(release.live_publication(self.client, legacy)['id'], legacy['releaseId'])
        self.client.inventory[kit['name']]['digest'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'asset differs'):
            release.live_publication(self.client, legacy)

    def test_separate_kit_never_staged_in_new_publication(self):
        (self.directory / 'nix-provisioning.tar.gz').write_bytes(b'kit')
        with self.assertRaisesRegex(ValueError, 'unexpected asset inventory'):
            self.stage()
        self.assertEqual(self.client.creations, [])

    def test_resumes_matching_draft_after_an_ambiguous_creation_and_failed_upload(self):
        self.client.uncertain_creation = True
        self.client.uncertain_upload = release.ISO + '.part00'
        self.client.fail_upload = release.ISO + '.part01'
        with self.assertRaisesRegex(RuntimeError, 'temporary upload error'):
            self.stage()
        self.assertTrue(self.client.record['draft'])
        self.assertFalse(self.receipt.exists())
        original_ids = {name: item['id'] for name, item in self.client.inventory.items()}
        self.client.fail_upload = None
        payload = self.stage({**self.publisher, 'publisherAttempt': 2})
        self.assertEqual(payload['publisherAttempt'], 1)
        self.assertEqual(len(self.client.creations), 1)
        self.assertEqual({name: self.client.inventory[name]['id'] for name in original_ids}, original_ids)
        self.assertEqual(self.client.promotions, [])

    def test_mismatched_or_placeholder_assets_prevent_promotion(self):
        payload = self.stage()
        name = release.ISO + '.part00'
        original = self.client.inventory[name].copy()
        for changes in ({'digest': '0' * 64}, {'id': 999}, {'state': 'starter', 'size': 0, 'digest': None}):
            self.client.inventory[name] = original | changes
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                release.finalize(self.client, payload, recheck=self.recheck)
        self.client.inventory[name] = original
        self.client.inventory['extra.txt'] = {**original, 'id': 999}
        with self.assertRaises(ValueError):
            release.finalize(self.client, payload, recheck=self.recheck)
        self.assertTrue(self.client.record['draft'])
        self.assertEqual(self.client.promotions, [])

    def test_changed_draft_notes_or_tag_target_prevent_promotion(self):
        payload = self.stage()
        body = self.client.record['body']
        self.client.record['body'] = 'Changed instructions\n' + body
        with self.assertRaisesRegex(ValueError, 'draft identity or reserved tag changed'):
            release.finalize(self.client, payload, recheck=self.recheck)
        self.client.record['body'] = body
        self.client.tag = '0' * 40
        with self.assertRaisesRegex(ValueError, 'draft identity or reserved tag changed'):
            release.finalize(self.client, payload, recheck=self.recheck)
        self.assertEqual(self.client.promotions, [])

    def test_retries_only_verified_zero_byte_placeholders_for_products_and_receipt(self):
        name = release.ISO + '.part00'
        self.client.starters = {name: 1, release.PUBLICATION_ASSET: 2}
        with self.assertRaisesRegex(ValueError, 'did not retain the uploaded Dakota pilot asset'):
            self.stage()
        placeholder = self.client.inventory[release.PUBLICATION_ASSET].copy()
        self.assertEqual([name for name, _ in self.client.removed], [name, release.PUBLICATION_ASSET])
        self.assertTrue(release.starter_asset(placeholder))
        self.assertNotIn(placeholder['id'], {asset_id for _, asset_id in self.client.removed})
        self.assertFalse(self.receipt.exists())
        payload = self.stage()
        self.assertEqual(self.client.removed[-1], (release.PUBLICATION_ASSET, placeholder['id']))
        release.finalize(self.client, payload, recheck=self.recheck)

    def test_changed_nonempty_and_public_placeholders_are_preserved(self):
        name = release.ISO + '.part00'
        self.client.starters[name] = 2
        with self.assertRaises(ValueError):
            self.stage()
        placeholder = self.client.inventory[name]
        initial = self.client.removed.copy()
        self.client.changed_asset = placeholder['id']
        with self.assertRaisesRegex(ValueError, 'placeholder changed'):
            self.stage()
        self.client.changed_asset = None
        placeholder['size'] = 1
        with self.assertRaisesRegex(ValueError, 'differs or is incomplete'):
            self.stage()
        placeholder['size'] = 0
        self.client.record.update(draft=False, immutable=True)
        with self.assertRaisesRegex(ValueError, 'has no canonical publication receipt'):
            self.stage()
        self.assertEqual(self.client.inventory[name], placeholder)
        self.assertEqual(self.client.removed, initial)

    def test_malformed_products_and_existing_orphan_tag_never_create_a_release(self):
        part = release.ISO + '.part01'
        (self.directory / part).write_bytes(b'xyz')
        with self.assertRaisesRegex(ValueError, 'differs from its qualified input'):
            self.stage()
        (self.directory / part).write_bytes(self.files[part])
        self.client.tag = self.candidate['qualificationMerge']
        with self.assertRaisesRegex(ValueError, 'already reserved without a release'):
            self.stage()
        self.assertEqual(self.client.creations, [])

    def test_public_inventory_and_exact_404_are_checked_independently_of_mutable_notes(self):
        payload = self.stage()
        release.finalize(self.client, payload, recheck=self.recheck)
        self.client.record['body'] = 'Edited release notes'
        self.assertEqual(release.live_publication(self.client, payload)['id'], payload['releaseId'])
        self.client.inventory[release.PUBLICATION_ASSET]['digest'] = '8' * 64
        with self.assertRaises(ValueError):
            release.live_publication(self.client, payload, missing=True)
        self.client.record = None
        self.assertIsNone(release.live_publication(self.client, payload, missing=True))


if __name__ == '__main__':
    unittest.main()
