#!/usr/bin/env python3
"""Human rejection/revocation remains usable when accepted evidence has expired."""
import contextlib
import copy
import io
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import decision_revocation as module
import decision_controller as controller
from security_decisions import canonical_hash


def accepted(scope='candidate'):
    workflow = {'candidate': 'build.yml', 'published-audit': 'image-security.yml'}[scope]
    prefix = 'published-security' if scope == 'published-audit' else 'security'
    return {'schema': 1, 'kind': 'security-findings', 'payload': {
        'reviewScope': scope,
        'profiles': ['finite', 'finite-dev'], 'findings': [], 'disposition': 'accepted', 'supersedes': [],
        'rationale': 'Original human acceptance', 'packet': {
            'reference': 'ghcr.io/closure-labs/finite-decisions@sha256:' + 'a' * 64, 'sha256': 'b' * 64,
            'producer': {'repository': 'closure-labs/finite', 'workflow': workflow, 'runId': 1,
                         'runAttempt': 1, 'headSha': 'c' * 40,
                         'artifacts': [{'id': 10, 'name': f'{prefix}-finite-1-1', 'digest': 'sha256:' + 'd' * 64}]}}}}


class Revocations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.records = self.root / 'automation/decisions/security'
        self.records.mkdir(parents=True)
        self.parent = accepted()
        self.identity = self.write(self.parent)
        self.origin = patch.object(module.security_admission.authority, 'find_origin_pr', return_value=42)
        self.history = patch.object(module.security_admission, '_historical_provenance', return_value={'status': 'superseded-provenance'})
        self.origin.start()
        self.historical = self.history.start()
        self.addCleanup(self.origin.stop)
        self.addCleanup(self.history.stop)

    def write(self, proposal):
        identity = canonical_hash(proposal)
        (self.records / (identity + '.json')).write_text(json.dumps(proposal))
        return identity

    def create(self, identity=None):
        return module.create(identity or self.identity, 'Withdraw acceptance after incident review',
                             'closure-labs/finite', 'review[bot]', self.records)

    def test_revocation_copies_exact_snapshot_without_live_artifact_or_former_reviewer(self):
        with patch.object(module.security_admission.authority, 'verify_proposal', side_effect=AssertionError('No current parent approver required')):
            proposal = self.create()
        for field in ('reviewScope', 'profiles', 'findings', 'packet'):
            self.assertEqual(proposal['payload'][field], self.parent['payload'][field])
        self.assertEqual(proposal['kind'], 'security-revocation')
        self.assertEqual(proposal['payload']['supersedes'], [self.identity])
        self.historical.assert_called_once()
        # The new proposal still needs its own exact-head human approval; no
        # authorized publication receipt is synthesized here.
        self.assertNotIn('authority', proposal)

    def test_each_scope_can_revoke_the_same_profiles_independently(self):
        audit = self.write(accepted('published-audit'))
        for scope, identity in (('candidate', self.identity), ('published-audit', audit)):
            with self.subTest(scope=scope):
                revocation = self.create(identity)
                self.assertEqual(revocation['payload']['reviewScope'], scope)
                self.assertEqual(revocation['payload']['supersedes'], [identity])
                self.write(revocation)
                module.validate(revocation, 'closure-labs/finite', 'review[bot]', self.records)
                with self.assertRaisesRegex(ValueError, 'unique active'):
                    module.create(identity, 'Second revocation', 'closure-labs/finite', 'review[bot]', self.records)

    def test_revocation_cannot_retarget_a_different_scope(self):
        audit = self.write(accepted('published-audit'))
        revocation = self.create()
        revocation['payload']['supersedes'] = [audit]
        with self.assertRaisesRegex(ValueError, 'accepted snapshot'):
            module.validate(revocation, 'closure-labs/finite', 'review[bot]', self.records)

    def test_cross_scope_or_missing_ledger_parent_stops_revocation_before_authority_reads(self):
        for parent in (self.identity, 'e' * 64):
            with self.subTest(parent=parent):
                audit = accepted('published-audit')
                audit['payload']['supersedes'] = [parent]
                identity = self.write(audit)
                with self.assertRaises(ValueError):
                    self.create(identity)
                self.historical.assert_not_called()
                (self.records / (identity + '.json')).unlink()

    def test_retired_acceptances_are_not_available_as_revocation_targets(self):
        with patch.object(module.security_admission, 'active_paths', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'target is missing'):
                self.create()
        self.historical.assert_not_called()

    def test_partial_scope_or_alternate_packet_cannot_be_smuggled_into_revocation(self):
        proposal = self.create()
        for mutate in (lambda p: p['payload'].update(profiles=['finite']),
                       lambda p: p['payload'].pop('reviewScope'),
                       lambda p: p['payload'].update(reviewScope='published-audit'),
                       lambda p: p['payload']['packet'].update(sha256='e' * 64),
                       lambda p: p['payload'].update(disposition='accepted')):
            changed = copy.deepcopy(proposal)
            mutate(changed)
            with self.assertRaises(ValueError):
                module.validate(changed, 'closure-labs/finite', 'review[bot]', self.records)

    def test_stale_parent_and_rejected_parent_cannot_be_revoked(self):
        newer = copy.deepcopy(self.parent)
        newer['payload'].update(supersedes=[self.identity], rationale='Newer acceptance')
        latest = self.write(newer)
        with self.assertRaisesRegex(ValueError, 'unique active'):
            self.create()
        newer['payload']['disposition'] = 'rejected'
        rejected = self.write(newer)
        with self.assertRaisesRegex(ValueError, 'must be accepted'):
            module.create(rejected, 'Cannot revoke a rejection', 'closure-labs/finite', 'review[bot]', self.records)

    def test_app_required_check_validates_revocation_without_downloading_expired_scans(self):
        proposal = self.create()
        with patch.object(controller, 'ROOT', self.root), patch.dict(controller.os.environ, FINITE_REVIEW_BOT_LOGIN='review[bot]'), \
                patch.object(controller, 'producer', side_effect=AssertionError('No old artifact fetch')):
            controller.validate_proposal_packet(proposal)

    def test_only_manual_protected_revocation_can_propose(self):
        spec = importlib.util.spec_from_file_location('revocation_cli', ROOT / 'scripts/ci/decision-controller.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': controller.REPOSITORY,
               'GITHUB_REF': 'refs/heads/main', 'GITHUB_REF_PROTECTED': 'true',
               'GITHUB_WORKFLOW_REF': controller.AUDIT_WORKFLOW_REF, 'GITHUB_EVENT_NAME': 'workflow_dispatch'}
        args = ['decision-controller.py', 'revoke', '--decision-hash', self.identity, '--rationale', 'Withdraw']
        proposal = self.create()
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()), \
                patch.dict(controller.os.environ, env, clear=True), patch.object(sys, 'argv', args), \
                patch.object(cli.decision_revocation, 'create', return_value=proposal) as create, \
                patch.object(controller, 'propose', return_value=123) as propose:
            for key, value in [('GITHUB_EVENT_NAME', 'workflow_run'), ('GITHUB_EVENT_NAME', 'schedule'),
                               ('GITHUB_REF_PROTECTED', 'false'), ('GITHUB_WORKFLOW_REF', 'untrusted')]:
                with patch.dict(controller.os.environ, {key: value}), self.assertRaises(ValueError):
                    cli.main()
            for command in ('collect', 'propose', 'replay-audits'):
                with patch.object(sys, 'argv', [args[0], command, *args[2:]]), self.assertRaises(SystemExit):
                    cli.main()
            create.assert_not_called()
            propose.assert_not_called()
            cli.main()
            propose.assert_called_once_with(proposal)


if __name__ == '__main__':
    unittest.main()
