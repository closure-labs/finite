"""Exercise canonical Finite admission with synthetic signed-origin and Actions inputs."""
from base64 import b64encode
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_native_origin as origin
import dakota_security as gate

fixture = runpy.run_path(str(ROOT / 'tests/ci/dakota-native-origin.py'))
WHEN = datetime(2025, 1, 1, tzinfo=timezone.utc)
STAMP = '2025-01-01T00:00:00Z'
FOUNDATION = '1' * 40
LOCATION = {'layerID': 'sha256:' + '2' * 64, 'path': '/example'}


class CandidateSecurity(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('Unexpected subprocess')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('Unexpected network')))
        self.log = self.enterContext(redirect_stdout(io.StringIO()))
        self.pin = dict(fixture['PIN'], nativeImage=gate.IMAGE)
        self.sbom = fixture['catalog']()
        self.sbom['descriptor']['version'] = '1.44.0'
        self.sbom['artifacts'][0].update(locations=[LOCATION.copy()], metadata={'example': 'version'})
        self.sbom['files'] = [dict(location=LOCATION.copy(), digests=[dict(algorithm='sha256', value='a' * 64)])]
        self.scan = fixture['grype'](WHEN)
        self.set_layers([LOCATION['layerID']])
        self.policy = {'schema': 1, 'dispositions': []}
        self.match = dict(artifact=dict(fixture['PACKAGE'], locations=[LOCATION.copy()]),
                          matchDetails=[dict(type='cpe-match')],
                          vulnerability=dict(id='example-advisory', severity='Critical'))

    def set_layers(self, layers):
        config = gate.canonical(dict(rootfs=dict(type='layers', diff_ids=layers)))
        image = 'sha256:' + gate.sha(config)
        manifest = gate.canonical(dict(schemaVersion=2, config=dict(digest=image, size=len(config))))
        digest = 'sha256:' + gate.sha(manifest)
        self.sbom['source']['metadata'].update(imageID=image, manifestDigest=digest,
                                                config=b64encode(config).decode(), manifest=b64encode(manifest).decode())
        self.pin['nativeDigest'] = self.scan['source']['target']['manifestDigest'] = digest

    def assess(self, now=WHEN):
        return gate.assess(self.sbom, self.scan, self.pin, FOUNDATION, self.policy, now)

    def review(self):
        self.scan['matches'] = [self.match]
        evidence, = self.assess()['evidenceSha256']
        self.assertRegex(evidence, '^[0-9a-f]{64}$')
        self.policy['dispositions'].append(dict(evidenceSha256=evidence, status='not_affected',
                                               justification='vulnerable_code_not_present',
                                               expiresAt='2025-01-02T00:00:00Z', analysis='Synthetic fixture only'))

    def test_critical_and_kev_including_suppressions_and_aliases_block_without_leaking_matches(self):
        gate.check(self.assess())
        for key in ('matches', 'ignoredMatches'):
            for alias in (False, True):
                for entry in (self.match['vulnerability'], dict(id='example-kev', severity='Low', knownExploited=[{}])):
                    finding = dict(self.match, vulnerability=entry)
                    if alias:
                        finding.update(vulnerability=dict(id='example', severity='High'), relatedVulnerabilities=[entry])
                    with patch.dict(self.scan, {key: [finding]}), self.assertRaisesRegex(ValueError, 'Unresolved'):
                        gate.check(self.assess())
        self.assertNotIn('example', self.log.getvalue())

    def test_review_requires_the_same_advisory_metadata_location_hash_and_inputs(self):
        self.review()
        gate.check(self.assess())
        package = self.sbom['artifacts'][0]
        for target, change in [(self.match['vulnerability'], dict(id='another')),
                               (self.match['vulnerability'], dict(knownExploited=[{}])),
                               (package, dict(metadata={'example': 'changed'})),
                               (package, dict(locations=[dict(LOCATION, path='/other')])),
                               (self.sbom['files'][0]['digests'][0], dict(value='c' * 64)),
                               (self.sbom, dict(files=[])), (self.pin, dict(digest='sha256:' + '9' * 64))]:
            with patch.dict(target, change), self.assertRaisesRegex(ValueError, 'Unresolved'):
                gate.check(self.assess())
        with self.assertRaisesRegex(ValueError, 'Unresolved'):
            gate.check(gate.assess(self.sbom, self.scan, self.pin, '9' * 40, self.policy, WHEN))

    def test_only_first_observed_dates_can_drift_in_fix_evidence(self):
        seen = dict(kind='first-observed', date='2024-12-20', version='1.2')
        advisory = dict(seen, kind='advisory')
        release = dict(seen, kind='release')
        fix = dict(state='fixed', versions=['1.2'], available=[seen, advisory, release])
        alias = dict(seen)
        self.match['vulnerability']['fix'] = fix
        self.match['relatedVulnerabilities'] = [dict(id='alias', severity='High', fix=dict(available=[alias]))]
        self.review()
        seen['date'], alias['date'] = '2024-12-21', '2024-12-19'
        raw = deepcopy(self.match)
        gate.check(self.assess())
        self.assertEqual(self.match, raw)
        for item, change in [(seen, dict(version='1.3')), (seen, dict(kind='release')),
                             (seen, dict(extra=True)), (release, dict(date='2024-12-21')),
                             (advisory, dict(date='2024-12-19')), (alias, dict(version='1.3')),
                             (fix, dict(state='unknown')), (fix, dict(versions=['1.3'])),
                             (fix, dict(available=[advisory, release]))]:
            with self.subTest(change=change), patch.dict(item, change), self.assertRaisesRegex(ValueError, 'Unresolved'):
                gate.check(self.assess())
        for invalid in (None, '2024-02-30', '20241220', '2024-12-20T20:00:00Z', {'other': True}):
            with self.subTest(invalid=invalid), patch.dict(seen, date=invalid), self.assertRaises(ValueError):
                self.assess()
        for field in ('date', 'version'):
            with patch.dict(seen), self.assertRaises(ValueError):
                del seen[field]
                self.assess()

    def test_missing_syft_version_rejects_even_an_empty_report(self):
        for version in (None, '', '  ', 1):
            with patch.dict(self.sbom['descriptor'], version=version), self.assertRaisesRegex(ValueError, 'Syft'):
                self.assess()
        del self.sbom['descriptor']['version']
        with self.assertRaisesRegex(ValueError, 'Syft'):
            self.assess()

    def assert_unreviewable(self):
        result = self.assess()
        self.assertEqual(result['evidenceSha256'], [None])
        self.assertEqual(result['blocked'], 1)
        with self.assertRaisesRegex(ValueError, 'Unresolved'):
            gate.check(result)

    def test_agreeing_scanners_cannot_supply_a_layer_absent_from_the_bound_config(self):
        self.scan['matches'] = [self.match]
        for layers in (None, [], LOCATION['layerID'], ['sha256:' + '3' * 64], [LOCATION['layerID'], 'malformed']):
            self.set_layers(layers)
            self.assert_unreviewable()

    def test_missing_file_evidence_cannot_be_reviewed(self):
        self.scan['matches'] = [self.match]
        for fields in (dict(location=None), dict(location={}), dict(digests=None)):
            with patch.dict(self.sbom['files'][0], fields):
                self.assert_unreviewable()

    def test_location_sets_must_agree_and_valid_fingerprints_keep_syft_order(self):
        self.scan['matches'] = [self.match]
        package = self.sbom['artifacts'][0]
        other = dict(LOCATION, path='/another')
        package['locations'].append(other)
        self.sbom['files'].append(dict(location=other, digests=[dict(algorithm='sha256', value='b' * 64)]))
        artifact = self.match['artifact']
        for locations in (None, [], [LOCATION], [LOCATION, other, dict(LOCATION, path='/third')],
                          [other, dict(LOCATION, layerID='sha256:' + '3' * 64)], [other, {}]):
            with patch.dict(artifact, locations=locations):
                self.assert_unreviewable()
        artifact['locations'] = [other, LOCATION]
        inputs = dict(pins=gate.scope(self.pin, FOUNDATION), syft=self.sbom['descriptor']['version'],
                      grype=self.scan['descriptor']['version'])
        original = dict(inputs=inputs, component=package, fileSha256=['a' * 64, 'b' * 64],
                        match=dict(self.match, relatedVulnerabilities=[]))
        self.assertEqual(self.assess()['evidenceSha256'], [gate.sha(gate.canonical(original))])
        del artifact['locations']
        self.assert_unreviewable()

    def test_no_permanent_duplicate_unbounded_or_blanket_exceptions(self):
        self.review()
        item, = self.policy['dispositions']
        for change in (dict(evidenceSha256='*'), dict(expiresAt=STAMP), dict(status='accepted'),
                       dict(analysis=' '), dict(expiresAt='2030-01-01T00:00:00Z')):
            with patch.dict(item, change), self.assertRaises(ValueError):
                self.assess()
        self.policy['dispositions'].append(deepcopy(item))
        with self.assertRaises(ValueError):
            self.assess()

    def test_fresh_at_scan_and_decision_time(self):
        self.assess(WHEN + timedelta(hours=24))
        for offset in (timedelta(hours=24, seconds=1), -timedelta(minutes=6)):
            with self.assertRaises(ValueError):
                self.assess(WHEN + offset)
        for provider in self.scan['descriptor']['db']['providers'].values():
            with patch.dict(provider, captured=(WHEN - timedelta(hours=47)).isoformat()):
                self.assess()
                with self.assertRaises(ValueError):
                    self.assess(WHEN + timedelta(hours=2))

    def test_activation_deadline_tracks_the_oldest_feed_or_first_review_to_expire(self):
        self.assertEqual(self.assess()['expiresAt'], (WHEN + timedelta(hours=24)).isoformat())
        self.scan['descriptor']['db']['providers']['kev']['captured'] = (WHEN - timedelta(hours=47)).isoformat()
        self.assertEqual(self.assess()['expiresAt'], (WHEN + timedelta(hours=1)).isoformat())
        self.review()
        self.policy['dispositions'][0]['expiresAt'] = '2025-01-01T00:02:00Z'
        self.assertEqual(self.assess()['expiresAt'], '2025-01-01T00:02:00+00:00')

    def test_incomplete_or_wrong_scanner_input_fails_closed(self):
        self.scan['matches'] = [self.match]
        for target, change in [(self.pin, dict(nativeImage=origin.IMAGE)),
                               (self.sbom['source']['metadata'], dict(manifestDigest='other')),
                               (self.scan['source']['target'], dict(manifestDigest='other')),
                               (self.scan['descriptor']['db']['status'], dict(valid=False)),
                               (self.match['vulnerability'], dict(knownExploited=False))]:
            with patch.dict(target, change), self.assertRaises(ValueError):
                self.assess()

    def test_signed_rescan_checks_the_candidate_before_scanning_immutable_bytes(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (directory / 'sources').mkdir()
        (directory / 'sources/dakota.json').write_bytes(gate.canonical(self.pin))
        self.enterContext(patch.object(gate, 'ROOT', directory))
        args = dict(action='signed', run=1, attempt=2, pr=3, output=directory / 'scan')
        with patch.object(origin, 'verify_candidate', create=True, side_effect=ValueError('Unsigned')), \
                self.assertRaisesRegex(ValueError, 'Unsigned'):
            gate.execute(**args)
        with patch.object(origin, 'verify_candidate', create=True) as verified, \
                patch.dict(os.environ, GH_TOKEN='synthetic'), \
                patch.object(subprocess, 'run', side_effect=TimeoutError) as syft, self.assertRaises(TimeoutError):
            gate.execute(**args)
        self.assertEqual(verified.call_args.args[:2], (self.pin, (1, 2, 3)))
        catalog, = [call for call in syft.call_args_list if call.args[0][0] == 'syft']
        self.assertEqual(catalog.args[0][2], 'registry:' + gate.IMAGE + '@' + self.pin['nativeDigest'])
        for call in syft.call_args_list:
            self.assertNotIn('GH_TOKEN', call.kwargs['env'])

    def test_security_artifact_matches_exact_preparation_step_bytes_and_attempt(self):
        producer = gate.candidate.Origin(123, 3, 4, 'b' * 40, 'fix/dakota-qualification/test', 'c' * 40)
        names = ['Prepare verified Dakota validation inputs', 'Retain Finite security evidence',
                 'Retain prepared Dakota validation inputs']
        job = dict(started_at=STAMP, completed_at=STAMP,
                   steps=[dict(name=n, status='completed', conclusion='success', started_at=STAMP,
                               completed_at=STAMP) for n in names])
        files = {gate.CATALOG: gate.canonical(self.sbom), gate.SCAN: gate.canonical(self.scan)}
        receipt = dict(self.assess(), revision=producer.revision, run=123, attempt=2,
                       sha256={key: gate.sha(raw) for key, raw in files.items()})
        files[gate.RECEIPT] = gate.canonical(receipt)
        native = dict(id=123, head_sha=producer.revision, head_branch=producer.branch,
                      repository_id=gate.candidate.REPOSITORY_ID, head_repository_id=gate.candidate.REPOSITORY_ID)
        artifact = dict(name='finite-security-123-2', id=123, workflow_run=native, expired=False,
                        created_at=STAMP, expires_at='2099-01-01T00:00:00Z')

        def verify(**changes):
            data = io.BytesIO()
            with zipfile.ZipFile(data, 'w') as archive:
                for name, raw in files.items():
                    archive.writestr(name, raw)
            meta = dict(artifact, size_in_bytes=data.tell(), digest='sha256:' + gate.sha(data.getvalue()))
            meta.update(changes)

            def download(*_, stdout, **kwargs):
                stdout.write(data.getvalue())

            with patch.object(subprocess, 'run', side_effect=download):
                gate.verify_upload(job, [meta], producer, 2, self.pin, FOUNDATION, self.policy, WHEN)

        verify()
        for change in (dict(name='finite-security-123-3'), dict(expired=True), dict(digest='sha256:' + '9' * 64)):
            with self.assertRaises(ValueError):
                verify(**change)
        with patch.dict(job['steps'][1], conclusion='skipped'), self.assertRaises(ValueError):
            verify()
        with patch.dict(files, {gate.SCAN: files[gate.SCAN] + b' '}), self.assertRaisesRegex(ValueError, 'digest'):
            verify()
        for change in (dict(attempt=1), dict(revision='b' * 39), dict(blocked=1)):
            with patch.dict(files, {gate.RECEIPT: gate.canonical(dict(receipt, **change))}), self.assertRaises(ValueError):
                verify()


if __name__ == '__main__':
    unittest.main()
