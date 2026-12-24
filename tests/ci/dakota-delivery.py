"""Exercise Finite delivery with synthetic provider, repository and registry responses."""
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_delivery as delivery
import dakota_hardware as hardware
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
FIRST = dict(CURRENT, tag=RC, channel='rc', releaseId=32)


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

    def test_physical_pass_selects_the_same_producer_once(self):
        self.latest.side_effect = [None, (1, RC, 32), (2, TAG, 33)]
        self.previous.return_value = FIRST
        with patch.object(hardware, 'verify_pass', return_value=FIRST) as verified:
            self.assertEqual(delivery.signoff(self.client, RC), (IDS, TAG))
            with self.assertRaises(ValueError):
                delivery.signoff(self.client, RC)
            verified.assert_called_once_with(self.client, RC)

    def test_unrelated_comment_never_requests_promotion(self):
        event = dict(action='created', repository=dict(full_name=delivery.REPOSITORY, id=delivery.candidate.REPOSITORY_ID),
                     issue=dict(user=hardware.BOT, url='issue'), comment=dict(user=dict(type='User'), body='pass'))
        with self.assertRaises(ValueError):
            delivery.hardware_event(self.client, event)
        self.client.api.assert_not_called()

    def test_public_audit_requires_exact_latest_id_and_fresh_security_gate(self):
        self.latest.return_value = (1, RC, 32)
        self.previous.return_value = FIRST
        with (patch.object(delivery.audit, 'audit', return_value='OK') as audit,
              patch.object(delivery.audit, 'read_inventory_file', return_value=({}, '1')),
              patch.object(delivery.audit, 'qualified_pin', return_value=PIN),
              patch.object(delivery.audit, 'qualified_source', return_value={'rev': REVISION}),
              patch.object(security, 'assess', side_effect=ValueError('stale scan'))):
            with self.assertRaisesRegex(ValueError, 'Superseded'):
                delivery.inspect(self.client, RC, 999, Path('tmp'))
            audit.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'stale scan'):
                delivery.inspect(self.client, RC, 32, Path('tmp'))
            self.assertTrue(audit.call_args.kwargs['verify_iso'])
            self.assertEqual(audit.call_args.kwargs['release_id'], 32)
        self.client.api.assert_not_called()

    def test_live_approval_must_precede_the_exact_merge(self):
        reader = Mock(env={})
        reader.api.return_value = dict(PULL, head={'sha': 'b' * 40})
        publication = dict(CURRENT, sourceRevision='b' * 40)
        with patch.object(hardware.authority, 'approval') as approval:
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

    def test_only_exact_verified_digest_can_move_stable_and_then_latest(self):
        with tempfile.TemporaryDirectory() as directory:
            reader = Mock(env={})
            marks = []
            self.latest.return_value = None
            with (patch.dict(os.environ, GH_TOKEN='fixture', GITHUB_ACTOR='fixture',
                             SCANNED_AT=datetime.now(timezone.utc).isoformat()),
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
                run('pass')
                copies = [c.args[0] for c in cmd.call_args_list if c.args[0][1] == 'copy']
                self.assertEqual(len(copies), 1)
                self.assertEqual(copies[0][-2:], ['docker://' + PIN['nativeImage'] + '@' + PIN['nativeDigest'],
                                                 'docker://' + PIN['nativeImage'] + ':stable'])
                self.assertEqual(marks, ['origin', 'latest', 'origin'])
                self.assertTrue(authority.call_args.kwargs['activating'])

    def test_stage_runs_one_origin_check_and_stops_on_failure(self):
        steps = workflow('dakota-iso-reconciliation')['jobs']['publish']['steps']
        stage = next(s['run'] for s in steps if 'dakota_release_attestation.py stage' in s.get('run', ''))
        directory = self.enterContext(tempfile.TemporaryDirectory())

        def execute(tag, **changes):
            env = dict(PATH=os.environ['PATH'], RUNNER_TEMP=directory, RECEIPT_NAME='receipt.json',
                       RELEASE_TAG=tag, QUALIFICATION_RUN='511', QUALIFICATION_ATTEMPT='1', QUALIFICATION_PR='30')
            # Exercise the actual workflow shell without running a scan or staging assets.
            stub = 'nix() { echo "$*"; [[ $FAIL != true ]]; }\n'
            result = subprocess.run(['bash', '-e', '-c', stub + stage], cwd=directory, env={**env, **changes},
                                    text=True, capture_output=True)
            return result.returncode, [line.split('python3 ', 1)[1] for line in result.stdout.splitlines()]

        for tag, verifier in ((RC, 'dakota_security.py signed'), (TAG, 'dakota_security.py signed'),
                              ('', 'dakota_native_origin.py verify')):
            with self.subTest(tag=tag):
                status, calls = execute(tag)
                self.assertEqual(status, 0)
                self.assertEqual(len(calls), 2)
                identity = ' --run 511 --attempt 1 --pr 30'
                self.assertTrue(calls[0].startswith('scripts/ci/' + verifier + identity))
                self.assertTrue(calls[1].startswith('scripts/ci/dakota_release_attestation.py stage' + identity))
                status, failed = execute(tag, FAIL='true')
                self.assertNotEqual(status, 0)
                self.assertEqual(failed, calls[:1])
        for invalid in (dict(QUALIFICATION_RUN='1' * 21), dict(QUALIFICATION_ATTEMPT='1000'),
                        dict(QUALIFICATION_PR='0'), dict(QUALIFICATION_PR='01')):
            status, calls = execute(RC, **invalid)
            self.assertNotEqual(status, 0)
            self.assertEqual(calls, [])

    def test_publication_chain_preserves_separate_read_and_write_jobs(self):
        jobs = workflow('dakota-iso-reconciliation')['jobs']
        self.assertEqual(jobs['inspect']['permissions'], {'contents': 'read', 'attestations': 'read'})
        self.assertEqual(jobs['inspect']['needs'], 'publish')
        self.assertEqual(jobs['activate']['needs'], ['publish', 'inspect'])
        self.assertEqual(jobs['hardware']['needs'], 'inspect')
        self.assertIn('dakota_security.py signed', str(jobs['publish']))
        self.assertIn('needs.inspect.outputs.scanned_at', str(jobs['activate']))
        self.assertNotIn('packages', jobs['publish']['permissions'])
        self.assertNotIn('id-token', jobs['activate']['permissions'])
        self.assertEqual(workflow('dakota-native-origin')['jobs']['deliver']['needs'], 'promote')
        start = workflow('finite-delivery')['jobs']['start']
        self.assertNotIn('secrets.', str(start))
        self.assertNotIn('packages', start['permissions'])


if __name__ == '__main__':
    unittest.main()
