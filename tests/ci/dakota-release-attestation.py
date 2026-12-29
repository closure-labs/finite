"""Exercise the trust boundary around a Finite GNOME publication receipt."""
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import dakota_published_audit as audit
import dakota_release_transport as transport
import dakota_native_origin as origin
import dakota_release_attestation as attestation
import dakota_release_candidate as candidate


TAG = 'finite-gnome-pilot-48583721178-1'
QUALIFICATION_SHA = 'b' * 64
PUBLICATION = {
    'schema': 1, 'kind': 'dakota-pilot-publication', 'tag': TAG, 'releaseId': 42,
    'producerRun': 48583721178, 'producerAttempt': 1, 'qualificationPr': 639,
    'sourceRevision': '1' * 40, 'qualificationMerge': '2' * 40,
    'isoSize': 20, 'isoSha256': '3' * 64, 'qualificationSha256': QUALIFICATION_SHA,
    'baseRelease': 'stable-20261208', 'baseManifest': 'sha256:' + '4' * 64,
    'updateManifest': 'sha256:' + '5' * 64,
    'pilotArtifactId': 16432355173, 'pilotArtifactDigest': 'sha256:' + '6' * 64,
    'evidenceArtifactId': 16430706766, 'evidenceArtifactDigest': 'sha256:' + '7' * 64,
    'publisherRun': 44, 'publisherAttempt': 1, 'publisherRevision': 'a' * 40,
    'assets': [{'name': name, 'id': index, 'size': 20, 'sha256': digest}
               for index, (name, digest) in enumerate([
                   ('SHA256SUMS', '8' * 64), ('dakota-iso-qualification.json', QUALIFICATION_SHA),
                   ('finite-gnome-dakota.iso.part00', '3' * 64),
                   ('iso-integrity.json', '9' * 64), ('nix-provisioning.tar.gz', 'a' * 64),
               ], start=1)],
}


RC_TAG = 'v2026.12.24.1-rc.1'
STABLE_TAG = RC_TAG.removesuffix('-rc.1')


def finite(tag=RC_TAG):
    assets = [{**item, 'name': item['name'].replace(transport.ISO, transport.FINITE_ISO)}
              for item in PUBLICATION['assets'][:-1]]
    return {**PUBLICATION, 'schema': 3, 'nativeImage': transport.FINITE_IMAGE, 'compatibility': 'finite-1',
            'channel': transport.release_channel(tag), 'tag': tag, 'kind': transport.FINITE_KIND, 'assets': assets}


class DakotaReleaseAttestationTests(unittest.TestCase):
    def test_calver_receipt_uses_the_protected_signer_and_finite_filename(self):
        for tag in (STABLE_TAG, RC_TAG):
            publication = finite(tag)
            raw = attestation.publication_bytes(publication)
            client = Mock(environment={})
            client.api.return_value = {'id': 42, 'assets': [{
                'name': transport.FINITE_ASSET, 'id': 9, 'size': len(raw),
                'digest': 'sha256:' + hashlib.sha256(raw).hexdigest()}]}

            def run(command, **kwargs):
                if command[1] == 'api':
                    kwargs['stdout'].write(raw)
                else:
                    self.assertEqual(command[:3], ['gh', 'attestation', 'verify'])
                    self.assertEqual(Path(command[3]).name, transport.FINITE_ASSET)
                    self.assertIn(publication['publisherRevision'], command)
                    self.assertIn('--deny-self-hosted-runners', command)
                return Mock(returncode=0)

            with (self.subTest(tag=tag), patch.object(attestation.subprocess, 'run', side_effect=run),
                  patch.object(attestation, 'live_publication') as live):
                self.assertEqual(attestation.read_attested_publication(client, tag), publication)
                live.assert_called_once_with(client, publication)
                client.api.return_value['assets'][0]['name'] = transport.PUBLICATION_ASSET
                with self.assertRaises(ValueError):
                    attestation.read_attested_publication(client, tag)

    def test_embedded_payload_receipt_still_requires_protected_attestation(self):
        current = {**PUBLICATION, 'schema': 2, 'assets': PUBLICATION['assets'][:-1]}
        with tempfile.TemporaryDirectory() as directory, patch.object(attestation.subprocess, 'run') as run:
            path = Path(directory) / attestation.PUBLICATION_ASSET
            path.write_bytes(attestation.publication_bytes(current))
            run.return_value.returncode = 0
            self.assertEqual(attestation.verified_receipt(path), current)
            run.return_value.returncode = 1
            with self.assertRaisesRegex(ValueError, 'lacks verified protected-main provenance'):
                attestation.verified_receipt(path)

    def test_only_canonical_bytes_with_the_protected_hosted_signer_are_accepted(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(attestation.subprocess, 'run') as run:
            path = Path(directory) / attestation.PUBLICATION_ASSET
            path.write_bytes(attestation.publication_bytes(PUBLICATION))
            run.return_value.returncode = 0
            self.assertEqual(attestation.verified_receipt(path), PUBLICATION)
            command = run.call_args.args[0]
            self.assertIn('closure-labs/finite/.github/workflows/dakota-iso-reconciliation.yml', command)
            self.assertIn('refs/heads/main', command)
            self.assertIn(PUBLICATION['publisherRevision'], command)
            self.assertIn('--deny-self-hosted-runners', command)
            self.assertIn('https://slsa.dev/provenance/v1', command)
            run.return_value.returncode = 1
            with self.assertRaisesRegex(ValueError, 'lacks verified protected-main provenance'):
                attestation.verified_receipt(path)
            run.reset_mock()
            path.write_bytes(path.read_bytes().rstrip())
            with self.assertRaisesRegex(ValueError, 'canonical bytes'):
                attestation.verified_receipt(path)
            run.assert_not_called()

    def test_release_marker_is_bound_to_live_numeric_release_and_asset_bytes(self):
        raw = attestation.publication_bytes(PUBLICATION)
        client = Mock(environment={})
        client.api.return_value = {'id': 42, 'assets': [{
            'name': attestation.PUBLICATION_ASSET, 'id': 23, 'size': len(raw),
            'digest': 'sha256:' + hashlib.sha256(raw).hexdigest(),
        }]}

        def download(*_, stdout, **_options):
            stdout.write(raw)
            return Mock(returncode=0)

        with (patch.object(attestation.subprocess, 'run', side_effect=download),
              patch.object(attestation, 'verified_receipt', return_value=PUBLICATION) as verify,
              patch.object(attestation, 'live_publication') as live):
            self.assertEqual(attestation.read_attested_publication(client, TAG), PUBLICATION)
            live.assert_called_once_with(client, PUBLICATION)
            verify.reset_mock()
            live.reset_mock()
            client.api.return_value['assets'][0]['digest'] = 'sha256:' + '0' * 64
            with self.assertRaisesRegex(ValueError, 'differs from its GitHub asset'):
                attestation.read_attested_publication(client, TAG)
            verify.assert_not_called()
            live.assert_not_called()

    def test_unrelated_release_tags_cannot_be_read(self):
        client = Mock()
        with self.assertRaisesRegex(ValueError, 'exact Finite GNOME pilot tag'):
            attestation.read_attested_publication(client, 'finite-0.8.6-dev')
        client.api.assert_not_called()

    def test_finalization_requires_a_read_only_check_that_immutability_is_enabled(self):
        reader = Mock()
        reader.api.return_value = {'enabled': False}
        with self.assertRaisesRegex(ValueError, 'immutability must be enabled'):
            attestation.require_immutable_releases(reader)
        reader.api.return_value = {'enabled': True}
        attestation.require_immutable_releases(reader)
        reader.api.assert_called_with('immutable-releases')

    def test_final_read_permissions_are_scoped_to_policy_and_producer_metadata(self):
        workflow = yaml.safe_load((candidate.ROOT / attestation.WORKFLOW).read_text())
        steps = workflow['jobs']['publish']['steps']
        policy, = [s for s in steps if s.get('id') == 'policy-token']
        self.assertEqual(policy['uses'], '$/.github/actions/review-app-token')
        required = {k: 'read' for k in ('actions', 'administration', 'checks', 'contents', 'members', 'pull-requests')}
        self.assertEqual(yaml.safe_load(policy['with']['permissions']), required)
        publish, = [s for s in steps if s.get('id') == 'published']
        self.assertEqual(publish['env']['FINITE_DAKOTA_SETTINGS_TOKEN'], '${{ steps.policy-token.outputs.token }}')
        for name in ('qualification_run', 'qualification_attempt', 'qualification_pr'):
            self.assertEqual(workflow['jobs']['publish']['env'][name.upper()], '${{ inputs.' + name + ' }}')
        self.assertEqual(publish['env']['SCAN_EXPIRES_AT'], '${{ steps.staged.outputs.expires_at }}')


def stage_fixture(client, run, attempt, pr, revision, assets):
    """Exercise the actual spawned process without any external reads."""
    if (client.repository, run, attempt, pr, revision) != (attestation.REPOSITORY, 48583721178, 1, 639, 'a' * 40):
        raise ValueError('Wrong qualification')
    assets.mkdir()
    if (assets.parent.parent / 'fail-media').exists():
        raise ValueError('Invalid ISO')
    return {k: finite()[k] for k in transport.CANDIDATE_KEYS | {'nativeImage'}}


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, GITHUB_OUTPUT=str(self.root / 'output'),
                                     GITHUB_RUN_ID='44', GITHUB_RUN_ATTEMPT='1',
                                     QUALIFICATION_RUN='48583721178', QUALIFICATION_ATTEMPT='1', QUALIFICATION_PR='639'))
        self.enterContext(patch.object(sys, 'argv', ['publisher', 'stage', '--receipt',
                                                     str(self.root / transport.FINITE_ASSET), '--tag', RC_TAG]))
        self.enterContext(patch.object(attestation, 'protected_dispatch', return_value='a' * 40))
        self.enterContext(patch.object(attestation, 'check_first_stable'))
        self.enterContext(patch.object(candidate, 'stage', stage_fixture))
        self.publish = self.enterContext(patch.object(attestation, 'publish'))
        self.scan = self.enterContext(patch.object(attestation.security, 'execute'))

    def test_stage_overlaps_scan_then_checks_freshness_before_writing(self):
        deadline = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

        def scan(*, output, **options):
            self.assertEqual(options, dict(action='signed', run=48583721178, attempt=1, pr=639))
            end = time.monotonic() + 10
            while not (output.parent / 'media').exists() and time.monotonic() < end:
                time.sleep(0.01)
            self.assertTrue((output.parent / 'media').is_dir())
            self.publish.assert_not_called()
            return {'expiresAt': deadline}

        self.scan.side_effect = scan
        with patch.object(attestation, 'monotonic', side_effect=[4, 7.5]), patch('builtins.print', wraps=print) as log:
            attestation.main()
        log.assert_any_call('Signed candidate inspected in 3.5s', flush=True)
        self.publish.assert_called_once()
        self.assertEqual(self.publish.call_args.args[1], transport.candidate_fields(finite()))
        self.assertEqual((self.root / 'output').read_text(), 'expires_at=' + deadline + '\n')

    def test_no_draft_on_failed_scan_expired_decision_or_invalid_media(self):
        self.scan.side_effect = ValueError('Blocked')
        with self.assertRaisesRegex(ValueError, 'Blocked'):
            attestation.main()
        self.scan.side_effect = None
        self.scan.return_value = {'expiresAt': '2020-01-01T00:00:00Z'}
        with self.assertRaisesRegex(ValueError, 'expired'):
            attestation.main()
        (self.root / 'fail-media').touch()
        with self.assertRaisesRegex(ValueError, 'Invalid ISO'):
            attestation.main()
        self.publish.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [self.root / 'fail-media'])


class DraftRecheckTests(unittest.TestCase):
    def setUp(self):
        self.publication = finite()
        self.revision = PUBLICATION['publisherRevision']
        self.ids = (48583721178, 1, 639)
        self.enterContext(patch.dict(os.environ, GH_TOKEN='write-token', GITHUB_TOKEN='other-token',
                                     ACTIONS_ID_TOKEN_REQUEST_TOKEN='oidc', DOCKER_CONFIG='/private',
                                     SCAN_EXPIRES_AT=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                                     QUALIFICATION_RUN='48583721178', QUALIFICATION_ATTEMPT='1', QUALIFICATION_PR='639'))
        self.pin = {'nativeImage': origin.FINITE_IMAGE, 'release': PUBLICATION['baseRelease'],
                    'digest': 'sha256:' + 'f' * 64, 'nativeDigest': PUBLICATION['baseManifest'],
                    'update': {'nativeDigest': PUBLICATION['updateManifest']}}
        self.verify = self.enterContext(patch.object(candidate, 'verify_producer'))
        self.verify.return_value = (
            Mock(revision=PUBLICATION['sourceRevision'], merge=PUBLICATION['qualificationMerge']),
            {'dakota.json': self.pin}, None,
            {'id': PUBLICATION['pilotArtifactId'], 'digest': PUBLICATION['pilotArtifactDigest']},
            {'id': PUBLICATION['evidenceArtifactId'], 'digest': PUBLICATION['evidenceArtifactDigest']},
            {'size_in_bytes': PUBLICATION['isoSize'], 'digest': 'sha256:' + PUBLICATION['isoSha256']})
        self.origin = self.enterContext(patch.object(origin, 'verify_candidate'))
        self.gate = self.enterContext(patch.object(attestation, 'promotion_authority'))
        self.get = self.enterContext(patch.object(attestation, 'get_json'))
        self.tip = {'name': 'main', 'protected': True, 'commit': {'sha': 'd' * 40}}
        self.get.side_effect = [self.tip, {'enabled': True}, self.tip]

    def test_new_publication_verifies_the_reviewed_pin_before_calling_the_release_gate(self):
        with patch.dict(self.pin, nativeImage=origin.IMAGE), self.assertRaisesRegex(
                ValueError, 'differs from the current qualification'):
            attestation.recheck_draft(self.publication, self.revision, 'read-token')
        self.origin.assert_not_called()
        self.gate.assert_not_called()
        self.get.side_effect = [self.tip, {'enabled': True}, self.tip]
        attestation.recheck_draft(self.publication, self.revision, 'read-token')
        self.assertEqual(self.origin.call_args.args[:2], (self.pin, self.ids))
        policy_client, reader, record = self.gate.call_args.args
        self.assertEqual(policy_client.environment, reader.env)
        self.assertEqual(policy_client.environment['GH_TOKEN'], 'read-token')
        self.assertEqual(record, self.publication)

    def test_scan_expiring_during_staging_prevents_publication(self):
        with patch.dict(os.environ, SCAN_EXPIRES_AT='2020-12-31T23:59:59Z'), self.assertRaisesRegex(
                ValueError, 'inspection expired'):
            attestation.recheck_draft(self.publication, self.revision, 'read-token')

    def test_publish_entry_point_checks_the_verified_receipt_and_keeps_policy_token_out_of_the_writer(self):
        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, GITHUB_ACTIONS='true', GITHUB_REPOSITORY=attestation.REPOSITORY,
                         GITHUB_REF='refs/heads/main', GITHUB_REF_PROTECTED='true', GITHUB_SHA=self.revision,
                         GITHUB_WORKFLOW_REF=f'{attestation.REPOSITORY}/{attestation.WORKFLOW}@refs/heads/main',
                         GITHUB_EVENT_NAME='workflow_dispatch', FINITE_DAKOTA_SETTINGS_TOKEN='read-token',
                         GITHUB_OUTPUT=str(Path(directory) / 'output')),
              patch.object(sys, 'argv', ['publisher', 'publish', '--receipt', transport.FINITE_ASSET, '--tag', RC_TAG]),
              patch.object(attestation.subprocess, 'check_output', return_value=self.revision),
              patch.object(attestation, 'verified_receipt', return_value=self.publication) as verify,
              patch.object(attestation, 'finalize') as finalize):
            def expose(writer, payload, *, recheck):
                self.assertIs(payload, self.publication)
                self.assertNotIn('FINITE_DAKOTA_SETTINGS_TOKEN', writer.environment)
                self.assertEqual(writer.environment['GH_TOKEN'], 'write-token')
                recheck(payload)

            finalize.side_effect = expose
            with patch.dict(os.environ, GITHUB_REF_PROTECTED='false'):
                with self.assertRaisesRegex(ValueError, 'protected main'):
                    attestation.main()
                verify.assert_not_called()
            self.origin.side_effect = ValueError('missing signed origin')
            with self.assertRaisesRegex(ValueError, 'missing signed origin'):
                attestation.main()
            verify.assert_called_once_with(Path(transport.FINITE_ASSET))
            self.assertEqual(self.verify.call_args.args[0].env['GH_TOKEN'], 'read-token')
            self.assertFalse((Path(directory) / 'output').exists())

    def test_current_origin_and_exact_producer_use_separate_read_only_environments(self):
        attestation.recheck_draft(self.publication, self.revision, 'read-token')
        reader = self.verify.call_args.args[0]
        self.verify.assert_called_once_with(reader, *self.ids, self.revision)
        self.assertEqual(reader.env['GH_TOKEN'], 'read-token')
        self.assertLessEqual(set(reader.env), {'GH_TOKEN', 'HOME', 'PATH', 'SSL_CERT_FILE', 'NIX_SSL_CERT_FILE'})
        self.assertEqual([c.args[0].split('finite/')[1] for c in self.get.call_args_list],
                         ['branches/main', 'immutable-releases', 'branches/main'])
        self.assertTrue(all(c.kwargs['environment'] == reader.env for c in self.get.call_args_list))
        pin, ids, env = self.origin.call_args.args
        self.assertEqual((pin, ids), (self.pin, self.ids))
        self.assertFalse(set(env) & {'GH_TOKEN', 'GITHUB_TOKEN', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN'})
        self.assertNotEqual(env['DOCKER_CONFIG'], '/private')
        self.assertNotEqual(env['HOME'], reader.env['HOME'])

    def test_missing_reader_or_reused_writer_fails_before_remote_access(self):
        for token in (None, '', 'write-token'):
            with self.assertRaisesRegex(ValueError, 'read-only release policy token'):
                attestation.recheck_draft(self.publication, self.revision, token)
        self.get.assert_not_called()
        self.verify.assert_not_called()

    def test_unrelated_dispatch_and_changed_qualification_or_assets_block_publication(self):
        for key in ('producerRun', 'producerAttempt', 'qualificationPr', 'publisherRevision', 'sourceRevision',
                    'qualificationMerge', 'baseManifest', 'updateManifest', 'baseRelease', 'pilotArtifactId',
                    'pilotArtifactDigest', 'evidenceArtifactId', 'evidenceArtifactDigest', 'isoSize', 'isoSha256'):
            self.get.side_effect = [self.tip]
            different = self.publication[key]
            different = different + 1 if isinstance(different, int) else 'f' + different[1:]
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'Attested Dakota draft differs'):
                attestation.recheck_draft({**self.publication, key: different}, self.revision, 'read-token')
        self.origin.assert_not_called()

    def test_stale_approval_alias_or_main_fails_closed(self):
        self.verify.side_effect = ValueError('stale approval')
        with self.assertRaisesRegex(ValueError, 'stale approval'):
            attestation.recheck_draft(self.publication, self.revision, 'read-token')
        self.origin.assert_not_called()
        self.verify.side_effect = None
        self.get.side_effect = [self.tip]
        self.origin.side_effect = ValueError('wrong alias or signature')
        with self.assertRaisesRegex(ValueError, 'wrong alias or signature'):
            attestation.recheck_draft(self.publication, self.revision, 'read-token')
        self.origin.side_effect = None
        for tip in ({**self.tip, 'protected': False}, {**self.tip, 'commit': {'sha': 'e' * 40}}):
            self.get.side_effect = [self.tip, {'enabled': True}, tip]
            with self.assertRaisesRegex(ValueError, 'main'):
                attestation.recheck_draft(self.publication, self.revision, 'read-token')


class RcAuditTests(unittest.TestCase):
    def setUp(self):
        self.rc = finite()
        self.ids = (self.rc['producerRun'], self.rc['producerAttempt'], self.rc['qualificationPr'])
        self.sha = 'f' * 40
        self.enterContext(patch.dict(os.environ, GITHUB_SHA=self.sha, RC_AUDIT='95:2'))
        repo = dict(id=candidate.REPOSITORY_ID, full_name=candidate.REPOSITORY)
        success = dict(status='completed', conclusion='success')
        self.run = dict(id=95, run_attempt=2, path=attestation.WORKFLOW, event='workflow_dispatch',
                        repository=repo, head_repository=repo, head_branch='main', head_sha=self.sha, **success)
        now = datetime.now(timezone.utc)

        def at(minute):
            return (now - timedelta(minutes=10 - minute)).strftime('%Y-%m-%dT%H:%M:%SZ')

        # GitHub reports the actual workflow display names in the job API.
        inspect = yaml.safe_load((candidate.ROOT / attestation.WORKFLOW).read_text())['jobs']['inspect']
        check, = [step for step in inspect['steps'] if step.get('id') == 'inspected']
        upload, = [step for step in inspect['steps'] if 'actions/upload-artifact@' in step.get('uses', '')]
        self.job = dict(id=96, name=inspect.get('name', 'inspect'), run_id=95, run_attempt=2, head_sha=self.sha,
                        started_at=at(0), completed_at=at(9), labels=['ubuntu-24.04'], steps=[
                            dict(name=check['name'], started_at=at(1), completed_at=at(4), **success),
                            dict(name=upload['name'], started_at=at(5), completed_at=at(8), **success)], **success)
        self.prefix = f'finite-public-95-2-{RC_TAG}-42-'
        deadline = now + timedelta(hours=1)
        self.artifact = dict(id=97, name=self.prefix + str(int(deadline.timestamp())), size_in_bytes=500,
                             digest='sha256:' + 'c' * 64, created_at=at(6), expires_at='2099-01-01T00:00:00Z',
                             expired=False, workflow_run=dict(id=95, head_sha=self.sha, head_branch='main',
                                                            repository_id=repo['id'], head_repository_id=repo['id']))
        self.client = Mock()
        self.client.api.side_effect = {
            'actions/runs/95/attempts/2': self.run,
            'actions/runs/95/attempts/2/jobs?per_page=100': dict(total_count=1, jobs=[self.job]),
            'actions/runs/95/artifacts?per_page=100': dict(total_count=1, artifacts=[self.artifact]),
        }.__getitem__
        self.latest = self.enterContext(patch.object(audit, 'latest_pilot'))
        self.latest.side_effect = lambda client, channel, **kw: (1, RC_TAG, 42) if channel == 'rc' else None
        self.enterContext(patch.object(attestation, 'read_attested_publication', return_value=self.rc))

    def check(self):
        attestation.check_first_stable(self.client, STABLE_TAG, self.ids)

    def test_initial_staging_requires_the_audited_rc_and_its_exact_producer(self):
        self.check()
        for ref in ('', '95', '95:0', '95:2/other'):
            with self.subTest(ref=ref), patch.dict(os.environ, RC_AUDIT=ref), self.assertRaisesRegex(
                    ValueError, 'exact RC audit'):
                self.check()
        for index in range(3):
            ids = list(self.ids)
            ids[index] += 1
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, 'qualification differs'):
                attestation.check_first_stable(self.client, STABLE_TAG, tuple(ids))

    def test_wrong_origin_failed_inspection_and_foreign_upload_are_rejected(self):
        for target, changes in (
            (self.run, dict(id=94)), (self.run, dict(run_attempt=1)), (self.run, dict(path='other.yml')),
            (self.run, dict(head_sha='e' * 40)), (self.run, dict(conclusion='failure')),
            (self.run, dict(head_repository={})), (self.run, dict(event='push')),
            (self.job, dict(conclusion='failure')), (self.job, dict(run_attempt=1)),
            (self.job['steps'][0], dict(conclusion='skipped')),
            (self.job['steps'][1], dict(started_at=self.job['started_at'])),
            (self.artifact, dict(name=self.artifact['name'].replace('-42-', '-45-'))),
            (self.artifact, dict(name=self.artifact['name'].replace(RC_TAG, STABLE_TAG))),
            (self.artifact, dict(expired=True)), (self.artifact, dict(created_at=self.job['started_at'])),
            (self.artifact['workflow_run'], dict(id=94)),
        ):
            with self.subTest(changes=changes), patch.dict(target, changes), self.assertRaises(ValueError):
                self.check()
        with patch.dict(self.artifact, name=self.prefix + '1600000000'), self.assertRaisesRegex(
                ValueError, 'inspection expired'):
            self.check()

    def test_rc_and_subsequent_stable_do_not_need_a_first_release_audit(self):
        attestation.check_first_stable(self.client, RC_TAG, self.ids)
        self.latest.assert_not_called()
        self.latest.side_effect = None
        self.latest.return_value = (1, 'v2026.12.23.1', 10)
        attestation.check_first_stable(self.client, STABLE_TAG, self.ids)
        self.client.api.assert_not_called()


class StableAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.reader = Mock()
        self.client = Mock()
        self.latest = self.enterContext(patch.object(audit, 'latest_pilot'))
        self.rc = finite()
        self.approval = self.enterContext(patch.object(attestation, 'current_approval'))
        self.audit = self.enterContext(patch.object(attestation, 'verify_rc_audit'))
        self.previous = self.enterContext(patch.object(attestation, 'read_attested_publication'))
        self.previous_pin = self.enterContext(patch.object(audit, 'qualified_pin'))
        self.alias = self.enterContext(patch.object(origin, 'verify_origin'))
        self.update = self.enterContext(patch.object(candidate, 'verify_stable_update', create=True, return_value=True))
        self.live = self.enterContext(patch.object(attestation, 'live_publication'))
        self.current = {**finite(STABLE_TAG), 'releaseId': 43, 'publisherRun': 45}
        self.previous_tag = 'v2026.12.23.3'
        self.previous.return_value = {**finite(self.previous_tag), 'baseManifest': self.current['updateManifest']}
        self.current_rc = (1, RC_TAG, 42)
        self.prior = (1, self.previous_tag, 42)

    def gate(self, **changes):
        attestation.promotion_authority(self.client, self.reader, {**self.current, **changes})

    def test_withdrawn_or_ineligible_reviewer_stops_even_a_valid_attestation(self):
        self.approval.side_effect = ValueError('withdrawn')
        with self.assertRaisesRegex(ValueError, 'withdrawn'):
            self.gate()
        self.audit.assert_not_called()

    def test_first_stable_requires_an_audit_for_identical_rc_bytes_not_matching_remote_ids(self):
        self.previous.return_value = self.rc
        self.latest.side_effect = [None, self.current_rc, None, self.current_rc]
        self.rc['assets'][0]['id'] += 10
        self.current['publisherRevision'] = 'f' * 40
        self.gate()
        self.previous.assert_called_once_with(self.client, RC_TAG)
        self.audit.assert_called_once_with(self.reader, self.rc)
        self.update.assert_not_called()

    def test_initial_activation_rechecks_the_rc_without_replaying_its_expiring_audit(self):
        self.previous.return_value = self.rc
        self.latest.side_effect = [None, self.current_rc, None, self.current_rc]
        attestation.promotion_authority(self.client, self.reader, self.current, activating=True)
        self.previous.assert_called_once_with(self.client, RC_TAG)
        self.audit.assert_not_called()

    def test_initial_stable_rejects_wrong_identity_mismatched_receipts_or_new_release(self):
        self.previous.return_value = self.rc
        for rc in (None, (1, 'v2026.12.24.2-rc.1', 42), (1, RC_TAG, 99)):
            self.latest.side_effect = [None, rc]
            with self.assertRaises(ValueError):
                self.gate()
        for key in ('producerRun', 'producerAttempt', 'qualificationPr', 'qualificationMerge', 'sourceRevision',
                    'isoSha256', 'baseManifest', 'updateManifest', 'compatibility', 'nativeImage', 'assets'):
            self.latest.side_effect = [None, self.current_rc]
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.gate(**{key: [] if key == 'assets' else 'changed'})
        self.latest.side_effect = [None, self.current_rc, self.prior]
        with self.assertRaisesRegex(ValueError, 'order changed'):
            self.gate()
        self.latest.side_effect = [None, self.current_rc]
        self.audit.side_effect = ValueError('missing audit')
        with self.assertRaisesRegex(ValueError, 'missing audit'):
            self.gate()
        self.latest.side_effect = [None, self.current_rc]
        self.previous.side_effect = ValueError('missing attestation')
        with self.assertRaisesRegex(ValueError, 'missing attestation'):
            self.gate()
        self.update.assert_not_called()

    def test_subsequent_stable_requires_direct_verified_predecessor_or_compatible_same_origin(self):
        for digest in (self.current['baseManifest'], self.current['updateManifest']):
            self.latest.side_effect = [self.prior, None, self.prior]
            self.previous.return_value['baseManifest'] = digest
            self.gate()
            self.update.assert_called_with(self.reader, self.current, self.previous.return_value)
            self.live.assert_called_with(self.client, self.previous.return_value)
        self.audit.assert_not_called()
        self.update.return_value = False
        self.latest.side_effect = [self.prior, None]
        with self.assertRaisesRegex(ValueError, 'direct update'):
            self.gate()

    def test_previous_release_with_pending_or_incorrect_registry_alias_blocks_next_stable(self):
        self.latest.side_effect = [self.prior, None]
        self.alias.side_effect = ValueError('stable alias mismatch')
        with self.assertRaisesRegex(ValueError, 'alias mismatch'):
            self.gate()
        self.update.assert_not_called()
        self.live.assert_not_called()

    def test_stale_mixed_or_unavailable_predecessor_cannot_bypass_release_gate(self):
        for key in ('channel', 'compatibility', 'baseManifest', 'releaseId', 'nativeImage'):
            self.latest.side_effect = [self.prior, None]
            with self.subTest(key=key), patch.dict(self.previous.return_value, {key: 'other'}), self.assertRaises(ValueError):
                self.gate()
        self.latest.side_effect = [self.prior, None]
        self.previous.return_value = None
        with self.assertRaisesRegex(ValueError, 'changed during authorization'):
            self.gate()
        self.latest.side_effect = [self.prior, None]
        with self.assertRaisesRegex(ValueError, 'advance'):
            self.gate(tag=self.previous_tag)
        self.latest.side_effect = RuntimeError('unavailable')
        with self.assertRaisesRegex(RuntimeError, 'unavailable'):
            self.gate()
        self.update.assert_not_called()
        self.audit.assert_not_called()

    def test_earlier_rc_must_not_replace_a_newer_one(self):
        self.latest.side_effect = [None, None]
        self.gate(tag=RC_TAG, channel='rc')
        self.latest.side_effect = [None, self.current_rc]
        with self.assertRaisesRegex(ValueError, 'advance the RC'):
            self.gate(tag=RC_TAG, channel='rc')
        self.audit.assert_not_called()
        self.update.assert_not_called()


if __name__ == '__main__':
    unittest.main()
