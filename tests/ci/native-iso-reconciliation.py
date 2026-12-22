"""A stable ISO withdrawal can delete only the exact authenticated hosted artifact."""
from contextlib import contextmanager
import copy
import io
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import Mock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/ci'))
import native_iso_reconciliation as worker
import native_iso_recovery as recovery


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
    def test_callbacks_follow_dispatched_builds_and_keep_withdrawal_recovery(self):
        import yaml

        workflow = yaml.safe_load((Path(__file__).resolve().parents[2] / worker.WORKFLOW).read_text())
        events = workflow.get('on', workflow.get(True))
        self.assertEqual(events['workflow_run'], {'workflows': ['Build Finite'], 'branches': ['main'],
                                                  'types': ['completed']})
        self.assertEqual(events['push'], {'branches': ['main'], 'paths': ['automation/decisions/native-iso/**']})
        self.assertEqual(events['workflow_dispatch']['inputs']['operation']['options'], ['propose', 'revoke'])
        proposal = workflow['jobs']['propose']
        guard = proposal['if']
        self.assertIn("github.event.workflow_run.event == 'workflow_dispatch'", guard)
        excluded = re.findall(r"github\.event\.workflow_run\.display_title != '([^']+)'", guard)
        build = yaml.safe_load((Path(__file__).resolve().parents[2] / '.github/workflows/build.yml').read_text())
        targets = build[True]['workflow_dispatch']['inputs']['target']['options']
        self.assertEqual(build['run-name'], "Build Finite${{ inputs.target && format(' [target:{0}]', inputs.target) || '' }}")
        # Retried historical Vintage and Native Dev builds never generated stable media.
        retired = {'finite', 'finite-dev', 'finite-native-dev'}
        self.assertTrue(retired.isdisjoint(targets))
        self.assertIn('finite-vintage-pair', targets)
        self.assertNotIn('finite-native', targets)
        nonproducers = set(targets) | retired
        self.assertEqual(set(excluded), {f'Build Finite [target:{target}]' for target in nonproducers})
        self.assertEqual(guard.count('display_title'), len(excluded))
        self.assertIn("github.event.workflow_run.head_branch == 'main'", guard)
        self.assertIn('github.event.workflow_run.head_repository.full_name == github.repository', guard)
        self.assertNotRegex(guard, r"push|schedule|conclusion")
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.operation == 'propose'", guard)
        token = next(step for step in proposal['steps'] if step.get('id') == 'review-token')
        self.assertEqual(token['if'], "steps.publication.outputs.published == 'true'")
        revoke = workflow['jobs']['revoke']['if']
        self.assertIn("github.event_name == 'push'", revoke)
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.operation == 'revoke'", revoke)

    def test_both_withdrawal_jobs_prepare_secretspec_before_requesting_app_tokens(self):
        import yaml

        workflow = yaml.safe_load((Path(__file__).resolve().parents[2] / worker.WORKFLOW).read_text())
        for operation in ('propose', 'revoke'):
            with self.subTest(operation=operation):
                steps = workflow['jobs'][operation]['steps']
                setup, = [step for step in steps if step.get('uses') == '$/.github/actions/setup-nix']
                token, = [step for step in steps if step.get('uses') == '$/.github/actions/review-app-token']
                checkout = next(step for step in steps if step.get('uses', '').startswith('actions/checkout@'))
                self.assertLess(steps.index(checkout), steps.index(setup))
                self.assertLess(steps.index(setup), steps.index(token))
                self.assertEqual(setup['with'], {'job-profile': 'controller'})
                self.assertEqual(setup.get('if'), token.get('if'))
                if operation == 'propose':
                    publication = next(step for step in steps if step.get('id') == 'publication')
                    self.assertLess(steps.index(publication), steps.index(setup))
                    self.assertEqual(setup['if'], "steps.publication.outputs.published == 'true'")
                else:
                    self.assertNotIn('if', setup)

    def test_expected_exact_payload_only(self):
        self.assertEqual(worker.validate_publication(PAYLOAD), PAYLOAD)
        for changed in ({'artifactId': True}, {'sourceRevision': 'main'}, {'promotionAttempt': 0},
                        {'profile': 'finite-native-dev'}, {'artifactName': 'another-artifact'},
                        {'image': 'ghcr.io/closure-labs/finite:finite-native'}, {'extra': 'field'}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                worker.validate_publication({**PAYLOAD, **changed})

    def test_publication_requires_real_successful_original_attempt(self):
        # Manual recovery must still authenticate older push and scheduled publications.
        for event in ('workflow_dispatch', 'push', 'schedule'):
            run = {**RUN, 'event': event}
            with (self.subTest(event=event),
                  patch.object(worker.decisions, 'collection', side_effect=([RECEIPT], [JOB])),
                  patch.object(worker.decisions, 'api', return_value=run),
                  patch.object(worker, 'read_receipt', return_value=PAYLOAD)):
                self.assertEqual(worker.publication_for(42, 2), (PAYLOAD, run))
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


class NativeIsoFallback(unittest.TestCase):
    def setUp(self):
        self.payload = {**PAYLOAD, 'promotionAttempt': 1}
        self.intent = {key: self.payload[key] for key in (*recovery.IDENTITY_FIELDS, 'schema', 'promotionAttempt')}
        self.intent.update(kind='native-stable-iso-intent', installationSha256='6' * 64, ciphertextArtifactId=16,
                           ciphertextArtifactDigest='sha256:' + '5' * 64, previousDigest='', recipient='age1' + 'q' * 58)
        self.repo = {'id': recovery.transport.REPOSITORY_ID, 'full_name': REPOSITORY}
        self.run = {**RUN, 'run_attempt': 1, 'repository': self.repo, 'head_repository': self.repo,
                    'run_started_at': '2026-12-07T12:00:00Z'}
        origin = {**ARTIFACT['workflow_run'], 'repository_id': self.repo['id'], 'head_repository_id': self.repo['id']}
        self.intent_archive = {**ARTIFACT, 'id': 22, 'name': 'native-stable-iso-intent-42-1', 'workflow_run': origin}
        self.exact_media = {**ARTIFACT, 'created_at': '2026-12-07T12:02:01Z', 'workflow_run': origin}
        self.record_archive = {**RECEIPT, 'created_at': '2026-12-07T12:13:01Z', 'workflow_run': origin}
        self.original = [self.step(recovery.INTENT_STEP, 0), self.step(worker.TAG_STEP, 1),
                         self.step(recovery.UPLOAD_STEP, 2)]
        self.recording = [self.step(worker.TAG_STEP, 10), self.step(worker.RECORD_STEP, 12),
                          self.step(worker.RECEIPT_STEP, 13)]
        self.job_conclusions = {}
        self.archives = {self.intent_archive['name']: [self.intent_archive], ARTIFACT['name']: [self.exact_media]}
        for attribute, target, method, kwargs in (
            ('api', worker.decisions, 'api', {'side_effect': self.run_api}),
            ('collection', worker.decisions, 'collection', {'side_effect': self.collection_api}),
            ('load_intent', recovery, 'load_intent', {'return_value': self.intent}),
            ('verify_archive', recovery, 'verify_archive', {}),
            ('media', worker, 'media_metadata', {'return_value': self.exact_media}),
            ('receipt', worker, 'read_receipt', {'return_value': self.payload}),
        ):
            handle = patch.object(target, method, **kwargs)
            setattr(self, attribute, handle.start())
            self.addCleanup(handle.stop)

    def step(self, name, minute, conclusion='success'):
        return {'name': name, 'status': 'completed', 'conclusion': conclusion,
                'started_at': f'2026-12-07T12:{minute:02}:00Z',
                'completed_at': f'2026-12-07T12:{minute:02}:02Z'}

    def run_api(self, endpoint):
        if endpoint.endswith('/attempts/1'):
            return self.run
        return {**self.run, 'run_attempt': 2, 'run_started_at': '2026-12-07T12:09:00Z'}

    def collection_api(self, endpoint, key):
        if key == 'jobs':
            attempt = int(endpoint.split('/')[-2])
            return [{**JOB, 'run_attempt': attempt, 'conclusion': self.job_conclusions.get(attempt, 'success'),
                     'steps': self.original if attempt == 1 else self.recording}]
        return self.archives.get(endpoint.split('?name=')[1], [])

    def interrupt_receipt(self, attempt, conclusion):
        self.job_conclusions[attempt] = conclusion
        if attempt == 1:
            self.original[3:] = [self.step(worker.RECORD_STEP, 3), self.step(worker.RECEIPT_STEP, 4, conclusion)]
            artifact = {**self.record_archive, 'name': 'native-stable-iso-publication-42-1',
                        'created_at': '2026-12-07T12:04:01Z'}
        else:
            self.recording[2] = {**self.recording[2], 'conclusion': conclusion}
            artifact = self.record_archive
        self.archives[artifact['name']] = [artifact]
        return artifact

    def test_interrupted_final_receipt_only_corroborates_original_official_media(self):
        for conclusion in ('failure', 'cancelled'):
            with self.subTest(conclusion=conclusion):
                self.interrupt_receipt(1, conclusion)
                self.verify_archive.reset_mock()
                self.assertIsInstance(worker.publication_for(42, 1), worker.InterruptedReceipt)
                self.assertEqual(worker.publication_or_recovery(42, 1, verify_media=False), (self.payload, self.run))
                self.verify_archive.assert_not_called()
                self.assertEqual(worker.publication_or_recovery(42, 1), (self.payload, self.run))
                self.verify_archive.assert_called_once_with(self.exact_media, self.intent)

    def test_interrupted_recording_of_recovered_media_follows_original_promotion(self):
        self.interrupt_receipt(2, 'failure')
        self.original[2] = {**self.original[2], 'conclusion': 'failure'}
        self.assertEqual(worker.publication_or_recovery(42, 2), (self.payload, self.run))
        self.verify_archive.assert_called_once_with(self.exact_media, self.intent)

    def test_withdrawal_recovery_rejects_ambiguous_historical_uploads(self):
        for artifact in (self.intent_archive, self.exact_media):
            with self.subTest(name=artifact['name']), patch.dict(self.archives, {
                    artifact['name']: [artifact, {**artifact, 'id': 91}]}):
                with self.assertRaisesRegex(ValueError, 'Ambiguous original'):
                    worker.publication_or_recovery(42, 1)
        self.verify_archive.assert_not_called()

    def test_withdrawal_recovery_rejects_changed_issuer_or_attempt(self):
        for change in ({'producerRun': 43}, {'sourceRevision': '9' * 40}, {'ciphertextArtifactId': False},
                       {'recipient': 'missing'}, {'promotionAttempt': 2}):
            with self.subTest(change=change), patch.dict(self.intent, change), self.assertRaises(ValueError):
                worker.publication_or_recovery(42, 1)
        for change in ({'run_attempt': 2}, {'head_branch': 'topic'},
                       {'head_repository': {**self.repo, 'id': 8}}):
            with self.subTest(change=change), patch.dict(self.run, change), self.assertRaisesRegex(
                    ValueError, 'exact completed protected producer'):
                worker.publication_or_recovery(42, 1)
        self.verify_archive.assert_not_called()

    def test_expired_original_can_only_confirm_an_exact_prior_withdrawal(self):
        expired = {**self.exact_media, 'expired': True}
        self.archives[expired['name']] = [expired]
        self.media.return_value = expired
        self.assertIsNone(worker.publication_or_recovery(42, 1))
        self.assertIsNone(worker.publication_or_recovery(42, 1, approved_withdrawal={**self.payload, 'artifactId': 99}))
        self.assertEqual(worker.publication_or_recovery(42, 1, approved_withdrawal=self.payload),
                         (self.payload, self.run))
        self.verify_archive.assert_not_called()

    def test_rejects_interrupted_receipts_outside_the_bound_attempt_or_protected_steps(self):
        artifact = self.interrupt_receipt(1, 'failure')
        for change in ({'created_at': '2026-12-07T12:05:01Z'}, {'expired': True},
                       {'size_in_bytes': worker.RECEIPT_LIMIT + 1},
                       {'workflow_run': {**artifact['workflow_run'], 'head_sha': '9' * 40}}):
            with self.subTest(change=change):
                self.archives[artifact['name']] = [{**artifact, **change}]
                with self.assertRaisesRegex(ValueError, 'does not match the protected publication upload'):
                    worker.publication_or_recovery(42, 1)
        self.archives[artifact['name']] = [artifact, {**artifact, 'id': 29}]
        with self.assertRaisesRegex(ValueError, 'Ambiguous Native stable ISO publication receipts'):
            worker.publication_or_recovery(42, 1)
        self.archives[artifact['name']] = [artifact]
        self.run['run_started_at'] = '2026-12-07T12:04:01Z'
        with self.assertRaisesRegex(ValueError, 'predates its recording attempt'):
            worker.publication_or_recovery(42, 1)
        self.run['run_started_at'] = '2026-12-07T12:00:00Z'
        for position in (1, 2, 3):
            step = self.original[position]
            self.original[position] = {**step, 'conclusion': 'failure'}
            with self.subTest(step=step['name']), self.assertRaisesRegex(ValueError, 'lacks its'):
                worker.publication_or_recovery(42, 1)
            self.original[position] = step
        self.verify_archive.assert_not_called()

    def test_interrupted_receipt_rejects_conflicts_and_cannot_restore_unavailable_media(self):
        self.interrupt_receipt(1, 'failure')
        self.receipt.return_value = {**self.payload, 'artifactDigest': 'sha256:' + 'b' * 64}
        with self.assertRaisesRegex(ValueError, 'differs from the original protected media'):
            worker.publication_or_recovery(42, 1)
        self.receipt.return_value = self.payload
        self.archives.pop(self.intent_archive['name'])
        with self.assertRaisesRegex(ValueError, 'lacks its original protected upload'):
            worker.publication_or_recovery(42, 1)
        self.archives[self.intent_archive['name']] = [self.intent_archive]
        self.verify_archive.side_effect = ValueError('fixture ISO checksum mismatch')
        with self.assertRaisesRegex(ValueError, 'ISO checksum mismatch'):
            worker.publication_or_recovery(42, 1)
        self.verify_archive.side_effect = None
        self.verify_archive.reset_mock()
        self.media.side_effect = [self.exact_media, {**self.exact_media, 'expired': True}]
        with self.assertRaisesRegex(ValueError, 'changed during archive verification'):
            worker.publication_or_recovery(42, 1)
        self.media.side_effect = None
        self.verify_archive.reset_mock()
        self.archives.pop(ARTIFACT['name'])
        self.media.return_value = None
        self.assertIsNone(worker.publication_or_recovery(42, 1))
        self.assertEqual(worker.publication_or_recovery(42, 1, approved_withdrawal=self.payload),
                         (self.payload, self.run))
        self.verify_archive.assert_not_called()

    def test_discovery_checks_provenance_then_proposal_hashes_the_original_iso(self):
        self.assertEqual(worker.publication_or_recovery(42, 1, verify_media=False), (self.payload, self.run))
        self.verify_archive.assert_not_called()
        self.assertEqual(worker.publication_or_recovery(42, 1), (self.payload, self.run))
        self.verify_archive.assert_called_once_with(self.exact_media, self.intent)

    def test_no_readiness_before_successful_tag_and_actual_plaintext_upload(self):
        for position, replacements in ((1, ('failure', 'cancelled')), (2, ('skipped',))):
            original = self.original[position]
            for result in replacements:
                with self.subTest(result=result):
                    self.original[position] = {**original, 'conclusion': result}
                    self.assertIsNone(worker.publication_or_recovery(42, 1))
            self.original[position] = original
        self.archives.pop(ARTIFACT['name'])
        self.assertIsNone(worker.publication_or_recovery(42, 1))
        self.verify_archive.assert_not_called()

    def test_lost_upload_output_recovers_live_exact_bytes_but_never_mismatched_bytes(self):
        self.original[2] = {**self.original[2], 'conclusion': 'failure'}
        self.assertEqual(worker.publication_or_recovery(42, 1), (self.payload, self.run))
        self.verify_archive.side_effect = ValueError('ISO bytes differ')
        with self.assertRaisesRegex(ValueError, 'ISO bytes differ'):
            worker.publication_or_recovery(42, 1)

    def test_rejects_wrong_intent_time_and_wrong_raw_upload_time(self):
        name = self.intent_archive['name']
        self.archives[name] = [{**self.intent_archive, 'created_at': '2026-12-07T12:01:01Z'}]
        with self.assertRaisesRegex(ValueError, 'do not follow protected order'):
            worker.publication_or_recovery(42, 1)
        self.archives[name] = [self.intent_archive]
        other = {**self.exact_media, 'created_at': '2026-12-07T12:05:01Z'}
        self.archives[ARTIFACT['name']] = [other]
        self.media.return_value = other
        with self.assertRaisesRegex(ValueError, 'differs from its original protected upload'):
            worker.publication_or_recovery(42, 1)
        self.verify_archive.assert_not_called()

    def test_deleted_fallback_media_can_only_report_an_authenticated_exact_response_unavailable(self):
        self.archives.pop(ARTIFACT['name'])
        self.media.return_value = None
        self.assertIsNone(worker.publication_or_recovery(42, 1))
        self.assertEqual(worker.publication_or_recovery(42, 1, approved_withdrawal=self.payload),
                         (self.payload, self.run))
        other = {**self.payload, 'isoSha256': 'a' * 64}
        with self.assertRaisesRegex(ValueError, 'differs from the approved withdrawal'):
            worker.publication_or_recovery(42, 1, approved_withdrawal=other)
        self.verify_archive.assert_not_called()

    def test_later_final_receipt_keeps_original_attempt_after_the_iso_disappears(self):
        self.archives[self.record_archive['name']] = [self.record_archive]
        self.archives.pop(ARTIFACT['name'])
        self.media.return_value = None
        self.original[2] = {**self.original[2], 'conclusion': 'failure'}
        final = (self.payload, self.run_api('/attempts/2'))
        self.assertEqual(worker.publication_for(42, 2), final)
        self.assertEqual(worker.publication_or_recovery(42, 1, approved_withdrawal=self.payload), final)
        self.original[1] = {**self.original[1], 'conclusion': 'failure'}
        with self.assertRaisesRegex(ValueError, 'lacks its original protected upload'):
            worker.publication_for(42, 2)
        self.verify_archive.assert_not_called()


if __name__ == '__main__':
    unittest.main()
