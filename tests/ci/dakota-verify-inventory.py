"""Check downloaded GNOME artifacts without access to GitHub, a registry or a scanner."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import runpy
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_release_transport as transport
import dakota_verify_inventory as verifier
import impact

ORIGIN = runpy.run_path(str(ROOT / 'tests/ci/dakota-native-origin.py'))
VENDOR = runpy.run_path(str(ROOT / 'tests/ci/dakota-vendor-inventory.py'))
DIGEST = ORIGIN['DIGEST']
WHEN = datetime(2025, 1, 1, tzinfo=timezone.utc)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return json.dumps(value).encode()


def pilot():
    _, names = transport.asset_names(7)
    return dict(schema=2, kind=transport.KIND, releaseId=8, tag='finite-gnome-pilot-123-1',
                producerRun=123, producerAttempt=1, qualificationPr=42, sourceRevision='a' * 40,
                qualificationMerge='b' * 40, isoSize=7, isoSha256='0' * 64, baseManifest=DIGEST,
                updateManifest='sha256:' + '1' * 64, baseRelease='stable-20261217',
                pilotArtifactId=1, pilotArtifactDigest='sha256:' + '2' * 64,
                evidenceArtifactId=2, evidenceArtifactDigest='sha256:' + '3' * 64,
                publisherRun=21, publisherAttempt=1, publisherRevision='c' * 40, qualificationSha256='4' * 64,
                assets=[dict(name=name, id=i, size=7, sha256='4' * 64) for i, name in enumerate(names, 1)])


def finite(tag='v2026.12.24.1'):
    publication = {**pilot(), 'tag': tag, 'schema': 3, 'kind': transport.FINITE_KIND,
                   'nativeImage': transport.FINITE_IMAGE, 'channel': transport.release_channel(tag),
                   'compatibility': transport.COMPATIBILITY}
    for item in publication['assets']:
        item['name'] = item['name'].replace(transport.ISO, transport.FINITE_ISO)
    return publication


class OfflineInventory(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive, self.publication = directory / 'raw.zip', directory / 'pilot.json'
        self.pilot = pilot()
        self.publication.write_bytes(transport.publication_bytes(self.pilot))
        self.binding = {'release': self.pilot['tag'], 'qualificationMerge': self.pilot['qualificationMerge']}
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('Unexpected subprocess')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('Unexpected network access')))

    def origin(self, **observations):
        catalog = ORIGIN['catalog']()
        catalog['source'].update(name=verifier.IMAGE, version=DIGEST)
        package = ORIGIN['PACKAGE']
        root = dict(name=verifier.IMAGE, SPDXID='SPDXRef-root', primaryPackagePurpose='CONTAINER',
                    versionInfo=DIGEST, checksums=[dict(algorithm='SHA256', checksumValue=DIGEST[7:])])
        spdx = dict(SPDXID='SPDXRef-DOCUMENT', spdxVersion='SPDX-2.3', name=verifier.IMAGE,
                    packages=[root, dict(name=package['name'], versionInfo=package['version'],
                                         SPDXID='SPDXRef-Package-example-' + package['id'])],
                    relationships=[dict(spdxElementId='SPDXRef-DOCUMENT', relationshipType='DESCRIBES',
                                        relatedSpdxElement=root['SPDXID'])])
        scan = ORIGIN['grype'](WHEN)
        scan.update(observations)
        index = verifier.triage.indexed_packages(catalog, DIGEST)
        report = verifier.triage.summarize(scan, DIGEST, index, WHEN)
        files = {'sbom.syft.json': encoded(catalog), 'sbom.spdx.json': encoded(spdx),
                 'vulnerabilities.json': encoded(scan)}
        files['inventory.json'] = encoded(dict(**self.binding, schema=2, image=verifier.IMAGE + '@' + DIGEST,
                                               triage=report, packages=1, sha256={k: sha(v) for k, v in files.items()}))
        return files

    def vendor(self):
        raw = encoded(VENDOR['inventory']())
        receipt = dict(**self.binding, schema=1, scope='buildstream-dependencies', authorizesPublication=False,
                       nativeDigest=DIGEST, image=verifier.vendor.VENDOR + '@' + VENDOR['PIN']['digest'],
                       revision=VENDOR['PIN']['revision'], manifestDigest='sha256:' + '5' * 64,
                       sha256=sha(raw), packages=5, elements=3, sources=2, versions={'linux': '7.3.9'})
        return {'vendor-inventory.json': encoded(receipt), 'vendor.spdx.json': raw}

    def pack(self, files):
        with zipfile.ZipFile(self.archive, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, raw in files.items():
                archive.writestr(name, raw)
        return 'sha256:' + sha(self.archive.read_bytes())

    def verify(self, files, kind='origin'):
        return verifier.verify(kind, self.archive, self.pack(files), self.publication)

    def test_historical_origin_and_vendor_receipts_recompute_without_online_checks(self):
        origin = self.verify(self.origin())
        self.assertEqual(origin['packages'], 1)
        self.assertEqual(origin['scannedAt'], WHEN.isoformat())
        vendor = self.verify(self.vendor(), 'vendor')
        self.assertEqual(vendor['sources'], 2)
        for result in (origin, vendor):
            self.assertEqual(result['nativeDigest'], DIGEST)
            self.assertFalse(result['authorizesPublication'])

    def test_schema_three_inventory_requires_the_new_signed_image_despite_same_manifest(self):
        publication = finite()
        self.publication.write_bytes(transport.publication_bytes(publication))
        self.binding['release'] = publication['tag']
        with self.assertRaisesRegex(ValueError, 'Syft source'):
            self.verify(self.origin())
        with patch.object(verifier, 'IMAGE', transport.FINITE_IMAGE):
            catalog = self.origin()
        result = self.verify(catalog)
        self.assertEqual(result['release'], publication['tag'])
        self.assertEqual(result['nativeDigest'], publication['baseManifest'])
        self.assertFalse(result['authorizesPublication'])
        self.assertEqual(self.verify(self.vendor(), 'vendor')['sources'], 2)

    def test_critical_summary_counts_only_active_matches_and_preserves_distinct_ids(self):
        direct = {'artifact': ORIGIN['PACKAGE'].copy(), 'matchDetails': [{'type': 'exact-direct-match'}],
                  'vulnerability': {'id': 'GO-2026-1111', 'severity': 'Critical'},
                  'relatedVulnerabilities': [{'id': 'CVE-2026-1111'}, {'id': 'CVE-2026-1111'}]}
        cpe = {'artifact': ORIGIN['PACKAGE'].copy(), 'matchDetails': [{'type': 'cpe-match'}],
               'vulnerability': {'id': 'CVE-2026-1111', 'severity': 'Critical'}}
        high = {**cpe, 'vulnerability': {'id': 'CVE-2026-2222', 'severity': 'High'}}
        files = self.origin(matches=[direct, high, cpe, direct], ignoredMatches=[cpe])
        digest = self.pack(files)
        default = verifier.verify('origin', self.archive, digest, self.publication)
        args = ['verify', 'origin', str(self.archive), '--digest', digest, '--publication',
                str(self.publication), '--critical-summary']
        with patch.object(sys, 'argv', args), redirect_stdout(io.StringIO()) as output:
            verifier.main()
        result = json.loads(output.getvalue())
        self.assertEqual(result.pop('criticalSummary'), {
            'instances': 3, 'packages': 1, 'byAdvisory': [
                {'id': 'CVE-2026-1111', 'instances': 1, 'packages': 1, 'cpeOnly': 1, 'relatedCves': []},
                {'id': 'GO-2026-1111', 'instances': 2, 'packages': 1, 'cpeOnly': 0,
                 'relatedCves': ['CVE-2026-1111']}]})
        self.assertEqual(result, default)
        self.assertEqual(default['matches'], 4)
        self.assertFalse(default['authorizesPublication'])

    def test_critical_summary_distinguishes_packages_with_the_same_name_and_version(self):
        def match(key, related):
            return {'artifact': dict(ORIGIN['PACKAGE'], id=key),
                    'matchDetails': [{'type': 'cpe-match'}, {'type': 'exact-direct-match'}],
                    'vulnerability': {'id': 'GO-2026-1111', 'severity': 'Critical'},
                    'relatedVulnerabilities': related}

        observations = [match('a', [{'id': 'CVE-2026-9999'}, {'id': 'other'}]), match('b', None),
                        match('c', [{'id': 'CVE-2026-1111'}])]
        result = verifier.critical_summary({'matches': observations})
        self.assertEqual(verifier.critical_summary({'matches': list(reversed(observations))}), result)
        self.assertEqual(result['packages'], 3)
        self.assertEqual(result['byAdvisory'], [{'id': 'GO-2026-1111', 'instances': 3, 'packages': 3,
                                                 'cpeOnly': 0, 'relatedCves': ['CVE-2026-1111', 'CVE-2026-9999']}])

    def test_summary_requires_verified_origin_and_handles_zero_matches(self):
        files = self.origin()
        result = verifier.verify('origin', self.archive, self.pack(files), self.publication, critical=True)
        self.assertEqual(result['criticalSummary'], {'instances': 0, 'packages': 0, 'byAdvisory': []})
        with self.assertRaisesRegex(ValueError, 'origin inventory'):
            verifier.verify('vendor', self.archive, self.pack(self.vendor()), self.publication, critical=True)
        receipt = json.loads(files['inventory.json'])
        receipt['triage']['matches']['instances'] = 1
        files['inventory.json'] = encoded(receipt)
        with patch.object(verifier, 'critical_summary', side_effect=AssertionError('Unverified summary')):
            with self.assertRaisesRegex(ValueError, 'receipt differs'):
                verifier.verify('origin', self.archive, self.pack(files), self.publication, critical=True)

    def test_early_schema_two_requires_the_complete_original_summary(self):
        files = self.origin()
        receipt = json.loads(files['inventory.json'])
        report = receipt['triage']
        del report['distroIdentified']
        with self.assertRaises(ValueError):
            self.verify({**files, 'inventory.json': encoded(receipt)})
        for group in ('matches', 'ignoredMatches'):
            del report[group]['cpeOnly']
        self.assertEqual(self.verify({**files, 'inventory.json': encoded(receipt)})['matches'], 0)

    def test_replacement_archive_fails_before_parsing_and_wrong_kind_is_rejected(self):
        digest = self.pack(self.origin())
        self.pack(self.vendor())
        with patch.object(zipfile, 'ZipFile', side_effect=AssertionError('Parsed before digest')):
            for value in (digest, digest[7:], '', 'sha256:' + 'X' * 64):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    verifier.verify('vendor', self.archive, value, self.publication)
        with self.assertRaises(ValueError):
            self.verify(self.vendor())

    def test_rejects_noncanonical_publication_and_different_pilot(self):
        for value in (encoded(self.pilot), transport.publication_bytes(dict(self.pilot, qualificationMerge='d' * 40)),
                      transport.publication_bytes(dict(self.pilot, baseManifest='sha256:' + 'd' * 64)),
                      transport.publication_bytes(dict(self.pilot, producerRun=888, tag='finite-gnome-pilot-888-1'))):
            self.publication.write_bytes(value)
            for kind in ('origin', 'vendor'):
                with self.subTest(kind=kind), self.assertRaises(ValueError):
                    self.verify(getattr(self, kind)(), kind)

    def test_extra_missing_traversal_symlink_oversized_and_duplicate_json_fail(self):
        files = self.vendor()
        link = zipfile.ZipInfo('vendor.spdx.json')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for name in ('../vendor.spdx.json', 'other.json', link):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.verify({'vendor-inventory.json': files['vendor-inventory.json'], name: b'{}'}, 'vendor')
        for altered in ({**files, 'extra': b'x'}, {'vendor.spdx.json': b'{}'},
                        {**files, 'vendor-inventory.json': b'x' * (1024**2 + 1)},
                        {**files, 'vendor-inventory.json': b'{"schema":1,"schema":1}'}):
            with self.assertRaises(ValueError):
                self.verify(altered, 'vendor')
        with self.assertRaises(ValueError):
            self.verify({**files, 'vendor.spdx.json': files['vendor.spdx.json'] + b' '}, 'vendor')

    def test_rehashed_origin_mismatches_do_not_pass(self):
        for filename, path, value in (
                ('inventory.json', 'packages', True), ('inventory.json', 'triage.matches.instances', 1),
                ('sbom.syft.json', 'source.metadata.manifest', 'AA=='),
                ('sbom.spdx.json', 'packages.0.versionInfo', 'other'),
                ('sbom.spdx.json', 'packages.1.name', 'other'),
                ('vulnerabilities.json', 'descriptor.db.providers.kev.captured', '2024-01-01T00:00:00Z'),
                ('vulnerabilities.json', 'source.target.manifestDigest', 'sha256:' + '9' * 64)):
            files = self.origin()
            doc = json.loads(files[filename])
            target = doc
            *parents, key = path.split('.')
            for part in parents:
                target = target[int(part) if isinstance(target, list) else part]
            target[key] = value
            files[filename] = encoded(doc)
            if filename != 'inventory.json':
                receipt = json.loads(files['inventory.json'])
                receipt['sha256'][filename] = sha(files[filename])
                files['inventory.json'] = encoded(receipt)
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.verify(files)

    def test_vendor_summary_identity_scope_and_counts_are_bound(self):
        files = self.vendor()
        receipt = json.loads(files['vendor-inventory.json'])
        for field, value in (('authorizesPublication', 0), ('revision', '0' * 40), ('sources', 99),
                             ('scope', 'installed'), ('image', 'other'), ('manifestDigest', 'mutable')):
            files['vendor-inventory.json'] = encoded({**receipt, field: value})
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.verify(files, 'vendor')

    def test_offline_verifier_is_not_an_image_input(self):
        self.assertEqual(impact.product_plan(['scripts/ci/dakota_verify_inventory.py']),
                         {'checks': True, 'nix': False, 'profiles': []})
        self.assertIn('python3 tests/ci/dakota-verify-inventory.py', (ROOT / 'lib/bluebuild-checks.nix').read_text())


if __name__ == '__main__':
    unittest.main()
