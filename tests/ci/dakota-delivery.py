"""Exercise Finite delivery with synthetic provider, repository and registry responses."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_delivery as delivery
from decision_controller import authority
import dakota_security as security

TAG = 'v2026.12.24.1'
RC = TAG + '-rc.1'
REVISION = 'd' * 40
IDS = (511, 1, 30)
PIN = {'nativeImage': delivery.transport.FINITE_IMAGE, 'digest': 'sha256:' + 'a' * 64,
       'nativeDigest': 'sha256:' + 'b' * 64}
CURRENT = dict(schema=3, channel='stable', tag=TAG, releaseId=33, producerRun=511,
               producerAttempt=1, qualificationPr=30, qualificationMerge=REVISION, baseManifest=PIN['nativeDigest'])
PULL = dict(number=30, merge_commit_sha=REVISION, merged=True, merged_at='2026-12-24T01:11:00Z')
FIRST = dict(CURRENT, tag=RC, channel='rc', releaseId=32, publisherRevision=REVISION, sourceRevision='a' * 40)


def workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text())


class Delivery(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.latest = self.enterContext(patch.object(delivery.audit, 'latest_pilot', return_value=None))
        self.previous = self.enterContext(patch.object(delivery.attestation, 'previous_release'))

    def test_discovery_requires_exact_candidate_merge_and_local_ownership(self):
        head = {'repo': dict(full_name=delivery.REPOSITORY, id=delivery.candidate.REPOSITORY_ID),
                'ref': 'fix/dakota-qualification/cutover'}
        row = dict(PULL, head=head)
        for change in (dict(merge_commit_sha='c' * 40), dict(head={**head, 'ref': 'my-fork'}),
                       dict(head={**head, 'repo': {}}), dict(merged_at=None)):
            self.client.api.return_value = [{**row, **change}]
            self.assertIsNone(delivery.merged_pull(self.client, REVISION))
        self.client.api.return_value = [row] * 2
        with self.assertRaises(ValueError):
            delivery.merged_pull(self.client, REVISION)
        self.client.api.side_effect = [[row], row]
        self.assertEqual(delivery.merged_pull(self.client, REVISION), row)

    def test_calver_handles_same_day_reservations_and_idempotent_retries(self):
        self.assertEqual(delivery.next_tag(self.client, PULL, IDS), RC)
        self.latest.side_effect = [None, (1, RC, 32)]
        self.previous.return_value = FIRST
        self.assertEqual(delivery.next_tag(self.client, PULL, IDS), RC)
        self.latest.side_effect = [(2, TAG, 33), (1, RC, 32)]
        self.previous.side_effect = [CURRENT, FIRST]
        self.assertEqual(delivery.next_tag(self.client, PULL, (512, 1, 31)), 'v2026.12.24.2')

    def test_dispatch_uses_exact_ids_and_allowlisted_protected_workflows_only(self):
        workflow_name = 'dakota-iso-reconciliation.yml'
        delivery.dispatch(self.client, workflow_name, IDS, TAG)
        self.client.api.assert_called_once_with('actions/workflows/' + workflow_name + '/dispatches', 'POST',
                                               {'ref': 'main', 'inputs': dict(qualification_run='511',
                                                qualification_attempt='1', qualification_pr='30',
                                                release_tag=TAG, operation='publish')})
        for name, ids, tag in [('build.yml', IDS, TAG), (workflow_name, IDS, 'finite-gnome-pilot-1-2'),
                               (workflow_name, (511, 0, 30), TAG), (workflow_name, IDS, TAG + '\noperation=revoke')]:
            with self.assertRaises(ValueError):
                delivery.dispatch(self.client, name, ids, tag)
        self.assertEqual(self.client.api.call_count, 1)

    def test_manual_retry_requires_exact_pr_before_network_access(self):
        environment = dict(GITHUB_SHA=REVISION, GITHUB_REF_PROTECTED='true', GITHUB_REF='refs/heads/main',
                           GITHUB_WORKFLOW_REF=f'{delivery.REPOSITORY}/.github/workflows/finite-delivery.yml@refs/heads/main',
                           GITHUB_EVENT_NAME='workflow_dispatch')
        with (patch.dict(os.environ, environment), patch.object(sys, 'argv', ['delivery', 'start']),
              patch.object(delivery, 'plan', return_value=(IDS, RC)) as plan,
              patch.object(delivery, 'dispatch') as dispatch):
            for pr in ('', '0', '3.1', '1' * 21, RC):
                with patch.dict(os.environ, QUALIFICATION_PR=pr), self.assertRaisesRegex(ValueError, 'exact merged'):
                    delivery.main()
            plan.assert_not_called()
            dispatch.assert_not_called()
            with patch.dict(os.environ, QUALIFICATION_PR='30'):
                delivery.main()
            self.assertEqual(plan.call_args.args[1:], (REVISION, 30))
            self.assertEqual(dispatch.call_args.args[1:], ('dakota-native-origin.yml', IDS, RC))

    def test_superseded_rc_cannot_request_publication_or_reinspection(self):
        self.latest.side_effect = [(2, TAG, 33)]
        self.previous.return_value = FIRST
        with self.assertRaises(ValueError):
            delivery.promote(self.client, RC, 32, REVISION)
        self.latest.side_effect = [None, (1, RC, 33)]
        with self.assertRaisesRegex(ValueError, 'Superseded'):
            delivery.promote(self.client, RC, 32, REVISION)
        with self.assertRaises(ValueError):
            delivery.promote(self.client, TAG, 33, REVISION)
        self.client.api.assert_not_called()

    def test_changed_main_reinspects_once_only_for_unchanged_qualification_inputs(self):
        self.latest.side_effect = lambda _, channel, **kwargs: (1, RC, 32) if channel == 'rc' else None
        self.previous.return_value = FIRST
        live = 'e' * 40
        inputs = {'sources/dakota.json': ('100644', 'c' * 40)}
        with (patch.object(delivery.candidate, 'protected_tip', return_value=live),
              patch.object(delivery.candidate, 'checkout_tree', return_value=inputs) as tree):
            delivery.promote(self.client, RC, 32, REVISION)
            self.assertEqual([call.args[0] for call in self.client.api.call_args_list[:2]],
                             ['git/commits/' + FIRST['sourceRevision'], 'git/commits/' + live])
            self.client.api.assert_called_with('actions/workflows/dakota-iso-reconciliation.yml/dispatches',
                'POST', {'ref': 'main', 'inputs': {'operation': 'promote', 'release_tag': RC}})
            deadline = datetime.now(timezone.utc) + timedelta(hours=1)
            with patch.dict(os.environ, RC_AUDIT='791:1', INSPECTION_EXPIRES_AT=deadline.isoformat()):
                delivery.promote(self.client, RC, 32, live)
            self.client.api.assert_called_with('actions/workflows/dakota-iso-reconciliation.yml/dispatches',
                'POST', {'ref': 'main', 'inputs': {**delivery.inputs(IDS, TAG), 'operation': 'publish', 'rc_audit': '791:1'}})
            self.client.reset_mock()
            with self.assertRaisesRegex(ValueError, 'moved again'):
                delivery.promote(self.client, RC, 32, 'b' * 40)
            for revision in (REVISION, live):
                tree.side_effect = [inputs, {**inputs, delivery.candidate.WORKFLOW: ('100644', 'f' * 40)}]
                with self.assertRaisesRegex(ValueError, 'new qualification PR'):
                    delivery.promote(self.client, RC, 32, revision)
            self.assertTrue(all(len(call.args) == 1 for call in self.client.api.call_args_list))

    def test_promotion_dispatches_only_with_fresh_exact_inspection(self):
        self.latest.side_effect = lambda _, channel, **kwargs: (1, RC, 32) if channel == 'rc' else None
        self.previous.return_value = FIRST
        deadline = datetime.now(timezone.utc) + timedelta(hours=1)
        with (patch.dict(os.environ, RELEASE_TAG=RC, RELEASE_ID='32', RC_AUDIT='772:2',
                         INSPECTION_EXPIRES_AT=deadline.isoformat()),
              patch.object(delivery, 'GitHubClient', return_value=self.client),
              patch.object(delivery.attestation, 'protected_dispatch', return_value=REVISION) as protected,
              patch.object(delivery.candidate, 'protected_tip', return_value=REVISION),
              patch.object(sys, 'argv', ['delivery', 'promote'])):
            for invalid in (dict(RC_AUDIT=''), dict(RC_AUDIT='772:0'), dict(RC_AUDIT='772:2:3'),
                            dict(INSPECTION_EXPIRES_AT='2020-12-31T23:59:59Z'), dict(RELEASE_ID='42')):
                with patch.dict(os.environ, invalid), self.assertRaises(ValueError):
                    delivery.main()
            self.client.api.assert_not_called()
            delivery.main()
            protected.assert_called_with()
            self.client.api.assert_called_once_with('actions/workflows/dakota-iso-reconciliation.yml/dispatches',
                'POST', {'ref': 'main', 'inputs': {**delivery.inputs(IDS, TAG), 'operation': 'publish', 'rc_audit': '772:2'}})

    def test_manual_promotion_recovery_inspects_the_exact_rc_again(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.latest.return_value = (1, RC, 32)
        expiry = datetime.now(timezone.utc) + timedelta(hours=1)
        with (patch.dict(os.environ, RELEASE_TAG=RC, RELEASE_ID='', RUNNER_TEMP=str(temp),
                         GITHUB_OUTPUT=str(temp / 'output'), GITHUB_STEP_SUMMARY=str(temp / 'summary')),
              patch.object(delivery, 'GitHubClient', return_value=self.client),
              patch.object(delivery.attestation, 'protected_dispatch'),
              patch.object(delivery, 'inspect', return_value=('OK', expiry.isoformat())) as inspect,
              patch.object(sys, 'argv', ['delivery', 'inspect'])):
            with patch.dict(os.environ, RELEASE_TAG=TAG), self.assertRaisesRegex(ValueError, 'recovery'):
                delivery.main()
            delivery.main()
        inspect.assert_called_once_with(self.client, RC, 32, temp)
        self.assertEqual((temp / 'output').read_text().splitlines(),
                         [f'tag={RC}', 'release_id=32', f'expires_at={expiry.isoformat()}',
                          f'expiry_epoch={int(expiry.timestamp())}'])

    def test_public_audit_requires_exact_latest_id_and_fresh_security_gate(self):
        self.latest.return_value = (1, RC, 32)
        with self.assertRaisesRegex(ValueError, 'superseded'):
            delivery.inspect(self.client, RC, 999, Path('tmp'))
        with (patch.object(delivery.audit, 'audit', return_value=('OK', PIN, {'rev': REVISION})) as audit,
              patch.object(delivery.triage, 'read_inventory_file', return_value=({}, '1')),
              patch.object(security, 'assess', side_effect=ValueError('stale scan')) as assess):
            with self.assertRaisesRegex(ValueError, 'stale scan'):
                delivery.inspect(self.client, RC, 32, Path('tmp'))
            self.assertTrue(audit.call_args.kwargs['verify_iso'])
            self.assertEqual(audit.call_args.kwargs['release_id'], 32)
            self.assertEqual(assess.call_args.args[2:4], (PIN, REVISION))
            assess.side_effect = None
            assess.return_value = {'expiresAt': '2026-12-24T04:00:00Z', 'blocked': 0,
                                   'knownExploited': 0, 'critical': 0, 'packages': 10}
            self.assertEqual(delivery.inspect(self.client, RC, 32, Path('tmp')),
                             ('OK', '2026-12-24T04:00:00Z'))
        self.client.api.assert_not_called()
        self.previous.assert_not_called()

    def test_live_approval_must_precede_the_exact_merge(self):
        reader = Mock(env={})
        reader.api.return_value = dict(PULL, head={'sha': 'b' * 40})
        publication = dict(CURRENT, sourceRevision='b' * 40)
        with patch.object(authority, 'approval') as approval:
            approval.return_value = {'submitted_at': '2026-12-24T01:10:59Z'}
            delivery.attestation.current_approval(reader, publication)
            self.assertEqual(approval.call_args.args[1:], (delivery.REPOSITORY, 30, 'b' * 40))
            approval.return_value = {'submitted_at': '2026-12-24T01:11:01Z'}
            with self.assertRaisesRegex(ValueError, 'approval'):
                delivery.attestation.current_approval(reader, publication)

    def test_latest_rejects_rc_and_changed_release(self):
        with self.assertRaises(ValueError):
            delivery.make_latest(self.client, FIRST)
        self.latest.return_value = (2, TAG, 34)
        with self.assertRaises(ValueError):
            delivery.make_latest(self.client, CURRENT)
        self.client.api.assert_not_called()

    def test_expiry_between_stable_and_latest_blocks_the_second_write(self):
        self.latest.return_value = (2, TAG, 33)
        self.previous.return_value = CURRENT
        self.client.api.return_value = {'id': 14}
        with patch.dict(os.environ, INSPECTION_EXPIRES_AT='2020-12-31T23:59:59Z'), self.assertRaisesRegex(
                ValueError, 'inspection expired'):
            delivery.make_latest(self.client, CURRENT)
        self.client.api.assert_called_once_with('releases/latest', missing=True)

    def test_only_exact_verified_digest_can_move_stable_and_then_latest(self):
        with tempfile.TemporaryDirectory() as directory:
            reader = Mock(env={})
            marks = []
            self.latest.return_value = None
            with (patch.dict(os.environ, GH_TOKEN='fixture', GITHUB_ACTOR='fixture',
                             INSPECTION_EXPIRES_AT=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()),
                  patch.object(delivery, 'checked_publication', return_value=CURRENT),
                  patch.object(delivery.audit, 'qualified_pin', return_value=PIN),
                  patch.object(delivery.origin, 'verify_candidate'),
                  patch.object(delivery.origin, 'command', return_value=Mock(stdout=b'{"Tags":[]}')) as cmd,
                  patch.object(delivery.candidate, 'verify_producer',
                               return_value=(Mock(merge=REVISION), {'dakota.json': PIN})),
                  patch.object(delivery.attestation, 'require_immutable_releases'),
                  patch.object(delivery.attestation, 'promotion_authority', side_effect=ValueError('withdrawn')) as authority,
                  patch.object(delivery.origin, 'verify_origin', side_effect=lambda *_: marks.append('origin')),
                  patch.object(delivery, 'make_latest', side_effect=lambda *_: marks.append('latest'))):
                def run(name):
                    work = Path(directory) / name
                    work.mkdir()
                    delivery.activate(self.client, reader, TAG, 33, REVISION, work)
                with self.assertRaisesRegex(ValueError, 'withdrawn'):
                    run('withdrawn')
                self.assertNotIn('copy', [c.args[0][1] for c in cmd.call_args_list])
                authority.side_effect = None
                for offset in (-1, 25):
                    deadline = datetime.now(timezone.utc) + timedelta(hours=offset)
                    with patch.dict(os.environ, INSPECTION_EXPIRES_AT=deadline.isoformat()), self.assertRaisesRegex(
                            ValueError, 'inspection expired'):
                        run(str(offset))
                self.assertNotIn('copy', [c.args[0][1] for c in cmd.call_args_list])
                run('pass')
                copies = [c.args[0] for c in cmd.call_args_list if c.args[0][1] == 'copy']
                self.assertEqual(len(copies), 1)
                self.assertEqual(copies[0][-2:], ['docker://' + PIN['nativeImage'] + '@' + PIN['nativeDigest'],
                                                 'docker://' + PIN['nativeImage'] + ':stable'])
                self.assertEqual(marks, ['origin', 'latest', 'origin'])
                self.assertTrue(authority.call_args.kwargs['activating'])

    def test_stage_runs_one_origin_check_and_stops_on_failure(self):
        attestation = delivery.attestation
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        environment = dict(QUALIFICATION_RUN='511', QUALIFICATION_ATTEMPT='1', QUALIFICATION_PR='30',
                           GITHUB_RUN_ID='12', GITHUB_RUN_ATTEMPT='3', GITHUB_OUTPUT=str(directory / 'output'))
        argv = ['attestation', 'stage', '--receipt', str(directory / 'finite-publication.json'), '--tag']
        with (patch.dict(os.environ, environment), patch.object(attestation, 'protected_dispatch', return_value=REVISION),
              patch.object(security, 'execute', side_effect=ValueError('blocked')) as scan,
              patch.object(attestation, 'ProcessPoolExecutor') as pool, patch.object(attestation, 'publish') as publish):
            submit = pool.return_value.__enter__.return_value.submit
            for tag in ('', 'finite-gnome-pilot-1-2', 'v2026.02.30.1'):
                with patch.object(sys, 'argv', argv + [tag]), self.assertRaises(ValueError):
                    attestation.main()
            for invalid in (dict(QUALIFICATION_RUN='1' * 21), dict(QUALIFICATION_ATTEMPT='1000'),
                            dict(QUALIFICATION_PR='0'), dict(QUALIFICATION_PR='01')):
                with (patch.object(sys, 'argv', argv + [RC]), patch.dict(os.environ, invalid),
                      self.assertRaisesRegex(ValueError, 'exact qualification')):
                    attestation.main()
            # Supplying the exact RC's inputs by hand cannot replace the inspection.
            self.latest.side_effect = [None, (1, RC, 32)]
            self.previous.return_value = FIRST
            with (patch.object(sys, 'argv', argv + [TAG]), patch.dict(os.environ, RC_AUDIT=''),
                  self.assertRaisesRegex(ValueError, 'exact RC audit')):
                attestation.main()
            self.latest.side_effect = None
            self.latest.return_value = (2, TAG, 33)
            scan.assert_not_called()
            submit.assert_not_called()
            with patch.object(sys, 'argv', argv + [RC]), self.assertRaisesRegex(ValueError, 'blocked'):
                attestation.main()
            submit.assert_called_once()
            publish.assert_not_called()
            scan.side_effect = None
            expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
            scan.return_value = {'expiresAt': expires}
            for tag in (RC, TAG):
                scan.reset_mock()
                with (patch.object(sys, 'argv', argv + [tag]), patch.object(attestation, 'finite_candidate') as bind):
                    attestation.main()
                    bind.assert_called_once_with(submit.return_value.result.return_value, tag)
                self.assertEqual(scan.call_count, 1)
                self.assertEqual(scan.call_args.kwargs['action'], 'signed')
                self.assertEqual(tuple(scan.call_args.kwargs[k] for k in ('run', 'attempt', 'pr')), IDS)
                self.assertIs(submit.call_args.args[0], delivery.candidate.stage)
                self.assertEqual(submit.call_args.args[2:6], (*IDS, REVISION))
            self.assertEqual(publish.call_count, 2)
            self.assertEqual((directory / 'output').read_text().splitlines(), ['expires_at=' + expires] * 2)

    def test_publication_chain_preserves_separate_read_and_write_jobs(self):
        jobs = workflow('dakota-iso-reconciliation')['jobs']
        self.assertEqual(jobs['inspect']['permissions'], {'contents': 'read', 'attestations': 'read'})
        self.assertEqual(jobs['inspect']['needs'], 'publish')
        self.assertEqual(jobs['activate']['needs'], ['publish', 'inspect'])
        self.assertEqual(jobs['promote']['needs'], 'inspect')
        self.assertEqual(jobs['publish']['env']['RC_AUDIT'], '${{ inputs.rc_audit }}')
        self.assertEqual(jobs['inspect']['outputs']['rc_audit'], '${{ github.run_id }}:${{ github.run_attempt }}')
        upload = jobs['inspect']['steps'][-1]
        self.assertEqual(upload['with']['name'],
                         'finite-public-${{ github.run_id }}-${{ github.run_attempt }}-${{ steps.inspected.outputs.tag }}-'
                         '${{ steps.inspected.outputs.release_id }}-${{ steps.inspected.outputs.expiry_epoch }}')
        self.assertEqual(jobs['promote']['steps'][-1]['env']['RC_AUDIT'], '${{ needs.inspect.outputs.rc_audit }}')
        self.assertIn('needs.inspect.outputs.expires_at', str(jobs['promote']))
        steps = jobs['publish']['steps']
        staged, = [step for step in steps if step.get('id') == 'staged']
        self.assertIn('dakota_release_attestation.py stage', staged['run'])
        self.assertEqual(staged['run'].count('nix develop'), 1)
        self.assertIn('needs.inspect.outputs.expires_at', str(jobs['activate']))
        self.assertNotIn('packages', jobs['publish']['permissions'])
        self.assertNotIn('id-token', jobs['activate']['permissions'])
        origin = workflow('dakota-native-origin')
        self.assertEqual(origin['jobs']['deliver']['needs'], 'promote')
        self.assertTrue(origin[True]['workflow_dispatch']['inputs']['release_tag']['required'])
        self.assertNotIn('setup-nix', str(origin['jobs']['qualify']))
        self.assertIn('github.ref_protected', jobs['revoke']['if'])
        coordinator = workflow('finite-delivery')
        self.assertEqual(set(coordinator[True]), {'push', 'workflow_dispatch'})
        self.assertEqual(set(coordinator['jobs']), {'start'})
        self.assertTrue(coordinator[True]['workflow_dispatch']['inputs']['qualification_pr']['required'])
        start = coordinator['jobs']['start']
        self.assertNotIn('secrets.', str(start))
        self.assertNotIn('packages', start['permissions'])


if __name__ == '__main__':
    unittest.main()
