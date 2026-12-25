"""Keep Dakota withdrawal tied to one exact release and native human review."""
from contextlib import contextmanager
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_iso_reconciliation as worker
from dakota_release_transport import tag_revision
from governed_tree import governed


REPO = worker.REPOSITORY
BOT = 'cl-decider[bot]'
HEAD = 'a' * 40
MERGE = 'b' * 40
TAG = 'finite-gnome-pilot-123-1'
PAYLOAD = {'tag': TAG, 'releaseId': 42, 'isoSha256': 'f' * 64, 'qualificationMerge': MERGE, 'producerRun': 123}
RECORD = {'schema': 1, 'kind': worker.KIND, 'payload': PAYLOAD}
BRANCH = worker.PREFIX + worker.canonical_hash(RECORD)
LEDGER_PATH = worker.LEDGER + worker.canonical_hash(RECORD) + '.json'
PULL = {'number': 7, 'state': 'closed', 'merged': True, 'user': {'type': 'Bot', 'login': BOT},
        'head': {'sha': HEAD, 'ref': BRANCH, 'repo': {'full_name': REPO}},
        'base': {'ref': 'main', 'repo': {'full_name': REPO}}}
APPROVAL = {'reviewedHead': HEAD, 'approvalMethod': 'iso-revocation-comment-review',
            'reviewSubmittedAt': '2026-12-10T18:30:00Z'}
PUBLISHED = {'published_at': '2026-12-10T18:20:00Z'}


class DakotaIsoReconciliation(unittest.TestCase):
    @contextmanager
    def services(self, attested=PAYLOAD):
        provenance = SimpleNamespace(read_attested_publication=Mock(return_value=attested))
        transport = SimpleNamespace(tag_revision=tag_revision, validate_publication=Mock(side_effect=lambda value: value),
                                    live_publication=Mock(return_value=PUBLISHED))
        with patch.dict(sys.modules, {'dakota_release_attestation': provenance, 'dakota_release_transport': transport}):
            yield provenance, transport

    @contextmanager
    def approved_pull(self, approval=APPROVAL, pull=PULL):
        with (patch.object(worker.decisions, 'api', return_value=pull),
              patch.object(worker.decisions.authority, 'document_at', return_value=RECORD),
              patch.object(worker.decisions.authority, 'verify_proposal', return_value=approval) as verify):
            yield verify

    def test_dakota_ledger_and_review_require_exact_withdrawal_command(self):
        authority = worker.decisions.authority
        self.assertEqual(authority.proposal_path(RECORD), LEDGER_PATH)
        self.assertTrue(governed(LEDGER_PATH))
        workflow = ROOT / 'scripts/ci/decision-check.py'
        spec = importlib.util.spec_from_file_location('decision_check_fixture', workflow)
        checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checker)
        self.assertTrue(checker.PROPOSAL.fullmatch(LEDGER_PATH))
        user = {'type': 'User', 'id': 123, 'login': 'maintainer'}
        review = {'id': 1, 'user': user, 'state': 'COMMENTED', 'commit_id': HEAD,
                  'body': '/decider revoke-iso ' + HEAD}
        for invalid in ({'state': 'APPROVED'}, {'body': '/decider approve ' + HEAD},
                        {'body': review['body'] + '\n'}, {'commit_id': MERGE}):
            with (self.subTest(invalid=invalid), patch.object(authority, 'approver_members', return_value={}),
                  patch.object(authority, 'eligible', return_value=True),
                  patch.object(authority, 'collection', return_value=[{**review, **invalid}]),
                  self.assertRaisesRegex(authority.HumanDecisionRequired, 'exact Comment review')):
                authority.approval(Mock(), REPO, 7, HEAD, kind=worker.KIND)
        with (patch.object(authority, 'approver_members', return_value={}),
              patch.object(authority, 'eligible', return_value=True),
              patch.object(authority, 'collection', return_value=[review])):
            accepted = authority.approval(Mock(), REPO, 7, HEAD, kind=worker.KIND)
        self.assertEqual(accepted['approvalMethod'], 'iso-revocation-comment-review')

    def test_ledger_validates_dakota_payload_through_its_own_transport(self):
        with self.services() as (_, transport):
            worker.decisions.validate_proposal_packet(RECORD)
            transport.validate_publication.assert_called_once_with(PAYLOAD)

    def test_proposal_opens_only_after_attested_publication_and_pins_auto_merge(self):
        pull = {**PULL, 'state': 'open', 'merged': False}
        client = Mock()
        client.api.side_effect = ({'object': {'sha': HEAD}}, pull)
        files = [{'filename': LEDGER_PATH, 'status': 'added'}]
        with (self.services() as (_, transport),
              patch.object(worker.decisions, 'collection', side_effect=([], files)),
              patch.object(worker.decisions, 'require_live_authority_rule') as rules,
              patch.object(worker.decisions, 'proposal_branch') as branch,
              patch.object(worker.decisions.authority, 'document_at', return_value=RECORD),
              patch.object(worker.subprocess, 'run') as enqueue):
            result = worker.propose(TAG, BOT, client)
        self.assertEqual(result, {'status': 'proposal-open', 'pullRequest': 7, 'releaseId': 42})
        transport.live_publication.assert_called_once_with(client, PAYLOAD)
        rules.assert_called_once_with()
        branch.assert_called_once_with(RECORD, LEDGER_PATH, BRANCH)
        self.assertIn('/decider revoke-iso ' + HEAD, client.api.call_args.args[2]['body'])
        enqueue.assert_called_once_with(['gh', 'pr', 'merge', '7', '--auto', '--match-head-commit', HEAD,
                                         '--repo', REPO], check=True, timeout=60)
        with self.services(attested=None), patch.object(worker.decisions, 'proposal_branch') as branch:
            with self.assertRaisesRegex(ValueError, 'attested public'):
                worker.propose(TAG, BOT, client)
        branch.assert_not_called()

    def test_only_explicit_dispatch_can_propose_and_only_audited_rc_can_promote(self):
        workflow = yaml.safe_load((ROOT / worker.WORKFLOW).read_text())
        jobs = workflow['jobs']
        options = workflow[True]['workflow_dispatch']['inputs']['operation']['options']
        self.assertEqual(options, ['publish', 'promote', 'propose', 'revoke'])
        self.assertEqual(set(jobs), set(options) | {'inspect', 'activate'})
        self.assertEqual(jobs['promote']['needs'], 'inspect')
        self.assertIn("needs.inspect.result == 'success'", jobs['promote']['if'])
        self.assertIn("endsWith(needs.inspect.outputs.tag, '-rc.1')", jobs['promote']['if'])
        self.assertIn("inputs.operation == 'promote'", jobs['inspect']['if'])
        self.assertIn('needs.inspect.outputs.release_id', str(jobs['promote']))
        condition = jobs['propose']['if']
        self.assertIn("github.event_name == 'workflow_dispatch'", condition)
        self.assertIn("inputs.operation == 'propose'", condition)
        self.assertIn('github.ref_protected', condition)
        self.assertNotIn('needs', jobs['propose'])
        self.assertNotIn('||', condition)
        self.assertEqual(jobs['promote']['permissions'],
                         {'contents': 'read', 'attestations': 'read', 'actions': 'write'})
        self.assertNotIn('review-app-token', str(jobs['promote']))
        self.assertNotIn('dakota_iso_reconciliation', str(jobs['publish']))
        self.assertIn('dakota_delivery.py promote', str(jobs['promote']))
        self.assertNotIn('issues', jobs['propose']['permissions'])

    def test_explicit_request_reopens_the_old_verified_pr_and_restores_only_its_head(self):
        closed = {**PULL, 'merged': False}
        opened = {**closed, 'state': 'open'}
        ref = {'ref': 'refs/heads/' + BRANCH, 'object': {'sha': HEAD}}
        files = [{'filename': LEDGER_PATH, 'status': 'added'}]
        for missing in (False, True):
            client = Mock()
            client.api.side_effect = [closed, *([None] if missing else []), ref, opened]
            with (self.subTest(missing=missing), self.services(),
                  patch.object(worker.decisions, 'collection', side_effect=([closed], files)),
                  patch.object(worker.decisions, 'require_live_authority_rule'),
                  patch.object(worker.decisions, 'proposal_branch') as branch,
                  patch.object(worker.decisions.authority, 'document_at', return_value=RECORD),
                  patch.object(worker.subprocess, 'run') as enqueue):
                result = worker.propose(TAG, BOT, client)
            self.assertEqual(result['pullRequest'], 7)
            self.assertEqual(result['status'], 'proposal-open')
            branch.assert_not_called()
            if missing:
                self.assertIn(call('git/refs', 'POST', {'ref': ref['ref'], 'sha': HEAD}), client.api.call_args_list)
            patch_call = client.api.call_args.args
            self.assertEqual(patch_call[:2], ('pulls/7', 'PATCH'))
            self.assertEqual(patch_call[2]['state'], 'open')
            self.assertEqual(patch_call[2]['title'], 'Withdraw Finite ISO ' + TAG)
            self.assertIn('/decider revoke-iso ' + HEAD, patch_call[2]['body'])
            enqueue.assert_called_once()

    def test_never_reopens_merged_pr_or_changed_branch(self):
        files = [{'filename': LEDGER_PATH, 'status': 'added'}]
        for merged in (True, False):
            client = Mock()
            closed = {**PULL, 'merged': merged}
            client.api.side_effect = [closed, {'ref': 'refs/heads/' + BRANCH, 'object': {'sha': MERGE}}]
            with (self.subTest(merged=merged), self.services(),
                  patch.object(worker.decisions, 'collection', side_effect=([closed], files)),
                  patch.object(worker.decisions, 'require_live_authority_rule'),
                  patch.object(worker.decisions.authority, 'document_at', return_value=RECORD),
                  patch.object(worker.subprocess, 'run') as enqueue, self.assertRaises(ValueError)):
                worker.propose(TAG, BOT, client)
            self.assertTrue(all(len(c.args) == 1 for c in client.api.call_args_list))
            enqueue.assert_not_called()

    def test_withdraws_exact_release_id_and_checks_tag_retention(self):
        client = Mock()
        client.api.return_value = None
        client.tag_target.return_value = MERGE
        delete = Mock()
        with self.services() as (_, transport), self.approved_pull() as verify:
            result = worker.revoke(7, BOT, client, delete)
        self.assertEqual(result['status'], 'revoked')
        self.assertEqual(verify.call_args_list, [call(RECORD, 7, REPO, BOT)] * 2)
        transport.live_publication.assert_called_once_with(client, PAYLOAD)
        delete.api.assert_called_once_with('releases/42', 'DELETE')
        self.assertEqual(client.api.call_args_list, [call('releases/42', missing=True),
                                                     call('releases/tags/' + TAG, missing=True)])
        client.tag_target.assert_called_once_with(TAG)

    def test_mismatched_old_or_generic_review_never_deletes(self):
        for attested, approval, message in (
            ({**PAYLOAD, 'releaseId': 7}, APPROVAL, 'differs from the attested'),
            (PAYLOAD, {**APPROVAL, 'reviewSubmittedAt': '2026-12-10T18:19:59Z'}, 'predates publication'),
            (PAYLOAD, {**APPROVAL, 'approvalMethod': 'review'}, 'exact live revocation response'),
            (PAYLOAD, {**APPROVAL, 'reviewedHead': MERGE}, 'exact live revocation response'),
        ):
            with self.subTest(message=message), self.services(attested), self.approved_pull(approval):
                delete = Mock()
                with self.assertRaisesRegex(ValueError, message):
                    worker.revoke(7, BOT, Mock(), delete)
                delete.api.assert_not_called()

    def test_already_absent_retry_never_deletes_rebound_or_unattested_release(self):
        client = Mock()
        delete = Mock()
        with self.services(attested=None), self.approved_pull() as verify:
            for response in ((None, None), (None, {'id': 43}), ({'id': 42},)):
                client.api.side_effect = response
                if response == (None, None):
                    self.assertEqual(worker.revoke(7, BOT, client, delete)['status'], 'already-unavailable')
                    self.assertEqual(verify.call_count, 1)
                else:
                    with self.assertRaisesRegex(ValueError, 'unattested or rebound'):
                        worker.revoke(7, BOT, client, delete)
        delete.api.assert_not_called()

    def test_push_derives_only_the_protected_canonical_addition(self):
        event = {'before': HEAD, 'after': MERGE, 'ref': 'refs/heads/main', 'forced': False,
                 'repository': {'full_name': REPO}}
        added = {'filename': LEDGER_PATH, 'status': 'added'}
        with (patch.object(worker.decisions, 'api', return_value={'status': 'ahead', 'files': [added]}) as api,
              patch.object(worker.decisions.authority, 'document_at', return_value=RECORD),
              patch.object(worker.decisions.authority, 'find_origin_pr', return_value=7) as locate):
            self.assertEqual(worker.push_proposal(event, MERGE, BOT), 7)
            locate.assert_called_once_with(RECORD, REPO, BOT)
            with self.assertRaisesRegex(ValueError, 'exact protected main update'):
                worker.push_proposal({**event, 'forced': True}, MERGE, BOT)
            api.return_value['files'].append(added)
            with self.assertRaisesRegex(ValueError, 'exactly one Dakota'):
                worker.push_proposal(event, MERGE, BOT)


if __name__ == '__main__':
    unittest.main()
