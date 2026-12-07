"""A stable ISO withdrawal can delete only the exact authenticated hosted artifact."""
from contextlib import contextmanager
import copy
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import native_iso_reconciliation as worker


BOT = 'ci-decider[bot]'
REPOSITORY = worker.REPOSITORY
SOURCE = 'a' * 40
PR_HEAD = '9' * 40
PAYLOAD = {
    'schema': 1, 'profile': 'finite-native', 'image': 'ghcr.io/' + REPOSITORY + '@sha256:' + 'e' * 64,
    'sourceRevision': SOURCE, 'producerRun': 42, 'qualificationAttempt': 1, 'promotionAttempt': 2,
    'isoSha256': 'f' * 64, 'artifactId': 17, 'artifactName': 'native-production-iso-finite-native-42-1',
    'artifactDigest': 'sha256:' + '0' * 64,
}
RECORD = {'schema': 1, 'kind': 'native-iso-revocation', 'payload': PAYLOAD}
ORIGIN = {'id': 3, 'full_name': REPOSITORY}
RUN = {'id': 42, 'path': '.github/workflows/build.yml', 'head_branch': 'main', 'head_sha': SOURCE,
       'repository': ORIGIN, 'head_repository': ORIGIN, 'run_attempt': 2,
       'event': 'workflow_dispatch', 'status': 'completed'}
ARTIFACT = {'id': 17, 'name': PAYLOAD['artifactName'], 'digest': PAYLOAD['artifactDigest'],
            'size_in_bytes': 12345, 'expired': False, 'created_at': '2026-12-07T12:00:01Z',
            'workflow_run': {'id': 42, 'repository_id': 3, 'head_repository_id': 3,
                             'head_branch': 'main', 'head_sha': SOURCE}}
RECEIPT = {**ARTIFACT, 'id': 18, 'name': 'native-stable-iso-publication-42-2'}
JOB = {'name': worker.PUBLISH_JOB, 'run_id': 42, 'run_attempt': 2, 'head_sha': SOURCE,
       'status': 'completed', 'conclusion': 'success',
       'steps': [{'name': worker.RECEIPT_STEP, 'status': 'completed', 'conclusion': 'success',
                                         'started_at': '2026-12-07T12:00:00Z',
                                         'completed_at': '2026-12-07T12:00:02Z'}]}
PULL = {'number': 13, 'user': {'login': BOT, 'type': 'Bot'},
        'head': {'sha': PR_HEAD, 'ref': worker.PREFIX + worker.canonical_hash(RECORD), 'repo': ORIGIN},
        'base': {'ref': 'main', 'repo': ORIGIN}, 'merged': True, 'state': 'closed'}
APPROVAL = {'reviewedHead': PR_HEAD, 'approvalMethod': 'iso-revocation-comment-review'}


class NativeIsoReconciliation(unittest.TestCase):
    def test_expected_exact_payload_only(self):
        self.assertEqual(worker.validate_publication(PAYLOAD), PAYLOAD)
        for changed in ({'artifactId': True}, {'sourceRevision': 'main'}, {'promotionAttempt': 0},
                        {'profile': 'finite-native-dev'}, {'artifactName': 'another-artifact'},
                        {'image': 'ghcr.io/closure-labs/finite:finite-native'}, {'extra': 'field'}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                worker.validate_publication({**PAYLOAD, **changed})

    def test_publication_requires_real_successful_original_attempt(self):
        with (patch.object(worker.decisions, 'collection', side_effect=([RECEIPT], [JOB])),
              patch.object(worker.decisions, 'api', return_value=RUN),
              patch.object(worker, 'read_receipt', return_value=PAYLOAD)):
            self.assertEqual(worker.publication_for(42, 2), (PAYLOAD, RUN))
        copied_job = {**JOB, 'run_attempt': 1}
        with (patch.object(worker.decisions, 'collection', side_effect=([RECEIPT], [copied_job])),
              patch.object(worker.decisions, 'api', return_value=RUN),
              patch.object(worker, 'read_receipt') as read):
            with self.assertRaisesRegex(ValueError, 'original completed'):
                worker.publication_for(42, 2)
            read.assert_not_called()

    def test_receipt_cannot_identify_a_different_source(self):
        with (patch.object(worker.decisions, 'collection', side_effect=([RECEIPT], [JOB])),
              patch.object(worker.decisions, 'api', return_value=RUN),
              patch.object(worker, 'read_receipt', return_value={**PAYLOAD, 'sourceRevision': '7' * 40})):
            with self.assertRaisesRegex(ValueError, 'different producer'):
                worker.publication_for(42, 2)

    def test_archive_inventory_is_exact(self):
        @contextmanager
        def archive(*args, **kwargs):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w') as zipped:
                zipped.writestr(worker.RECEIPT_FILE, json.dumps(PAYLOAD))
                zipped.writestr('unexpected.json', '{}')
            stream.seek(0)
            yield stream
        with patch.object(worker.archive_read, 'single_archive_reader', archive), self.assertRaises(ValueError):
            worker.read_receipt(RECEIPT)

    def revocation(self, artifact=ARTIFACT, approval=APPROVAL, pull=PULL):
        with (patch.object(worker.decisions, 'api', return_value=pull),
              patch.object(worker.decisions.authority, 'document_at', return_value=RECORD),
              patch.object(worker, 'publication_for', return_value=(PAYLOAD, RUN)),
              patch.object(worker, 'GitHubClient') as metadata,
              patch.object(worker.decisions.authority, 'verify_proposal', return_value=approval) as review):
            metadata.return_value.api.return_value = artifact
            delete = Mock()
            delete.api.side_effect = [None, None]
            result = worker.revoke(13, BOT, delete)
        return result, delete, review

    def test_revokes_only_exact_id_after_live_authorization(self):
        outcome, delete, review = self.revocation()
        review.assert_called_once_with(RECORD, 13, REPOSITORY, BOT)
        self.assertEqual(outcome['status'], 'revoked')
        self.assertEqual([call.args for call in delete.api.call_args_list],
                         [('actions/artifacts/17', 'DELETE'), ('actions/artifacts/17',)])

    def test_missing_and_expired_artifacts_do_not_require_second_deletion(self):
        for artifact in (None, {**ARTIFACT, 'expired': True}):
            with self.subTest(artifact=artifact):
                outcome, delete, review = self.revocation(artifact)
                self.assertEqual(outcome['status'], 'already-unavailable')
                delete.api.assert_not_called()
                review.assert_called_once()

    def test_refuses_another_artifact_or_an_ordinary_approval(self):
        forged = copy.deepcopy(ARTIFACT)
        forged['workflow_run']['id'] = 52
        with self.assertRaisesRegex(ValueError, 'metadata differs'):
            self.revocation(artifact=forged)
        with self.assertRaisesRegex(ValueError, 'exact live revocation response'):
            self.revocation(approval={**APPROVAL, 'approvalMethod': 'review'})

    def test_post_publication_proposal_targets_exact_head_without_approving(self):
        opened = {**PULL, 'state': 'open', 'merged': False, 'html_url': 'https://example.test/pr/13'}
        path = worker.decisions.authority.proposal_path(RECORD)
        with (patch.object(worker, 'GitHubClient') as github,
              patch.object(worker.decisions, 'collection', side_effect=([], [{'filename': path, 'status': 'added'}])),
              patch.object(worker.decisions, 'require_live_authority_rule') as gate,
              patch.object(worker.decisions, 'proposal_branch') as branch,
              patch.object(worker.decisions.authority, 'document_at', return_value=RECORD),
              patch.object(worker.subprocess, 'run') as auto_merge):
            github.return_value.api.side_effect = [ARTIFACT, {'object': {'sha': PR_HEAD}}, opened]
            result = worker.propose(PAYLOAD, RUN, BOT)
        gate.assert_called_once()
        branch.assert_called_once_with(RECORD, path, PULL['head']['ref'])
        create = github.return_value.api.call_args_list[-1]
        self.assertEqual(create.args[:2], ('pulls', 'POST'))
        self.assertIn('/decider revoke-iso ' + PR_HEAD, create.args[2]['body'])
        self.assertEqual(auto_merge.call_args.args[0],
                         ['gh', 'pr', 'merge', '13', '--auto', '--match-head-commit', PR_HEAD, '--repo', REPOSITORY])
        self.assertEqual(result['artifactId'], 17)

    def test_protected_push_discovers_only_new_merged_decision(self):
        event = {'ref': 'refs/heads/main', 'forced': False, 'before': '1' * 40, 'after': SOURCE,
                 'repository': ORIGIN}
        path = worker.decisions.authority.proposal_path(RECORD)
        changed = {'status': 'ahead', 'files': [{'filename': path, 'status': 'added'}]}
        with (patch.object(worker.decisions, 'api', return_value=changed),
              patch.object(worker.decisions.authority, 'document_at', return_value=RECORD) as document,
              patch.object(worker.decisions.authority, 'find_origin_pr', return_value=13) as origin):
            self.assertEqual(worker.push_proposal(event, SOURCE, BOT), 13)
        document.assert_called_once()
        self.assertEqual(document.call_args.args[1:], (REPOSITORY, path, SOURCE))
        origin.assert_called_once_with(RECORD, REPOSITORY, BOT)
        with (patch.object(worker.decisions, 'api', return_value={
                'status': 'ahead', 'files': [{'filename': path, 'status': 'modified'}]}),
              self.assertRaisesRegex(ValueError, 'must add exactly one')):
            worker.push_proposal(event, SOURCE, BOT)


if __name__ == '__main__':
    unittest.main()
