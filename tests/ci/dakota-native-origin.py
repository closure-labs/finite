"""Exercise native image promotion using synthetic registry responses only."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import subprocess
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from threading import Barrier
import unittest
from unittest.mock import ANY, Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import dakota_native_origin as origin
import dakota_published_audit as audit
import dakota_release_transport as transport

IDS = 720, 2, 37
REVISION = 'b' * 40
CONFIG = b'{}'
IMAGE_ID = 'sha256:' + hashlib.sha256(CONFIG).hexdigest()
RAW = json.dumps({'schemaVersion': 2, 'config': {'digest': IMAGE_ID, 'size': len(CONFIG)}}).encode()
DIGEST = 'sha256:' + hashlib.sha256(RAW).hexdigest()
PIN = {'digest': 'sha256:' + 'a' * 64, 'nativeDigest': DIGEST, 'nativeImage': origin.IMAGE}
DISPATCH = {
    'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
    'GITHUB_REF': 'refs/heads/main', 'GITHUB_REF_PROTECTED': 'true',
    'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_WORKFLOW_REF': origin.WORKFLOW,
    'GITHUB_SHA': REVISION, 'GITHUB_ACTOR': 'tester', 'GH_TOKEN': 'fixture', 'RELEASE_TAG': 'v2026.12.24.1',
    'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'fixture', 'ACTIONS_ID_TOKEN_REQUEST_URL': 'fixture',
}


def synthetic_pool(*, max_workers, mp_context):
    # Only mocked operations run in threads. Real curl and ORAS need spawn.
    if max_workers != 2 or mp_context.get_start_method() != 'spawn':
        raise AssertionError('Public audits require two isolated workers')
    return ThreadPoolExecutor(max_workers=max_workers)


class NativeOriginTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, DISPATCH))
        self.public = origin.isolated_environment(self.work / 'public')
        self.client = Mock()
        self.pin = dict(PIN, nativeImage=origin.FINITE_IMAGE)
        self.commands = []
        self.signed = False
        self.manifest = RAW
        self.authenticated = False
        self.producer = self.enterContext(patch.object(origin.qualification, 'verify_producer',
                                                       return_value=(object(), {'dakota.json': self.pin})))
        self.enterContext(patch.object(origin.native_layer, 'build',
                                       side_effect=lambda _vendor, dest, *_: dest.touch()))
        self.enterContext(patch.object(origin.vendor_oci, 'extract_layout', return_value='oci:layout:candidate'))
        self.archive = self.enterContext(patch.object(origin.native_layer, 'verify', return_value=DIGEST))
        self.enterContext(patch.object(origin.subprocess, 'run', side_effect=self.registry))

    def registry(self, command, **options):
        self.commands.append(command)
        env = options['env']
        kind = command[:2]
        self.assertNotIn('GH_TOKEN', env)
        self.assertNotIn('fixture', command)
        self.assertEqual('ACTIONS_ID_TOKEN_REQUEST_TOKEN' in env, kind == ['cosign', 'sign'])
        self.assertEqual(options.get('input') is not None, kind == ['skopeo', 'login'])
        if kind == ['bash', 'scripts/dakota/upstream.sh']:
            self.assertEqual(command[2:4], ['base', '--archive'])
            Path(command[-1]).touch()
        elif kind == ['skopeo', 'login']:
            self.assertIn('--password-stdin', command)
            self.assertEqual(command[-1], 'ghcr.io')
            self.assertEqual(options['input'], b'fixture')
            self.authenticated = True
        elif kind == ['skopeo', 'copy']:
            self.assertTrue(self.authenticated)
            self.assertIn('--preserve-digests', command)
            self.assertEqual(command[-2], 'oci:layout:candidate')
            self.assertFalse((self.work / 'vendor.tar').exists())
            self.assertFalse((self.work / 'native.tar').exists())
        elif kind == ['skopeo', 'inspect']:
            self.assertEqual(env, self.public)
            self.assertIn('--no-creds', command)
            self.assertIn('--raw', command)
            return Mock(returncode=0, stdout=self.manifest)
        elif command[0] == 'cosign':
            self.assertIn('qualification=720/2/37', command)
            self.assertIn('vendor=' + PIN['digest'], command)
            self.assertEqual(command[-1], origin.FINITE_IMAGE + '@' + DIGEST)
            if command[1] == 'verify':
                self.assertEqual(env, self.public)
                self.assertIn('https://github.com/closure-labs/finite/.github/workflows/dakota-native-origin.yml@refs/heads/main', command)
                self.assertIn('https://token.actions.githubusercontent.com', command)
                return Mock(returncode=0 if self.signed else 1)
            self.assertEqual(command[1], 'sign')
            self.assertTrue(self.authenticated)
            self.signed = True
        else:
            self.fail('Unexpected external command')
        return Mock(returncode=0)

    def promote(self):
        origin.promote(self.client, IDS, REVISION, self.pin, self.work, self.public)

    def stable_writes(self):
        return [c for c in self.commands if c[:2] == ['skopeo', 'copy'] and c[-1].endswith(':stable')]

    def test_only_the_canonical_candidate_can_be_written(self):
        with self.assertRaisesRegex(ValueError, 'canonical'):
            origin.promote(self.client, IDS, REVISION, PIN, self.work, self.public)
        self.assertFalse(self.commands)
        self.promote()
        self.assertTrue(self.signed)
        self.assertEqual(self.producer.call_count, 2)
        self.assertFalse(self.stable_writes())
        expected = 'docker://' + origin.FINITE_IMAGE + ':candidate-' + DIGEST[7:]
        self.assertEqual([c[-1] for c in self.commands if c[:2] == ['skopeo', 'copy']], [expected])
        self.assertEqual([c[-1] for c in self.commands if c[:2] == ['skopeo', 'inspect']], [expected, expected])
        origin.verify_origin(self.pin, IDS, self.public)
        self.assertIn('docker://' + origin.FINITE_IMAGE + ':stable', self.commands[-2])

    def test_candidate_read_rejects_legacy_and_unbound_destinations(self):
        with self.assertRaises(ValueError):
            origin.verify_candidate(PIN, IDS, self.public)
        for tag, image in [('latest', origin.FINITE_IMAGE), ('stable', 'untrusted'),
                           ('candidate-' + '0' * 64, origin.FINITE_IMAGE)]:
            with self.assertRaises(ValueError):
                origin.verify_public_manifest(tag, DIGEST, self.public, image=image)
        self.assertEqual(self.commands, [])

    def test_protected_identity(self):
        with patch.object(origin.subprocess, 'check_output', return_value=REVISION) as check:
            self.assertEqual(origin.protected_revision(), REVISION)
            for key in ('GITHUB_ACTIONS', 'GITHUB_REPOSITORY', 'GITHUB_EVENT_NAME', 'GITHUB_REF',
                        'GITHUB_REF_PROTECTED', 'GITHUB_WORKFLOW_REF', 'GITHUB_SHA'):
                with self.subTest(key=key), patch.dict(os.environ, {key: 'unexpected'}), self.assertRaises(ValueError):
                    origin.protected_revision()
            check.return_value = 'c' * 40
            with self.assertRaises(ValueError):
                origin.protected_revision()

    def test_input_boundaries(self):
        self.assertEqual(origin.positive('37'), 37)
        for bad in ('-1', '0', '01', '1.2', '2\n', '3;echo', '3' * 21):
            with self.assertRaises(argparse.ArgumentTypeError):
                origin.positive(bad)
        origin.check_pin(PIN)
        for key, value in (('nativeImage', 'ghcr.io/elsewhere/other'), ('nativeDigest', 'stable'),
                           ('nativeDigest', PIN['digest']), ('digest', None)):
            with self.assertRaises(ValueError):
                origin.check_pin({**PIN, key: value})

    def test_qualify_reuses_the_full_release_candidate_gate(self):
        args = ['origin', 'qualify', '--run', '720', '--attempt', '2', '--pr', '37']
        with (patch.object(sys, 'argv', args), patch.object(origin.subprocess, 'check_output', return_value=REVISION),
              patch.object(origin.qualification, 'verify_candidate') as verify):
            current = json.loads((origin.ROOT / 'sources/dakota.json').read_bytes())
            with patch.dict(os.environ, RELEASE_TAG='finite-gnome-pilot-1-2'), self.assertRaises(ValueError):
                origin.main()
            verify.assert_not_called()
            verify.return_value = ({'baseManifest': current['nativeDigest']}, {}, {})
            origin.main()
            self.assertEqual(verify.call_args.args[1:], (*IDS, REVISION))
            verify.return_value = ({'baseManifest': current['digest']}, {}, {})
            with self.assertRaises(ValueError):
                origin.main()
        self.assertFalse(self.commands)

    def test_retry_reuses_a_verified_signature(self):
        self.signed = True
        self.promote()
        self.assertFalse(any(c[:2] == ['cosign', 'sign'] for c in self.commands))

    def test_rejected_qualification_stops_before_any_registry_request(self):
        self.producer.side_effect = ValueError('qualification mismatch')
        with self.assertRaises(ValueError):
            self.promote()
        self.assertFalse(self.commands)

    def test_bad_derivation_stops_before_login(self):
        self.archive.return_value = PIN['digest']
        with self.assertRaises(ValueError):
            self.promote()
        self.assertFalse(self.authenticated)

    def test_changed_registry_bytes_cannot_be_promoted(self):
        self.manifest += b' '
        with self.assertRaises(ValueError):
            self.promote()
        self.assertFalse(self.signed)
        self.assertFalse(self.stable_writes())

    def test_drift_while_rebuilding_prevents_signing(self):
        self.producer.side_effect = [self.producer.return_value, ValueError('changed main')]
        with self.assertRaises(ValueError):
            self.promote()
        self.assertFalse(self.stable_writes())
        self.assertFalse(self.signed)

    def test_signature_failure_blocks_activation_and_publication(self):
        with patch.object(origin, 'signature_matches', return_value=False):
            with self.assertRaises(ValueError):
                self.promote()
            self.assertFalse(self.stable_writes())
            with self.assertRaises(ValueError):
                origin.verify_origin(self.pin, IDS, self.public)

    def test_no_publisher_variables_needed_to_read_origin(self):
        with patch.dict(os.environ, {}, clear=True):
            self.signed = True
            origin.verify_origin(self.pin, IDS, self.public)
            self.manifest = b'{}'
            with self.assertRaises(ValueError):
                origin.verify_origin(self.pin, IDS, self.public)
        self.assertFalse(self.authenticated)


PACKAGE = {'name': 'example', 'type': 'go-module', 'version': 'UNKNOWN', 'id': '1234'}


def catalog():
    return {'source': {'type': 'image', 'metadata': {'manifestDigest': DIGEST, 'imageID': IMAGE_ID,
                       'manifest': base64.b64encode(RAW).decode(), 'config': base64.b64encode(CONFIG).decode()}},
            'descriptor': {'name': 'syft', 'configuration': {'search': {'scope': 'squashed'}}},
            'artifacts': [PACKAGE.copy()]}


def grype(now):
    stamp = now.isoformat()
    db = {'status': {'valid': True, 'built': stamp},
          'providers': {key: {'captured': stamp} for key in ('github', 'govulndb', 'nvd', 'kev')}}
    return {'descriptor': {'name': 'grype', 'version': '0.112.0', 'db': db, 'timestamp': stamp},
            'source': {'type': 'image', 'target': {'manifestDigest': DIGEST}}, 'matches': []}


class OriginTriageTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.packages = audit.triage.indexed_packages(catalog(), DIGEST)
        self.match = {'matchDetails': [{'type': 'exact-direct-match'}],
                      'artifact': PACKAGE.copy(), 'vulnerability': {'id': 'GHSA-example', 'severity': 'High'},
                      'relatedVulnerabilities': [{'id': 'CVE-2026-1234', 'knownExploited': [{'example': True}]}]}

    def test_verified_bytes_and_distinct_package_identities(self):
        for field in ('manifest', 'config', 'imageID'):
            doc = catalog()
            doc['source']['metadata'][field] = 'AAAA'
            with self.assertRaises(ValueError):
                audit.triage.indexed_packages(doc, DIGEST)
        doc = catalog()
        doc['artifacts'].append(PACKAGE)
        with self.assertRaises(ValueError):
            audit.triage.indexed_packages(doc, DIGEST)

    def test_counts_instances_advisories_and_suppressions_separately(self):
        doc = grype(self.now)
        doc.update(matches=[self.match, self.match], ignoredMatches=[self.match])
        report = audit.triage.summarize(doc, DIGEST, self.packages, self.now)
        self.assertEqual(report['matches'], {'instances': 2, 'advisoryIds': 1, 'cpeOnly': 0, 'bySeverity': {'High': 2},
                                             'knownExploitedIds': ['CVE-2026-1234']})
        self.assertEqual(report['ignoredMatches']['instances'], 1)
        self.assertEqual(report['unknownVersions'], 1)
        self.assertFalse(report['distroIdentified'])
        doc.update(distro={'name': 'example'}, matches=[{**self.match, 'matchDetails': [{'type': 'cpe-match'}]}])
        result = audit.triage.summarize(doc, DIGEST, self.packages, self.now)
        self.assertTrue(result['distroIdentified'])
        self.assertEqual(result['matches']['cpeOnly'], 1)

    def test_grype_requires_fresh_providers_and_exact_source(self):
        bad_time = (self.now - timedelta(hours=49)).isoformat()
        for path, value in (
            ('source.target.manifestDigest', IMAGE_ID), ('descriptor.db.status.valid', 1),
            ('descriptor.db.status.built', bad_time), ('descriptor.db.providers.govulndb.captured', bad_time),
            ('descriptor.timestamp', (self.now + timedelta(hours=1)).isoformat()),
            ('descriptor.timestamp', self.now.replace(tzinfo=None).isoformat()), ('matches', None),
            ('ignoredMatches', [{**self.match, 'artifact': {**PACKAGE, 'version': 'new'}}]),
            ('matches', [{**self.match, 'matchDetails': []}]), ('distro', 'unexpected'),
            ('matches', [{**self.match, 'vulnerability': {'severity': 'unknown', 'id': 'id'}}]),
        ):
            doc = grype(self.now)
            obj = doc
            *keys, last = path.split('.')
            for key in keys:
                obj = obj[key]
            obj[last] = value
            with self.subTest(field=path), self.assertRaises(ValueError):
                audit.triage.summarize(doc, DIGEST, self.packages, self.now)

    def test_scanner_joins_both_inputs_and_rejects_failed_refresh_catalog_or_changed_bytes(self):
        for failure in ('db', 'syft', 'tamper', None):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                native = Path(tmp) / 'sbom.syft.json'
                rendezvous = Barrier(2, timeout=5)
                finished = set()

                def scan(args, **options):
                    if args[0] == 'syft' or args[:2] == ['grype', 'db']:
                        step = 'syft' if args[0] == 'syft' else 'db'
                        rendezvous.wait()
                        if step == failure:
                            raise subprocess.CalledProcessError(1, args)
                        if step == 'syft':
                            native.write_text(json.dumps(catalog()))
                        else:
                            self.assertEqual(args, ['grype', 'db', 'update'])
                        finished.add(step)
                        return
                    self.assertEqual(finished, {'db', 'syft'})
                    self.assertEqual(options['env']['GRYPE_DB_AUTO_UPDATE'], 'false')
                    if failure == 'tamper':
                        native.write_bytes(b'changed')
                    options['stdout'].write(json.dumps(grype(self.now)).encode())

                with patch.object(subprocess, 'run', side_effect=scan) as run:
                    args = {'HOME': tmp}, 'registry:example@' + DIGEST, native, DIGEST
                    if failure in ('db', 'syft'):
                        with self.assertRaises(subprocess.CalledProcessError):
                            audit.triage.scan_image(*args)
                        self.assertEqual(run.call_count, 2)
                        self.assertFalse((native.parent / 'vulnerabilities.json').exists())
                    elif failure:
                        with self.assertRaisesRegex(ValueError, 'changed'):
                            audit.triage.scan_image(*args)
                    else:
                        document, report, hashes = audit.triage.scan_image(*args)
                        self.assertEqual(document, catalog())
                        self.assertEqual(report['matches']['instances'], 0)
                        self.assertEqual(set(hashes), {native.name, 'vulnerabilities.json'})


class PublishedIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.release = {'id': 42, 'tag_name': 'finite-gnome-pilot-720-2', 'prerelease': True,
                        'immutable': True, 'draft': False, 'published_at': '2026-12-18T20:00:00Z',
                        'author': {'login': 'github-actions[bot]', 'id': 41898282}}
        self.older = {**self.release, 'id': 43, 'tag_name': 'finite-gnome-pilot-800-1',
                      'published_at': '2026-12-17T21:00:00Z'}
        self.publication = {'tag': self.release['tag_name'], 'releaseId': 42, 'qualificationMerge': REVISION,
                            'baseRelease': 'stable-20261217', 'baseManifest': DIGEST, 'updateManifest': 'sha256:' + '7' * 64,
                            'producerRun': IDS[0], 'producerAttempt': IDS[1], 'qualificationPr': IDS[2]}
        self.pin = {**PIN, 'schema': 1, 'image': 'ghcr.io/projectbluefin/dakota',
                    'repository': 'https://github.com/projectbluefin/dakota', 'release': self.publication['baseRelease'],
                    'update': {'nativeDigest': self.publication['updateManifest']}}
        self.path = 'contents/sources/dakota.json?ref=' + REVISION
        self.env = {**DISPATCH, 'GITHUB_WORKFLOW_REF':
                    'closure-labs/finite/.github/workflows/dakota-published-audit.yml@refs/heads/main'}

    def record(self, raw=None):
        raw = json.dumps(self.pin).encode() if raw is None else raw
        return {'type': 'file', 'encoding': 'base64', 'path': 'sources/dakota.json',
                'url': 'https://api.github.com/repos/closure-labs/finite/' + self.path,
                'content': base64.encodebytes(raw).decode(), 'size': len(raw),
                'sha': hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest()}

    def test_newest_is_selected_across_pages_by_publication_time(self):
        other = [{'id': i, 'tag_name': f'other-{i}', 'draft': False} for i in range(100, 198)]
        draft = {**self.release, 'id': 44, 'draft': True, 'published_at': None}
        self.client.api.side_effect = [[self.older, draft, *other], [self.release]]
        self.assertEqual(audit.latest_pilot(self.client)[1:], ('finite-gnome-pilot-720-2', 42))
        self.assertEqual([call.args for call in self.client.api.call_args_list],
                         [('releases?per_page=100&page=1',), ('releases?per_page=100&page=2',)])
        self.client.api.side_effect = [[self.older, draft, *other]]
        with patch.object(audit, 'MAX_PAGES', 1), self.assertRaisesRegex(ValueError, 'pagination'):
            audit.latest_pilot(self.client)

    def test_missing_ambiguous_or_malformed_inventories_fail_closed(self):
        for page in (None, [], [self.release, self.release], [self.release, {**self.older, 'id': 42}],
                     [self.release, {**self.older, 'tag_name': self.release['tag_name']}],
                     [self.release, {**self.older, 'published_at': self.release['published_at']}],
                     *([{**self.release, k: v}] for k, v in (
                         ('tag_name', 'finite-gnome-pilot-x'), ('published_at', 'yesterday'),
                         ('draft', True), ('draft', 0), ('id', True), ('prerelease', False),
                         ('immutable', False), ('author', {})))):
            self.client.api.return_value = page
            with self.subTest(page=page), self.assertRaises(ValueError):
                audit.latest_pilot(self.client)

    def test_pin_is_bounded_and_bound_to_exact_release_sources(self):
        for field, value in (('type', 'symlink'), ('path', 'other'), ('url', self.record()['url'].replace(REVISION, 'main')),
                             ('size', True), ('size', 1), ('size', audit.PIN_LIMIT + 1), ('sha', 'c' * 40),
                             ('encoding', 'raw'), ('content', 'bad!')):
            self.client.api.return_value = {**self.record(), field: value}
            with self.subTest(field=field), self.assertRaises(ValueError):
                audit.qualified_pin(self.client, self.publication)
        for key, value in (('schema', True), ('image', 'elsewhere'), ('repository', None),
                           ('release', 'stable-20261216'), ('nativeImage', 'untrusted'), ('digest', 'bad'),
                           ('nativeDigest', 'sha256:' + 'e' * 64), ('update', None), ('update', {'nativeDigest': DIGEST})):
            self.client.api.return_value = self.record(json.dumps({**self.pin, key: value}).encode())
            with self.subTest(key=key), self.assertRaises(ValueError):
                audit.qualified_pin(self.client, self.publication)
        self.client.api.return_value = self.record(b'{"schema":1, "schema":1}')
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            audit.qualified_pin(self.client, self.publication)
        self.client.api.reset_mock()
        with self.assertRaises(ValueError):
            audit.qualified_pin(self.client, {**self.publication, 'qualificationMerge': 'main'})
        self.client.api.assert_not_called()

    def test_attested_release_uses_credential_free_registry_and_checks_for_drift(self):
        with (patch.dict(os.environ, self.env),
              patch.object(audit.attestation, 'read_attested_publication', return_value=self.publication) as read,
              patch.object(audit, 'live_publication') as live, patch.object(origin, 'command') as registry):
            self.client.api.side_effect = [[self.release], self.record(), [self.release]]
            registry.return_value = Mock(returncode=0, stdout=RAW)
            summary, pin, _ = audit.audit(self.client)
            self.assertEqual(pin, self.pin)
            self.assertIn(DIGEST, summary)
            self.assertIn('finite-gnome-pilot-720-2', summary)
            read.assert_called_once_with(self.client, self.release['tag_name'])
            live.assert_called_once_with(self.client, self.publication)
            self.assertEqual(self.client.api.call_args_list[1].args, (self.path,))
            commands = [call.args[0] for call in registry.call_args_list]
            self.assertEqual([c[:2] for c in commands],
                             [['skopeo', 'inspect'], ['cosign', 'verify'], ['skopeo', 'inspect']])
            self.assertEqual(commands[0], commands[2])
            self.assertIn('--no-creds', commands[0])
            self.assertIn('vendor=' + self.pin['digest'], commands[1])
            self.assertIn('qualification=720/2/37', commands[1])
            for call in registry.call_args_list:
                self.assertNotIn('GH_TOKEN', call.args[1])
                self.assertNotIn('ACTIONS_ID_TOKEN_REQUEST_TOKEN', call.args[1])

            self.client.api.side_effect = [[self.release], self.record(), [self.older]]
            with self.assertRaisesRegex(ValueError, 'changed during verification'):
                audit.audit(self.client)
            self.client.api.side_effect = [[self.release], self.record(), [self.release]]
            registry.side_effect = [Mock(returncode=0, stdout=raw) for raw in (RAW, b'', RAW + b' ')]
            with self.assertRaisesRegex(ValueError, 'manifest differs'):
                audit.audit(self.client)
            registry.reset_mock()
            self.client.api.side_effect = None
            self.client.api.return_value = [self.release]
            for wrong in (None, {**self.publication, 'releaseId': 43}):
                read.return_value = wrong
                with self.assertRaisesRegex(ValueError, 'disappeared or changed'):
                    audit.audit(self.client)
            read.side_effect = ValueError('attestation failure')
            with self.assertRaisesRegex(ValueError, 'attestation failure'):
                audit.audit(self.client)
            registry.assert_not_called()

    def test_manual_inventory_uses_anonymous_verified_manifest_and_rechecks_alias(self):
        with (tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, self.env),
              patch.object(audit.attestation, 'read_attested_publication', return_value=self.publication),
              patch.object(audit, 'live_publication'), patch.object(origin, 'command') as registry,
              patch.object(subprocess, 'run') as scanner):
            output = Path(temporary) / 'checked'
            def scan(args, **kwargs):
                self.assertEqual(registry.call_count, 2)
                self.assertTrue(kwargs['check'])
                self.assertEqual(kwargs['cwd'], kwargs['env']['HOME'])
                self.assertFalse(set(kwargs['env']) & {'GH_TOKEN', 'GITHUB_TOKEN', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN'})
                if args[:2] == ['grype', 'db']:
                    self.assertEqual(args, ['grype', 'db', 'update'])
                    return
                if args[0] == 'grype':
                    self.assertEqual(args, ['grype', 'sbom:' + str(output / 'sbom.syft.json'),
                                            '--show-suppressed', '-o', 'json'])
                    self.assertEqual(kwargs['env']['GRYPE_DB_AUTO_UPDATE'], 'false')
                    kwargs['stdout'].write(json.dumps(grype(datetime.now(timezone.utc))).encode())
                    return
                self.assertEqual(args[:5], ['syft', 'scan', f'registry:{origin.IMAGE}@{DIGEST}', '--scope', 'squashed'])
                self.assertEqual(kwargs['env']['SYFT_CHECK_FOR_APP_UPDATE'], 'false')
                native = catalog()
                exchange = {'spdxVersion': 'SPDX-2.3', 'SPDXID': 'SPDXRef-DOCUMENT', 'packages': [{'name': 'example'}]}
                for name, data in (('syft', native), ('spdx', exchange)):
                    target = output / f'sbom.{name}.json'
                    self.assertIn(f'{name}-json={target}', args)
                    target.write_text(json.dumps(data))
            scanner.side_effect = scan
            self.client.api.side_effect = [[self.release], self.record(), [self.release]]
            registry.return_value = Mock(returncode=0, stdout=RAW)
            summary, pin, _ = audit.audit(self.client, output=output)
            self.assertEqual(pin, self.pin)
            self.assertEqual(registry.call_count, 3)
            self.assertIn('Syft identified 1', summary)
            receipt = json.loads((output / 'inventory.json').read_bytes())
            self.assertEqual(receipt['packages'], 1)
            self.assertEqual(receipt['schema'], 2)
            self.assertEqual(receipt['triage']['matches']['instances'], 0)
            self.assertIn('Partial package coverage', summary)
            self.assertEqual(receipt['image'], f'{origin.IMAGE}@{DIGEST}')
            self.assertEqual(receipt['qualificationMerge'], REVISION)
            self.assertEqual(receipt['release'], self.publication['tag'])
            self.assertEqual(receipt['sha256'], {name: hashlib.sha256((output / name).read_bytes()).hexdigest()
                                                 for name in ('sbom.syft.json', 'sbom.spdx.json', 'vulnerabilities.json')})
            self.client.api.side_effect = [[self.release], self.record(), [self.release]]
            registry.reset_mock()
            registry.side_effect = [Mock(returncode=0, stdout=raw) for raw in (RAW, b'', RAW + b' ')]
            output = Path(temporary) / 'drifted'
            with self.assertRaisesRegex(ValueError, 'manifest differs'):
                audit.audit(self.client, output=output)

    def test_inventory_rejects_incorrect_manifest_empty_catalog_and_invalid_spdx(self):
        native = catalog()
        for document in ({**native, 'source': {'type': 'image', 'metadata': {'manifestDigest': 'sha256:' + 'b' * 64}}},
                         {**native, 'artifacts': []}, {**native, 'artifacts': [{}]}, native):
            with (self.subTest(document=document), tempfile.TemporaryDirectory() as temporary,
                  patch.object(subprocess, 'run'), patch.object(audit.triage, 'read_inventory_file',
                  side_effect=[(document, 'a' * 64), ({}, 'b' * 64)])):
                output = Path(temporary) / 'checked'
                with self.assertRaises(ValueError):
                    audit.inventory(self.pin, self.publication, {'HOME': temporary}, output)
                self.assertFalse((output / 'inventory.json').exists())

    def test_daily_inventory_and_manual_vendor_scope(self):
        with (patch.dict(os.environ, self.env), patch.object(audit, 'audit', return_value=('verified', {}, None)) as run,
              tempfile.TemporaryDirectory() as directory):
            os.environ.update(RUNNER_TEMP=directory, GITHUB_STEP_SUMMARY=str(Path(directory) / 'summary'))
            with patch.dict(os.environ, GNOME_INVENTORY='yes'), self.assertRaises(ValueError):
                audit.main()
            with patch.dict(os.environ, GITHUB_EVENT_NAME='schedule', GNOME_VENDOR_INVENTORY='true'), self.assertRaises(ValueError):
                audit.main()
            run.assert_not_called()
            for event, requested in (('schedule', 'false'), ('workflow_dispatch', 'true')):
                with patch.dict(os.environ, GITHUB_EVENT_NAME=event, GNOME_INVENTORY=requested):
                    audit.main()
                self.assertEqual(run.call_args.kwargs['output'], Path(directory) / 'gnome-inventory')
                self.assertIsNone(run.call_args.kwargs['vendor_output'])
                self.assertFalse(run.call_args.kwargs['verify_iso'])
            with patch.dict(os.environ, GNOME_VENDOR_INVENTORY='true'):
                audit.main()
            self.assertIsNone(run.call_args.kwargs['output'])
            self.assertEqual(run.call_args.kwargs['vendor_output'], Path(directory) / 'gnome-vendor')

    def test_vendor_inventory_uses_qualified_pin_and_rechecks_publication(self):
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(audit.attestation, 'read_attested_publication', return_value=self.publication),
              patch.object(audit, 'live_publication') as live, patch.object(origin, 'command') as registry,
              patch.object(audit.vendor, 'verify', return_value={'manifestDigest': IMAGE_ID, 'elements': 4,
                                                               'sources': 5}) as verify):
            self.client.api.side_effect = [[self.release], self.record(), [self.older]]
            registry.return_value = Mock(returncode=0, stdout=RAW)
            output = Path(tmp) / 'vendor'
            with self.assertRaisesRegex(ValueError, 'changed during verification'):
                audit.audit(self.client, vendor_output=output)
            self.assertEqual(verify.call_args.args[0], self.pin)
            self.assertNotIn('GH_TOKEN', verify.call_args.args[1])
            self.assertEqual(verify.call_args.args[2], output)
            live.assert_called_once_with(self.client, self.publication)

    def test_installer_must_be_explicit_and_manual(self):
        with (patch.dict(os.environ, self.env), patch.object(audit, 'audit', return_value=('verified', {}, None)) as run,
              tempfile.TemporaryDirectory() as directory):
            os.environ.update(RUNNER_TEMP=directory, GITHUB_STEP_SUMMARY=str(Path(directory) / 'summary'))
            for event, requested in (('schedule', 'true'), ('workflow_dispatch', 'yes')):
                with patch.dict(os.environ, GITHUB_EVENT_NAME=event, GNOME_VERIFY_ISO=requested), self.assertRaises(ValueError):
                    audit.main()
            run.assert_not_called()
            with patch.dict(os.environ, GNOME_VERIFY_ISO='true'):
                audit.main()
            self.assertTrue(run.call_args.kwargs['verify_iso'])
            self.assertIsNone(run.call_args.kwargs['output'])

    def test_installer_uses_foundation_at_qualification_merge_then_rechecks_latest_release(self):
        path = 'sources/foundation.json'
        record = self.record(json.dumps({'rev': 'd' * 40}).encode())
        record.update(path=path, url=record['url'].replace(audit.PIN_PATH, path))
        with (patch.object(audit.attestation, 'read_attested_publication', return_value=self.publication),
              patch.object(audit, 'live_publication') as live, patch.object(origin, 'command') as registry,
              patch.object(audit.installer, 'verify_installer', return_value='installer verified') as verify):
            self.client.api.side_effect = [[self.release], self.record(), record, [self.older]]
            registry.return_value = Mock(returncode=0, stdout=RAW)
            with self.assertRaisesRegex(ValueError, 'changed during verification'):
                audit.audit(self.client, verify_iso=True)
            self.assertEqual(self.client.api.call_args_list[2].args, ('contents/' + path + '?ref=' + REVISION,))
            self.assertEqual(verify.call_args.args[:3], (self.publication, self.pin, {'rev': 'd' * 40}))
            self.assertNotIn('GH_TOKEN', verify.call_args.args[3])
            live.assert_called_once_with(self.client, self.publication)

    def test_combined_inspection_joins_all_isolated_checks_before_rechecking_publication(self):
        tag = 'v2026.12.24.1'
        publication = dict(self.publication, tag=tag)
        foundation = {'rev': 'd' * 40}
        self.client.api.return_value = [dict(self.release, tag_name=tag, prerelease=False)]
        now = datetime.now(timezone.utc)
        report = audit.triage.summarize(grype(now), DIGEST, audit.triage.indexed_packages(catalog(), DIGEST), now)
        for failure in ('inventory', 'installer', 'vendor', None):
            with (self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, self.env),
                  patch.object(audit.attestation, 'read_attested_publication', return_value=publication),
                  patch.object(audit, 'qualified_source', side_effect=[self.pin, foundation]),
                  patch.object(origin, 'verify_candidate') as candidate, patch.object(audit, 'live_publication') as live,
                  patch.object(audit, 'ProcessPoolExecutor', side_effect=synthetic_pool),
                  patch.object(audit, 'inventory') as scan, patch.object(audit.vendor, 'verify') as vendor,
                  patch.object(audit.installer, 'verify_installer') as installer):
                options = dict(verify_iso=True, output=Path(tmp) / 'inventory', vendor_output=Path(tmp) / 'vendor',
                               tag=tag, release_id=42)
                rendezvous = Barrier(3, timeout=5)
                homes = set()
                finished = set()

                def check(name, env, result):
                    candidate.assert_called_once()
                    live.assert_not_called()
                    self.assertFalse(set(env) & {'GH_TOKEN', 'GITHUB_TOKEN', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN'})
                    home = Path(env['HOME'])
                    homes.add(home)
                    rendezvous.wait()
                    self.assertTrue(home.is_dir())
                    finished.add(name)
                    if name == failure:
                        raise ValueError(name)
                    return result

                scan.side_effect = lambda pin, release, env, out: check('inventory', env, (1, report))
                installer.side_effect = lambda release, pin, source, env: check('installer', env, '- installer verified\n')
                vendor.side_effect = lambda pin, env, out, release: check(
                    'vendor', env, {'manifestDigest': IMAGE_ID, 'elements': 4, 'sources': 5})
                live.side_effect = lambda *_: self.assertEqual(finished, {'installer', 'inventory', 'vendor'})
                if failure:
                    with self.assertRaisesRegex(ValueError, failure):
                        audit.audit(self.client, **options)
                    live.assert_not_called()
                    candidate.assert_called_once()
                else:
                    summary, _, _ = audit.audit(self.client, **options)
                    for text in ('installer verified', '4 elements and 5 sources', 'Syft identified 1'):
                        self.assertIn(text, summary)
                    live.assert_called_once_with(self.client, publication)
                    self.assertEqual(candidate.call_count, 2)
                self.assertEqual(finished, {'installer', 'inventory', 'vendor'})
                self.assertEqual(len(homes), 3)
                self.assertFalse(any(path.exists() for path in homes))
                public = candidate.call_args.args[2]
                candidate.assert_any_call(self.pin, IDS, public)
                scan.assert_called_once_with(self.pin, publication, public, options['output'])
                installer.assert_called_once_with(publication, self.pin, foundation, ANY)
                vendor.assert_called_once_with(self.pin, ANY, options['vendor_output'], publication)

    def test_read_only_protected_workflow_is_independent_of_decisions(self):
        workflow = '.github/workflows/dakota-published-audit.yml'
        helper = 'scripts/ci/dakota_published_audit.py'
        document = yaml.safe_load((origin.ROOT / workflow).read_text())
        events = document.get('on', document.get(True))
        self.assertEqual(set(events), {'schedule', 'workflow_dispatch'})
        self.assertEqual(document['permissions'], {})
        job, = document['jobs'].values()
        self.assertEqual(job['permissions'], {'contents': 'read', 'attestations': 'read'})
        self.assertNotIn('secrets.', str(job))
        self.assertIn('github.ref_protected', job['if'])
        self.assertIn("github.ref == 'refs/heads/main'", job['if'])
        self.assertEqual(str(job).count('github.token'), 1)
        space, check, scan, vendor = job['steps'][-4:]
        self.assertEqual(check['run'], 'nix develop --file lib/ci-tools.nix release --command python3 ' + helper)
        for key in ('inventory', 'verify_iso', 'vendor_inventory'):
            self.assertIs(events['workflow_dispatch']['inputs'][key]['default'], False)
        self.assertEqual(check['env']['GNOME_VERIFY_ISO'], '${{ inputs.verify_iso || false }}')
        self.assertEqual(check['env']['GNOME_VENDOR_INVENTORY'], '${{ inputs.vendor_inventory || false }}')
        self.assertEqual(space['if'], "github.event_name == 'schedule' || inputs.inventory || inputs.verify_iso")
        self.assertEqual(scan['if'], "success() && (github.event_name == 'schedule' || inputs.inventory)")
        self.assertEqual(vendor['if'], "success() && github.event_name == 'workflow_dispatch' && inputs.vendor_inventory")
        for step in (scan, vendor):
            self.assertEqual(step['with']['if-no-files-found'], 'error')
            self.assertEqual(step['with']['retention-days'], 14)
        self.assertIn('/gnome-inventory/vulnerabilities.json', scan['with']['path'])
        self.assertIn('/gnome-vendor/vendor.spdx.json', vendor['with']['path'])
        self.assertIn('/gnome-vendor/vendor-inventory.json', vendor['with']['path'])
        with (patch.dict(os.environ, self.env), patch.object(audit, 'audit', return_value=('verified', {}, None)) as run,
              tempfile.TemporaryDirectory() as directory):
            path = Path(directory) / 'summary'
            os.environ.update(RUNNER_TEMP=directory, GITHUB_STEP_SUMMARY=str(path))
            for event in ('schedule', 'workflow_dispatch'):
                os.environ['GITHUB_EVENT_NAME'] = event
                audit.main()
            self.assertEqual(path.read_text(), 'verifiedverified')
            for key in ('GITHUB_REF_PROTECTED', 'GITHUB_REF', 'GITHUB_EVENT_NAME', 'GITHUB_ACTIONS',
                        'GITHUB_REPOSITORY', 'GITHUB_WORKFLOW_REF'):
                with self.subTest(key=key), patch.dict(os.environ, {key: 'other'}), self.assertRaises(ValueError):
                    audit.main()
            self.assertEqual(run.call_count, 2)


class InstallerIntegrityTests(unittest.TestCase):
    def setUp(self):
        # Reuse the publisher's complete two-provider qualification and boot evidence.
        fixture = runpy.run_path(str(Path(__file__).with_name('dakota-release-candidate.py')))
        pins, pilot, evidence = fixture['fixture']()
        self.pin, self.foundation = pins['dakota.json'], pins['foundation.json']
        self.files = {'iso-integrity.json': pilot['iso/iso-integrity.json'],
                      'dakota-iso-qualification.json': evidence['dakota-iso-qualification.json']}
        self.media, self.qualification = map(json.loads, self.files.values())
        self.enterContext(patch.object(transport, 'PART_BYTES', 13))
        raw = pilot['iso/dakota-live.iso']
        for index, name in enumerate(transport.asset_names(len(raw))[0]):
            self.files[name] = raw[index * 13:(index + 1) * 13]
        digest = lambda data: hashlib.sha256(data).hexdigest()
        self.files['SHA256SUMS'] = (f'{digest(raw)}  {transport.ISO}\n' + ''.join(
            f'{digest(data)}  {name}\n' for name, data in sorted(self.files.items()))).encode()
        producer = fixture['ORIGIN']
        self.publication = dict(schema=2, kind=transport.KIND, releaseId=17,
                                tag=f'finite-gnome-pilot-{producer.run}-{producer.attempt}',
                                producerRun=producer.run, producerAttempt=producer.attempt, qualificationPr=producer.pull_request,
                                sourceRevision=producer.revision, qualificationMerge=producer.merge,
                                isoSize=len(raw), isoSha256=digest(raw), baseManifest=self.pin['nativeDigest'],
                                updateManifest=self.pin['update']['nativeDigest'], baseRelease=self.pin['release'],
                                pilotArtifactId=1, pilotArtifactDigest='sha256:' + '4' * 64,
                                evidenceArtifactId=2, evidenceArtifactDigest='sha256:' + '5' * 64,
                                publisherRun=21, publisherAttempt=1, publisherRevision='c' * 40,
                                qualificationSha256=digest(self.files['dakota-iso-qualification.json']),
                                assets=[dict(name=name, id=i, size=len(data), sha256=digest(data))
                                        for i, (name, data) in enumerate(sorted(self.files.items()), 1)])
        self.enterContext(patch.dict(os.environ, DISPATCH))
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'public'
        self.public = origin.isolated_environment(self.home)
        self.enterContext(patch.object(audit.installer, 'ProcessPoolExecutor', side_effect=synthetic_pool))
        self.fetch = self.enterContext(patch.object(audit.installer.subprocess, 'run', side_effect=self.download))

    def download(self, command, **options):
        self.assertEqual(command[:2], ['curl', '--disable'])
        self.assertEqual(command[command.index('--proto-redir') + 1], '=https')
        self.assertEqual(options['env'], self.public)
        self.assertNotIn('GH_TOKEN', options['env'])
        self.assertNotIn('ACTIONS_ID_TOKEN_REQUEST_TOKEN', options['env'])
        self.assertNotIn('fixture', str(command))
        item = self.publication['assets'][int(command[-1].split('/')[-1]) - 1]
        self.assertEqual(command[-1], f'https://api.github.com/repos/closure-labs/finite/releases/assets/{item["id"]}')
        self.assertEqual(command[command.index('--max-filesize') + 1], str(item['size']))
        self.assertLessEqual(options['timeout'], 1800)
        options['stdout'].write(self.files[item['name']])
        return Mock(returncode=0)

    def verify(self):
        return audit.installer.verify_installer(self.publication, self.pin, self.foundation, self.public)

    def test_permanent_public_iso_is_verified_and_deleted_without_execution(self):
        summary = self.verify()
        self.assertIn(self.publication['isoSha256'], summary)
        self.assertIn(self.foundation['rev'], summary)
        self.assertEqual(self.fetch.call_count, len(self.files))
        self.assertEqual(list(self.home.iterdir()), [self.home / 'config.json'])

    def test_two_downloads_share_a_deadline_and_worker_failures_clean_up_before_hashing(self):
        download = audit.installer.download
        first = sorted(self.publication['assets'], key=lambda item: -item['size'])[:2]
        for failed in first:
            with (self.subTest(failed=failed['name']), patch.object(audit.installer, 'download') as fetch,
                  patch.object(transport, 'local_inventory') as inventory):
                rendezvous = Barrier(2, timeout=5)
                deadlines = set()
                completed = []

                def transfer(item, directory, public, deadline):
                    deadlines.add(deadline)
                    if item in first:
                        rendezvous.wait()
                        if item == failed:
                            raise ValueError('failed transfer')
                    download(item, directory, public, deadline)
                    if item in first:
                        completed.append(directory)

                fetch.side_effect = transfer
                with self.assertRaisesRegex(ValueError, 'failed transfer'):
                    self.verify()
                inventory.assert_not_called()
                self.assertEqual(len(deadlines), 1)
                self.assertEqual(len(completed), 1)
                self.assertFalse(completed[0].exists())
                self.assertEqual(list(self.home.iterdir()), [self.home / 'config.json'])

    def test_wrong_whole_hash_corrupted_files_or_truncated_parts_fail_closed(self):
        for name in self.files:
            data = self.files[name]
            with self.subTest(name=name), patch.dict(self.files, {name: b'!' + data[1:]}), self.assertRaises(ValueError):
                self.verify()
        with patch.dict(self.files, {transport.ISO + '.part00': b''}), self.assertRaisesRegex(ValueError, 'fetch'):
            self.verify()
        with patch.dict(self.publication, isoSha256='0' * 64), self.assertRaisesRegex(ValueError, 'qualified input'):
            self.verify()
        with patch.dict(self.publication['assets'][0], sha256='0' * 64), self.assertRaisesRegex(ValueError, 'attestation'):
            self.verify()
        self.assertEqual(list(self.home.iterdir()), [self.home / 'config.json'])

    def test_rejects_unsupported_legacy_oversized_and_invalid_assets_before_download(self):
        old_kit = dict(name='nix-provisioning.tar.gz', id=22, size=5, sha256='a' * 64)
        with (patch.dict(self.publication, schema=1, assets=[*self.publication['assets'], old_kit]),
              self.assertRaisesRegex(ValueError, 'schema 2')):
            self.verify()
        for change in ({'size': audit.installer.MAX_EVIDENCE + 1}, {'id': True}, {'name': '../bad'}):
            with self.subTest(change=change), patch.dict(self.publication['assets'][0], change), self.assertRaises(ValueError):
                self.verify()
        with patch.object(audit.installer, 'MAX_PILOT', 20), self.assertRaisesRegex(ValueError, 'size'):
            self.verify()
        self.fetch.assert_not_called()

    def test_published_inventory_is_not_a_new_launch_or_a_mixed_qualification(self):
        def verify():
            audit.installer.verify_receipts(self.publication, self.pin, self.foundation,
                                             self.media, self.qualification)

        for provider in ('community', 'determinate'):
            stock = self.qualification['providers'][provider]['stock']['result']
            for key in ('flatpakLaunch', 'homebrewInstall'):
                del stock['desktop']['foundation']['apparmor'][key]
                with self.assertRaises(ValueError):
                    verify()
            stock['schema'] = 4
            if provider == 'community':
                with self.assertRaisesRegex(ValueError, 'mixed'):
                    verify()
        verify()

    def test_audit_reads_pre_apparmor_publications_but_never_mixes_generations(self):
        def verify():
            audit.installer.verify_receipts(self.publication, self.pin, self.foundation,
                                             self.media, self.qualification)

        for provider in ('community', 'determinate'):
            stock = self.qualification['providers'][provider]['stock']['result']
            stock['schema'] = 3
            for boot in stock['bootTests'].values():
                del boot['nix']['foundation']['apparmor']
            del stock['desktop']['foundation']['apparmor']
            if provider == 'community':
                with self.assertRaises(ValueError):
                    verify()
        verify()
        stock['desktop']['foundation']['activated'] = False
        with self.assertRaises(ValueError):
            verify()

    def test_rejects_mismatched_installer_and_provider_receipts(self):
        for path, key, bad in (
                ('media', 'isoBytes', True), ('media.upstream', 'installerRevision', 'e' * 40),
                ('media', 'foundationRevision', 'e' * 40), ('media', 'nixPayloadSha256', 'f' * 64),
                ('qualification', 'isoSha256', 'f' * 64), ('qualification', 'providers', {}),
                ('qualification.providers.determinate.uki', 'runAttempt', '2'),
                ('qualification.providers.community.stock', 'sourceRevision', 'e' * 40),
                ('qualification.providers.community.uki', 'appArmorEnforcing', False),
                ('qualification.providers.determinate.stock.result.desktop.foundation', 'activated', False),
                ('qualification.providers.determinate.stock.result.desktop.foundation.apparmor', 'flatpak', False),
                ('qualification.providers.community.stock.result.bootTests.updated.nix.foundation.apparmor', 'denials', 1),
                ('qualification.providers.community.stock.result.bootTests.updated', 'secureBoot', False),
                ('qualification.providers.community.stock.result.bootTests.stage.bootFiles', 'initrdSha256', 'f' * 64)):
            with self.subTest(path=path, key=key):
                inputs = deepcopy({'media': self.media, 'qualification': self.qualification})
                target = inputs
                for part in path.split('.'):
                    target = target[part]
                target[key] = bad
                with self.assertRaises(ValueError):
                    audit.installer.verify_receipts(self.publication, self.pin, self.foundation, **inputs)


if __name__ == '__main__':
    unittest.main()
