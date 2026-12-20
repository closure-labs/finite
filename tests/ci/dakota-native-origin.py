"""Exercise native image promotion using synthetic registry responses only."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import dakota_native_origin as origin
import dakota_published_audit as audit

IDS = 720, 2, 37
REVISION = 'b' * 40
RAW = b'{"schemaVersion":2}'
DIGEST = 'sha256:' + hashlib.sha256(RAW).hexdigest()
PIN = {'digest': 'sha256:' + 'a' * 64, 'nativeDigest': DIGEST, 'nativeImage': origin.IMAGE}
DISPATCH = {
    'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
    'GITHUB_REF': 'refs/heads/main', 'GITHUB_REF_PROTECTED': 'true',
    'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_WORKFLOW_REF': origin.WORKFLOW,
    'GITHUB_SHA': REVISION, 'GITHUB_ACTOR': 'tester', 'GH_TOKEN': 'fixture',
    'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'fixture', 'ACTIONS_ID_TOKEN_REQUEST_URL': 'fixture',
}


class NativeOriginTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, DISPATCH))
        self.public = origin.isolated_environment(self.work / 'public')
        self.client = Mock()
        self.commands = []
        self.signed = False
        self.manifest = RAW
        self.authenticated = False
        self.producer = self.enterContext(patch.object(origin.qualification, 'verify_producer',
                                                       return_value=(object(), {'dakota.json': PIN})))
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
            if command[-1].endswith(':stable'):
                self.assertEqual(command[-2], 'docker://' + origin.IMAGE + '@' + DIGEST)
                self.assertTrue(self.signed)
                self.assertEqual(self.producer.call_count, 2)
            else:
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
            self.assertEqual(command[-1], origin.IMAGE + '@' + DIGEST)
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
        origin.promote(self.client, IDS, REVISION, PIN, self.work, self.public)

    def stable_writes(self):
        return [c for c in self.commands if c[:2] == ['skopeo', 'copy'] and c[-1].endswith(':stable')]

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
              patch.object(origin.qualification, 'stage') as stage):
            current = json.loads((origin.ROOT / 'sources/dakota.json').read_bytes())
            stage.return_value = {'baseManifest': current['nativeDigest']}
            origin.main()
            self.assertEqual(stage.call_args.args[1:5], (*IDS, REVISION))
            stage.return_value = {'baseManifest': current['digest']}
            with self.assertRaises(ValueError):
                origin.main()
        self.assertFalse(self.commands)

    def test_success_does_not_use_credentials_for_public_verification(self):
        self.promote()
        self.assertEqual(len(self.stable_writes()), 1)
        self.assertEqual(self.commands[-2][-1], 'docker://' + origin.IMAGE + ':stable')
        self.assertEqual(self.commands[-1][:2], ['cosign', 'verify'])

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

    def test_drift_while_rebuilding_stops_stable(self):
        self.producer.side_effect = [self.producer.return_value, ValueError('changed main')]
        with self.assertRaises(ValueError):
            self.promote()
        self.assertFalse(self.stable_writes())

    def test_signature_failure_blocks_activation_and_publication(self):
        with patch.object(origin, 'signature_matches', return_value=False):
            with self.assertRaises(ValueError):
                self.promote()
            self.assertFalse(self.stable_writes())
            with self.assertRaises(ValueError):
                origin.verify_origin(PIN, IDS, self.public)

    def test_no_publisher_variables_needed_to_read_origin(self):
        with patch.dict(os.environ, {}, clear=True):
            self.signed = True
            origin.verify_origin(PIN, IDS, self.public)
            self.manifest = b'{}'
            with self.assertRaises(ValueError):
                origin.verify_origin(PIN, IDS, self.public)
        self.assertFalse(self.authenticated)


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
            summary = audit.audit(self.client)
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
              patch.object(audit.subprocess, 'run') as scanner):
            output = Path(temporary) / 'checked'
            def scan(args, **kwargs):
                self.assertEqual(args[:5], ['syft', 'scan', f'registry:{origin.IMAGE}@{DIGEST}', '--scope', 'squashed'])
                self.assertEqual(registry.call_count, 2)
                self.assertTrue(kwargs['check'])
                self.assertEqual(kwargs['cwd'], kwargs['env']['HOME'])
                self.assertFalse(set(kwargs['env']) & {'GH_TOKEN', 'GITHUB_TOKEN', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN'})
                self.assertEqual(kwargs['env']['SYFT_CHECK_FOR_APP_UPDATE'], 'false')
                native = {'source': {'type': 'image', 'metadata': {'manifestDigest': DIGEST}},
                          'artifacts': [{'name': 'example'}]}
                exchange = {'spdxVersion': 'SPDX-2.3', 'SPDXID': 'SPDXRef-DOCUMENT', 'packages': [{'name': 'example'}]}
                for name, data in (('syft', native), ('spdx', exchange)):
                    target = output / f'sbom.{name}.json'
                    self.assertIn(f'{name}-json={target}', args)
                    target.write_text(json.dumps(data))
            scanner.side_effect = scan
            self.client.api.side_effect = [[self.release], self.record(), [self.release]]
            registry.return_value = Mock(returncode=0, stdout=RAW)
            summary = audit.audit(self.client, output=output)
            self.assertEqual(registry.call_count, 3)
            self.assertIn('Syft identified 1', summary)
            receipt = json.loads((output / 'inventory.json').read_bytes())
            self.assertEqual(receipt['packages'], 1)
            self.assertEqual(receipt['image'], f'{origin.IMAGE}@{DIGEST}')
            self.assertEqual(receipt['qualificationMerge'], REVISION)
            self.assertEqual(receipt['release'], self.publication['tag'])
            self.assertEqual(receipt['sha256'], {name: hashlib.sha256((output / name).read_bytes()).hexdigest()
                                                 for name in ('sbom.syft.json', 'sbom.spdx.json')})
            self.client.api.side_effect = [[self.release], self.record(), [self.release]]
            registry.reset_mock()
            registry.side_effect = [Mock(returncode=0, stdout=raw) for raw in (RAW, b'', RAW + b' ')]
            output = Path(temporary) / 'drifted'
            with self.assertRaisesRegex(ValueError, 'manifest differs'):
                audit.audit(self.client, output=output)

    def test_inventory_rejects_incorrect_manifest_empty_catalog_and_invalid_spdx(self):
        native = {'source': {'type': 'image', 'metadata': {'manifestDigest': DIGEST}},
                  'artifacts': [{'name': 'example'}]}
        for document in ({**native, 'source': {'type': 'image', 'metadata': {'manifestDigest': 'sha256:' + 'b' * 64}}},
                         {**native, 'artifacts': []}, {**native, 'artifacts': [{}]}, native):
            with (self.subTest(document=document), tempfile.TemporaryDirectory() as temporary,
                  patch.object(audit.subprocess, 'run'), patch.object(audit, 'read_inventory_file',
                  side_effect=[(document, 'a' * 64), ({}, 'b' * 64)])):
                output = Path(temporary) / 'checked'
                with self.assertRaises(ValueError):
                    audit.inventory(self.pin, self.publication, {'HOME': temporary}, output)
                self.assertFalse((output / 'inventory.json').exists())

    def test_inventory_must_be_explicit_and_manual(self):
        with (patch.dict(os.environ, self.env), patch.object(audit, 'audit', return_value='verified') as run,
              tempfile.TemporaryDirectory() as directory):
            os.environ.update(RUNNER_TEMP=directory, GITHUB_STEP_SUMMARY=str(Path(directory) / 'summary'))
            for event, requested in (('schedule', 'true'), ('workflow_dispatch', 'yes')):
                with patch.dict(os.environ, GITHUB_EVENT_NAME=event, GNOME_INVENTORY=requested), self.assertRaises(ValueError):
                    audit.main()
            run.assert_not_called()
            with patch.dict(os.environ, GNOME_INVENTORY='true'):
                audit.main()
            self.assertEqual(run.call_args.kwargs['output'], Path(directory) / 'gnome-inventory')

    def test_read_only_protected_workflow_is_independent_of_decisions(self):
        import impact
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
        self.assertEqual(job['steps'][-2]['run'], 'nix develop --file lib/ci-tools.nix release --command python3 ' + helper)
        self.assertIs(events['workflow_dispatch']['inputs']['inventory']['default'], False)
        for step in (job['steps'][-3], job['steps'][-1]):
            self.assertIn("github.event_name == 'workflow_dispatch' && inputs.inventory", step['if'])
        self.assertIn('success()', job['steps'][-1]['if'])
        self.assertEqual(job['steps'][-1]['with']['if-no-files-found'], 'error')
        self.assertEqual(job['steps'][-1]['with']['retention-days'], 14)
        self.assertEqual(impact.product_plan([workflow, helper]), {'checks': True, 'nix': False, 'profiles': []})
        self.assertEqual(impact.product_plan([helper, 'recipes/finite-dev.yml'])['profiles'], ['finite-dev'])
        with (patch.dict(os.environ, self.env), patch.object(audit, 'audit', return_value='verified') as run,
              tempfile.TemporaryDirectory() as directory):
            path = Path(directory) / 'summary'
            os.environ['GITHUB_STEP_SUMMARY'] = str(path)
            for event in ('schedule', 'workflow_dispatch'):
                os.environ['GITHUB_EVENT_NAME'] = event
                audit.main()
            self.assertEqual(path.read_text(), 'verifiedverified')
            for key in ('GITHUB_REF_PROTECTED', 'GITHUB_REF', 'GITHUB_EVENT_NAME', 'GITHUB_ACTIONS',
                        'GITHUB_REPOSITORY', 'GITHUB_WORKFLOW_REF'):
                with self.subTest(key=key), patch.dict(os.environ, {key: 'other'}), self.assertRaises(ValueError):
                    audit.main()
            self.assertEqual(run.call_count, 2)


if __name__ == '__main__':
    unittest.main()
