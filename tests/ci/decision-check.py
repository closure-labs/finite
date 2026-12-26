#!/usr/bin/env python3
import importlib.util
import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
spec = importlib.util.spec_from_file_location('check', ROOT / 'scripts/ci/decision-check.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
spec = importlib.util.spec_from_file_location('fixtures', ROOT / 'tests/ci/decision-authority.py')
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
REPO, BOT, HEAD, MERGE = fixtures.REPO, fixtures.BOT, fixtures.HEAD, fixtures.MERGE


def security_proposal(rationale, profiles=('finite',), supersedes=(), *, scope='candidate'):
    workflow = 'image-security.yml' if scope == 'published-audit' else 'build.yml'
    return {'schema': 1, 'kind': 'security-findings',
            'payload': {'reviewScope': scope, 'profiles': list(profiles), 'findings': [], 'disposition': 'accepted',
                        'supersedes': list(supersedes), 'rationale': rationale,
                        'packet': {'reference': 'ghcr.io/closure-labs/finite-decisions@sha256:' + 'f' * 64,
                                   'sha256': 'd' * 64, 'producer': {
                                       'repository': REPO, 'workflow': workflow, 'runId': 1, 'runAttempt': 1,
                                       'headSha': HEAD, 'artifacts': [
                                           {'id': 10, 'name': 'security-finite-1-1', 'digest': 'sha256:' + 'c' * 64}]}}}}


PROPOSAL = security_proposal('Test decision')


def proposal_bytes(proposal):
    return json.dumps(proposal).encode()


def blob_sha(raw):
    return hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()


def ledger_tree(*proposals):
    return {'truncated': False, 'tree': [
        {'path': mod.authority.proposal_path(proposal), 'type': 'blob', 'mode': '100644',
         'sha': blob_sha(proposal_bytes(proposal))} for proposal in proposals]}


class GitHub(fixtures.GitHub):
    def __init__(self):
        super().__init__()
        self.pr.update(merged=False, state='open', merge_commit_sha=None)
        self.pr['base']['sha'] = fixtures.MAIN
        self.pr['head']['ref'] = 'feature'
        self.queue_refs = []
        self.collector = {'path': mod.COLLECTOR, 'repository': {'full_name': REPO},
                          'status': 'completed', 'conclusion': 'success', 'event': 'pull_request_review',
                          'head_sha': HEAD, 'head_branch': 'feature', 'head_repository': {'full_name': REPO},
                          'pull_requests': [{'number': 7}]}
        self.queued_proposal(PROPOSAL)

    def queued_proposal(self, proposal, prior=(), head=HEAD, target=MERGE):
        self.proposal = proposal
        self.pr['head']['sha'] = head
        self.reviews[0]['commit_id'] = head
        self.files = [{'filename': mod.authority.proposal_path(proposal), 'status': 'added'}]
        self.head_tree = ledger_tree(proposal)
        self.queue_tree = ledger_tree(*prior, proposal)
        self.queue_sha = self.queue_tree_sha = target
        self.queued_documents = {mod.authority.proposal_path(item): item for item in prior}

    def __call__(self, endpoint):
        if '/actions/runs/' in endpoint:
            return self.collector
        if endpoint.endswith(('?state=open&base=main&head=closure-labs%3Afeature&per_page=100&page=1',
                              '?state=open&base=main&per_page=100&page=1')):
            return [{'number': 7}]
        if endpoint.endswith('/git/matching-refs/heads/gh-readonly-queue/main/pr-7-'):
            return self.queue_refs
        if '/git/ref/heads/gh-readonly-queue/' in endpoint:
            return {'object': {'sha': self.queue_sha}}
        if endpoint == f'repos/{REPO}/git/trees/{self.pr["head"]["sha"]}?recursive=1':
            return self.head_tree
        if endpoint == f'repos/{REPO}/git/trees/{self.queue_tree_sha}?recursive=1':
            return self.queue_tree
        for path, document in self.queued_documents.items():
            if endpoint == f'repos/{REPO}/contents/{path}?ref={self.queue_tree_sha}':
                self.calls.append(endpoint)
                raw = proposal_bytes(document)
                return {'type': 'file', 'sha': blob_sha(raw), 'encoding': 'base64', 'size': len(raw),
                        'content': base64.b64encode(raw).decode()}
        return super().__call__(endpoint)


class PacketRegistry(unittest.TestCase):
    def test_other_decisions_still_validate_without_registry_access(self):
        with (mock.patch.dict(mod.os.environ, {}, clear=True),
              mock.patch('decision_controller.validate_proposal_packet') as validate,
              mock.patch.object(mod.subprocess, 'run') as login):
            for kind in ('release-set', 'security-revocation', mod.authority.DAKOTA_ISO_REVOCATION,
                         mod.authority.NATIVE_ISO_REVOCATION):
                mod.validate_proposal_packet({'kind': kind})
                validate.assert_called_with({'kind': kind})
            login.assert_not_called()

    def test_security_findings_use_private_login_and_cleanup_even_on_validation_failure(self):
        env = {'GITHUB_ACTOR': 'actor', 'REGISTRY_TOKEN': 'registry-fixture', 'GH_TOKEN': 'app-fixture',
               'DOCKER_CONFIG': 'original'}
        with (mock.patch.dict(mod.os.environ, env),
              mock.patch.object(mod.subprocess, 'run') as login,
              mock.patch('decision_controller.validate_proposal_packet') as validate):
            def reject(proposal):
                login.assert_called_once()
                args, options = login.call_args
                self.assertEqual(args[0], ['oras', 'login', 'ghcr.io', '--username', 'actor', '--password-stdin'])
                self.assertTrue(options['check'])
                self.assertEqual(options['input'], env['REGISTRY_TOKEN'])
                self.assertNotIn('GH_TOKEN', options['env'])
                config = options['env']['DOCKER_CONFIG']
                self.assertEqual(config, mod.os.environ['DOCKER_CONFIG'])
                self.assertEqual(Path(config).stat().st_mode & 0o777, 0o700)
                raise ValueError('invalid packet')
            validate.side_effect = reject
            with self.assertRaisesRegex(ValueError, 'invalid packet'):
                mod.validate_proposal_packet(PROPOSAL)
            validate.assert_called_once_with(PROPOSAL)
            self.assertFalse(Path(login.call_args.kwargs['env']['DOCKER_CONFIG']).exists())
            self.assertEqual(mod.os.environ['DOCKER_CONFIG'], 'original')

    def test_failed_or_missing_login_cannot_validate_a_security_packet(self):
        env = {'GITHUB_ACTOR': 'actor', 'PATH': '/bin'}
        with (mock.patch.dict(mod.os.environ, env, clear=True),
              mock.patch.object(mod.subprocess, 'run', side_effect=mod.subprocess.TimeoutExpired('oras', 60)) as login,
              mock.patch('decision_controller.validate_proposal_packet') as validate):
            with self.assertRaises(mod.authority.AuthorityError):
                mod.validate_proposal_packet(PROPOSAL)
            login.assert_not_called()
            mod.os.environ['REGISTRY_TOKEN'] = 'registry-fixture'
            with self.assertRaises(mod.subprocess.TimeoutExpired):
                mod.validate_proposal_packet(PROPOSAL)
            self.assertNotIn('DOCKER_CONFIG', mod.os.environ)
            self.assertFalse(Path(login.call_args.kwargs['env']['DOCKER_CONFIG']).exists())
            validate.assert_not_called()


class Checks(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(mod, 'validate_proposal_packet', return_value={})
        self.packet_validator = patcher.start()
        self.addCleanup(patcher.stop)

    def test_regular_pr_passes_without_approval(self):
        api = GitHub()
        api.files = [{'filename': 'recipes/finite.yml', 'status': 'modified'}]
        api.reviews = []
        self.assertEqual(mod.check_pr(REPO, 7, BOT, github=api)['status'], 'not-required')

    def test_incomplete_file_list_cannot_claim_no_review_is_required(self):
        row = {'filename': 'docs/one.md', 'status': 'modified'}
        for files in ([row, row], [{**row, 'status': 'renamed'}], [{'filename': 'docs/one.md'}]):
            api = GitHub()
            api.files = files
            api.pr['changed_files'] = len(files)
            api.reviews = []
            with self.subTest(files=files), self.assertRaises(mod.authority.AuthorityError):
                mod.check_pr(REPO, 7, BOT, github=api)

    def test_regular_pr_rechecks_base_and_inventory_before_returning(self):
        api = GitHub()
        api.files = [{'filename': 'docs/one.md', 'status': 'modified'}]
        api.reviews = []
        for field, change in (('ref', 'other'), ('repo', {'full_name': 'other/finite'}),
                              ('sha', MERGE), ('changed_files', 2), ('changed_files', True)):
            latest = deepcopy(api.pr)
            (latest if field == 'changed_files' else latest['base'])[field] = change
            with self.subTest(field=field, change=change), self.assertRaisesRegex(
                    mod.authority.AuthorityError, 'PR changed'):
                mod.check_pr(REPO, 7, BOT, github=mock.Mock(side_effect=[api.pr, api.files, latest]))

    def test_governance_requires_current_exact_human_review(self):
        for path in ('.github/workflows/build.yml', 'lib/vm-tools.nix'):
            with self.subTest(path=path):
                api = GitHub()
                api.files = [{'filename': path, 'status': 'modified'}]
                self.assertEqual(mod.check_pr(REPO, 7, BOT, github=api)['status'], 'authorized')
                api.reviews = []
                with self.assertRaises(mod.authority.AuthorityError):
                    mod.check_pr(REPO, 7, BOT, github=api)

    def test_all_gnome_qualification_inputs_can_supply_human_approval_evidence(self):
        # A successful ungoverned check cannot authorize GNOME publication.
        # Exercise both existing paths and future additions under tracked roots.
        import dakota_release_candidate as candidate
        for path in sorted(candidate.INPUTS):
            self.assertTrue(mod.governed(path), path)
        for prefix in candidate.INPUT_ROOTS:
            self.assertTrue(mod.governed(prefix + 'nested/new-input'), prefix)
        for path in ('docs/README.md', 'sources.md', 'patches/other/fix.patch',
                     'tests/nix/other.py', 'files/system/usr/share/finite/README.md'):
            self.assertFalse(mod.governed(path), path)

    def test_dakota_update_inputs_require_review_of_the_same_content_in_the_merge_queue(self):
        for path in ('sources/dakota.json', 'sources/dakota-uki-verifier.json',
                     'sources/dakota-community-nix.json', 'lib/home-catalog.nix', 'devenv.lock',
                     'files/system/usr/share/finite/secure-boot/finite-boot.pem',
                     'patches/nix/community-required-userns.patch', 'tests/nix/community-resume-416.py',
                     'experiments/dakota-foundation/native/Containerfile',
                     'experiments/dakota-foundation/uki/apparmor.nix',
                     'files/dakota/apparmor/foundation-dakota-apparmor-verify',
                     'files/dakota/iso/home-first-login', 'scripts/dakota/qualify-iso-home.sh',
                     'scripts/native-installer/qualify-iso.py', 'tests/dakota/iso.py',
                     'tests/integration/gnome-flatpak.sh', 'tests/integration/gnome-flatpak-frame.py',
                     'tests/integration/gnome-homebrew.sh'):
            with self.subTest(path=path):
                api = GitHub()
                api.files = [{'filename': path, 'status': 'modified'}]
                api.head_tree = {'truncated': False, 'tree': [
                    {'path': path, 'type': 'blob', 'mode': '100644', 'sha': 'a' * 40}]}
                api.queue_tree = deepcopy(api.head_tree)
                api.reviews[0].update(state='COMMENTED', body='/decider approve ' + HEAD)
                result = mod.check_pr(REPO, 7, BOT, target_sha=MERGE, github=api)
                self.assertEqual(result['status'], 'authorized')
                self.assertEqual(result['governedPaths'], [path])
                api.queue_tree['tree'][0]['sha'] = 'b' * 40
                with self.assertRaisesRegex(mod.authority.AuthorityError, 'differs from approved PR head'):
                    mod.check_pr(REPO, 7, BOT, target_sha=MERGE, github=api)
                api.reviews = []
                with self.assertRaises(mod.authority.HumanDecisionRequired):
                    mod.check_pr(REPO, 7, BOT, github=api)

    def test_team_author_can_submit_governance_and_proposals(self):
        api = GitHub()
        api.pr['user'] = {'id': 1, 'type': 'User', 'login': 'maintainer'}
        self.assertEqual(mod.check_pr(REPO, 7, BOT, github=api)['status'], 'authorized')
        api.files = [{'filename': 'scripts/bluebuild/security-policy.py', 'status': 'modified'}]
        self.assertEqual(mod.check_pr(REPO, 7, BOT, github=api)['status'], 'authorized')

    def test_outside_author_cannot_submit_governed_changes(self):
        api = GitHub()
        api.pr['user'] = {'id': 99, 'type': 'User', 'login': 'outsider'}
        api.files = [{'filename': 'scripts/ci/decision-authority.py', 'status': 'modified'}]
        with self.assertRaises(mod.authority.AuthorityError):
            mod.check_pr(REPO, 7, BOT, github=api)

    def test_self_approval_comment_review_passes_governed_check(self):
        api = GitHub()
        api.pr['user'] = api.reviews[0]['user'].copy()
        api.reviews[0].update(state='COMMENTED', body='/decider approve ' + HEAD)
        self.assertEqual(mod.check_pr(REPO, 7, BOT, github=api)['status'], 'authorized')

    def test_exact_canonical_bot_proposal(self):
        self.assertEqual(mod.check_pr(REPO, 7, BOT, github=GitHub())['status'], 'authorized')

    def test_native_iso_revocation_rechecks_the_exact_proposal_in_the_merge_queue(self):
        api = GitHub()
        api.queued_proposal(fixtures.NATIVE_ISO_REVOCATION)
        with self.assertRaisesRegex(mod.authority.HumanDecisionRequired, '/decider revoke-iso'):
            mod.check_pr(REPO, 7, BOT, target_sha=MERGE, github=api)
        self.packet_validator.assert_not_called()
        api.reviews[0].update(state='COMMENTED', body='/decider revoke-iso ' + HEAD)
        self.assertEqual(mod.check_pr(REPO, 7, BOT, github=api)['status'], 'authorized')
        self.assertEqual(mod.check_pr(REPO, 7, BOT, target_sha=MERGE, github=api)['status'], 'authorized')
        changed = {**api.proposal, 'payload': {'artifactId': 999}}
        api.queued_documents[mod.authority.proposal_path(api.proposal)] = changed
        with self.assertRaisesRegex(mod.authority.AuthorityError, 'differs from exact approved PR head'):
            mod.check_pr(REPO, 7, BOT, target_sha=MERGE, github=api)

    def test_proposal_and_nonproposal_governance_each_validate_review_once(self):
        for proposal in (True, False):
            api = GitHub()
            if not proposal:
                api.files = [{'filename': '.github/workflows/build.yml', 'status': 'modified'}]
            with self.subTest(proposal=proposal), mock.patch.object(
                    mod.authority, 'approval', wraps=mod.authority.approval) as approval:
                self.assertEqual(mod.check_pr(REPO, 7, BOT, github=api)['status'], 'authorized')
                self.assertEqual(approval.call_count, 1)
                self.assertEqual(sum('/reviews?' in call for call in api.calls), 1)

    def test_consolidated_proposal_check_rejects_withdrawal_stale_head_and_lost_eligibility(self):
        mutations = [lambda api: api.reviews.clear(),
                     lambda api: api.reviews[0].update(commit_id='e' * 40),
                     lambda api: api.reviews[0].update(state='DISMISSED'),
                     lambda api: api.members.clear(),
                     lambda api: api.roles.update(maintainer='read')]
        for number, mutate in enumerate(mutations):
            api = GitHub()
            mutate(api)
            with self.subTest(case=number), self.assertRaises(mod.authority.AuthorityError):
                mod.check_pr(REPO, 7, BOT, github=api)
        self.packet_validator.assert_not_called()

    def test_each_proposal_retains_independent_document_and_review_validation(self):
        api = GitHub()
        second = security_proposal('Second profile', ('finite-dev',))
        path = mod.authority.proposal_path(second)
        api.files.append({'filename': path, 'status': 'added'})
        api.pr['changed_files'] = 2
        def github(endpoint):
            if '/contents/' + path in endpoint:
                raw = json.dumps(second).encode()
                return {'type': 'file', 'sha': hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest(),
                        'size': len(raw), 'encoding': 'base64', 'content': base64.b64encode(raw).decode()}
            return api(endpoint)
        with mock.patch.object(mod.authority, 'approval', wraps=mod.authority.approval) as approval:
            self.assertEqual(mod.check_pr(REPO, 7, BOT, github=github)['status'], 'authorized')
            self.assertEqual(approval.call_count, 2)
        self.assertEqual(self.packet_validator.call_count, 2)

    def test_packet_validation_is_required_after_authority(self):
        self.packet_validator.side_effect = mod.authority.AuthorityError('Invalid immutable scan packet')
        with self.assertRaises(mod.authority.AuthorityError):
            mod.check_pr(REPO, 7, BOT, github=GitHub())
        self.packet_validator.assert_called_once_with(PROPOSAL)

    def test_renamed_governed_path_cannot_hide_review_requirement(self):
        api = GitHub()
        api.files = [{'filename': 'docs/policy.txt', 'previous_filename': 'scripts/ci/decision-authority.py', 'status': 'renamed'}]
        api.reviews = []
        with self.assertRaises(mod.authority.AuthorityError):
            mod.check_pr(REPO, 7, BOT, github=api)

    def test_queue_requires_exact_reviewed_governed_tree(self):
        api = GitHub()
        self.assertEqual(mod.check_pr(REPO, 7, BOT, MERGE, api)['status'], 'authorized')
        api.queue_tree = {'truncated': False, 'tree': []}
        with self.assertRaises(mod.authority.AuthorityError):
            mod.check_pr(REPO, 7, BOT, MERGE, api)

    def test_queue_truncation_fails_closed(self):
        api = GitHub()
        api.queue_tree = {'truncated': True, 'tree': []}
        with self.assertRaises(mod.authority.AuthorityError):
            mod.check_pr(REPO, 7, BOT, MERGE, api)

    def test_exact_approval_cannot_merge_a_second_sibling_and_both_leaves_can_be_superseded(self):
        for profiles in (('finite-native-dev',), ('finite', 'finite-dev')):
            with self.subTest(profiles=profiles):
                ancestor = security_proposal('Original decision', profiles)
                original = mod.canonical_hash(ancestor)
                first = security_proposal('First sibling', profiles, [original])
                second = security_proposal('Second sibling', profiles, [original])
                first_id, second_id = (mod.canonical_hash(proposal) for proposal in (first, second))
                combined = security_proposal('Explicit replacement', profiles, [first_id, second_id])
                api = GitHub()
                api.queued_proposal(first, (ancestor,))
                self.assertEqual(mod.check_pr(REPO, 7, BOT, MERGE, api)['status'], 'authorized')
                other_head, other_target = '3' * 40, '4' * 40
                api.queued_proposal(second, (ancestor, first), other_head, other_target)
                self.assertEqual(mod.check_pr(REPO, 7, BOT, github=api)['status'], 'authorized')
                with self.assertRaisesRegex(mod.authority.AuthorityError, 'must explicitly supersede.*' + first_id):
                    mod.check_pr(REPO, 7, BOT, other_target, api)
                api.collector.update(event='merge_group', head_branch='gh-readonly-queue/main/pr-7-abcdef0',
                                     head_sha=other_target)
                def post(_, result):
                    self.assertEqual((result['head_sha'], result['conclusion']), (other_target, 'failure'))
                    return {'app': {'id': 123}}
                result = mod.run_checks(REPO, 1, BOT, 123, api, post,
                                        expected=(7, other_head, other_target))
                self.assertEqual(result['checks'][0]['authorityState'], 'invalid')
                self.assertFalse(any(call.endswith('/git/ref/heads/main') for call in api.calls))
                replacement_head, replacement_target = '5' * 40, '6' * 40
                api.queued_proposal(combined, (ancestor, first, second), replacement_head, replacement_target)
                self.assertEqual(mod.check_pr(REPO, 7, BOT, replacement_target, api)['status'], 'authorized')

    def test_queued_security_decision_ignores_conflicts_in_an_unaffected_profile(self):
        api = GitHub()
        first = security_proposal('First legacy sibling')
        second = security_proposal('Second legacy sibling')
        api.queued_proposal(security_proposal('Native Dev decision', ('finite-native-dev',)), (first, second))
        self.assertEqual(mod.check_pr(REPO, 7, BOT, MERGE, api)['status'], 'authorized')

    def test_queue_keeps_one_leaf_per_review_scope_and_profile(self):
        for scope, other in [('candidate', 'published-audit'), ('published-audit', 'candidate')]:
            with self.subTest(scope=scope):
                api = GitHub()
                previous = security_proposal('Previous', scope=scope)
                opposite = security_proposal('Other review', scope=other)
                fresh = security_proposal('Fresh', scope=scope)
                api.queued_proposal(fresh, (opposite,))
                self.assertEqual(mod.check_pr(REPO, 7, BOT, MERGE, api)['status'], 'authorized')
                api.queued_proposal(fresh, (opposite, previous))
                with self.assertRaisesRegex(mod.authority.AuthorityError, 'must explicitly supersede.*' + scope):
                    mod.check_pr(REPO, 7, BOT, MERGE, api)
                fresh['payload']['supersedes'] = [mod.canonical_hash(previous)]
                api.queued_proposal(fresh, (opposite, previous))
                self.assertEqual(mod.check_pr(REPO, 7, BOT, MERGE, api)['status'], 'authorized')
                fresh['payload']['supersedes'].append(mod.canonical_hash(opposite))
                api.queued_proposal(fresh, (opposite, previous))
                with self.assertRaisesRegex(mod.authority.AuthorityError, 'unrelated review scope'):
                    mod.check_pr(REPO, 7, BOT, MERGE, api)

    def test_audit_review_cannot_replace_or_displace_candidate_revocation(self):
        api = GitHub()
        accepted = security_proposal('Candidate')
        revoked = security_proposal('Withdraw candidate', supersedes=[mod.canonical_hash(accepted)])
        revoked['kind'] = 'security-revocation'
        revoked['payload']['disposition'] = 'revoked'
        audit = security_proposal('Audit', scope='published-audit')
        api.queued_proposal(audit, (accepted, revoked))
        self.assertEqual(mod.check_pr(REPO, 7, BOT, MERGE, api)['status'], 'authorized')
        stale = security_proposal('Stale candidate', supersedes=[mod.canonical_hash(accepted)])
        api.queued_proposal(stale, (accepted, revoked, audit))
        with self.assertRaisesRegex(mod.authority.AuthorityError, 'must explicitly supersede.*' + mod.canonical_hash(revoked)):
            mod.check_pr(REPO, 7, BOT, MERGE, api)

    def test_queue_rejects_unrelated_historical_parents_and_forged_scopes(self):
        for parent in (security_proposal('Different profile', ('finite-native-dev',)),
                       security_proposal('Different scope', scope='published-audit')):
            api = GitHub()
            bad = security_proposal('Invalid ancestor', supersedes=[mod.canonical_hash(parent)])
            api.queued_proposal(security_proposal('Child', supersedes=[mod.canonical_hash(bad)]), (parent, bad))
            with self.assertRaisesRegex(mod.authority.AuthorityError, 'unrelated review scope'):
                mod.check_pr(REPO, 7, BOT, MERGE, api)
        for scope in (None, 'unexpected', 'published-audit'):
            api = GitHub()
            forged = security_proposal('Candidate evidence')
            if scope is None:
                del forged['payload']['reviewScope']
            else:
                forged['payload']['reviewScope'] = scope
            api.queued_proposal(forged)
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                mod.check_pr(REPO, 7, BOT, MERGE, api)

    def test_only_unchanged_retired_blobs_are_excluded_from_queue_history(self):
        retired = security_proposal('Pre-cutover approval')
        del retired['payload']['reviewScope']
        identity = mod.canonical_hash(retired)
        path = mod.authority.proposal_path(retired)
        with mock.patch('security_admission.retired_acceptances', return_value={identity: blob_sha(proposal_bytes(retired))}):
            api = GitHub()
            api.queued_proposal(PROPOSAL, (retired,))
            self.assertEqual(mod.check_pr(REPO, 7, BOT, MERGE, api)['status'], 'authorized')
            self.assertNotIn(f'repos/{REPO}/contents/{path}?ref={MERGE}', api.calls)
            api.queue_tree['tree'][0]['sha'] = '0' * 40
            with self.assertRaisesRegex(mod.authority.AuthorityError, 'Retired security acceptance'):
                mod.check_pr(REPO, 7, BOT, MERGE, api)
            api.queued_proposal(retired)
            with self.assertRaisesRegex(mod.authority.AuthorityError, 'Retired security acceptance'):
                mod.check_pr(REPO, 7, BOT, MERGE, api)
            api.queued_proposal(security_proposal('Reusing old approval', supersedes=[identity]), (retired,))
            with self.assertRaisesRegex(mod.authority.AuthorityError, 'retired supersession records'):
                mod.check_pr(REPO, 7, BOT, MERGE, api)

    def test_queue_only_reuses_checkout_records_matching_the_authenticated_blob(self):
        api = GitHub()
        parent = security_proposal('Queued parent')
        api.queued_proposal(security_proposal('Valid replacement', supersedes=[mod.canonical_hash(parent)]), (parent,))
        path = mod.authority.proposal_path(parent)
        endpoint = f'repos/{REPO}/contents/{path}?ref={MERGE}'
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(mod, 'ROOT', Path(directory)):
            local = Path(directory) / path
            local.parent.mkdir(parents=True)
            local.write_bytes(proposal_bytes(parent))
            self.assertEqual(mod.check_pr(REPO, 7, BOT, MERGE, api)['status'], 'authorized')
            self.assertNotIn(endpoint, api.calls)
            local.write_bytes(proposal_bytes(security_proposal('Spoofed local record')))
            self.assertEqual(mod.check_pr(REPO, 7, BOT, MERGE, api)['status'], 'authorized')
            self.assertEqual(api.calls.count(endpoint), 1)

    def test_authenticated_contents_must_match_the_queued_blob_sha(self):
        parent = security_proposal('Queued parent')
        proposal = security_proposal('Valid replacement', supersedes=[mod.canonical_hash(parent)])
        for current in (False, True):
            with self.subTest(current=current):
                api = GitHub()
                api.queued_proposal(proposal, (parent,))
                path = mod.authority.proposal_path(proposal if current else parent)
                for entry in api.head_tree['tree'] + api.queue_tree['tree']:
                    if entry['path'] == path:
                        entry['sha'] = '0' * 40
                with self.assertRaisesRegex(mod.authority.AuthorityError, 'blob SHA differs from the authenticated Git tree'):
                    mod.check_pr(REPO, 7, BOT, MERGE, api)

    def test_collector_metadata_only_and_review_fallback(self):
        api = GitHub()
        self.assertEqual(mod.collector_targets(api.collector, REPO, api), [(7, None)])
        api.collector.update(event='pull_request_review', pull_requests=[])
        self.assertEqual(mod.collector_targets(api.collector, REPO, api), [(7, None)])
        api.collector['path'] = '.github/workflows/attacker.yml'
        with self.assertRaises(mod.authority.AuthorityError):
            mod.collector_targets(api.collector, REPO, api)

    def test_queue_identity_and_changed_ref_rejected(self):
        api = GitHub()
        api.collector.update(event='merge_group', head_branch='gh-readonly-queue/main/pr-7-abcdef0', head_sha=MERGE)
        self.assertEqual(mod.collector_targets(api.collector, REPO, api), [(7, MERGE)])
        api.queue_sha = HEAD
        with self.assertRaises(mod.authority.AuthorityError):
            mod.collector_targets(api.collector, REPO, api)
        api.collector['head_branch'] = 'attacker/pr-7-abcdef0'
        with self.assertRaises(mod.authority.AuthorityError):
            mod.collector_targets(api.collector, REPO, api)

    def test_app_origin_checked_and_missing_approval_posts_failure(self):
        api = GitHub()
        api.reviews = []
        calls = []
        def post(endpoint, body):
            calls.append((endpoint, body))
            return {'app': {'id': 123}}
        result = mod.run_checks(REPO, 1, BOT, 123, api, post)
        self.assertEqual(result['checks'][0]['status'], 'review-required')
        self.assertEqual(result['checks'][0]['authorityState'], 'review-required')
        self.assertEqual(calls[0][1]['conclusion'], 'failure')
        with self.assertRaises(mod.authority.AuthorityError):
            mod.run_checks(REPO, 1, BOT, 999, api, post)

    def test_target_discovery_is_read_only_and_keeps_review_fallback(self):
        api = GitHub()
        api.collector['pull_requests'] = []
        self.assertEqual(mod.resolve_targets(REPO, 1, api),
                         {'include': [{'number': 7, 'head': HEAD, 'target': HEAD}]})
        self.assertFalse(any('/contents/' in endpoint or '/orgs/' in endpoint for endpoint in api.calls))
        api.pr['head']['repo']['full_name'] = 'other/finite'
        self.assertEqual(mod.resolve_targets(REPO, 1, api), {'include': []})
        api = GitHub()
        api.pr['state'] = 'closed'
        self.assertEqual(mod.resolve_targets(REPO, 1, api), {'include': []})

    def test_discovery_retains_distinct_queue_identity_and_fails_closed(self):
        api = GitHub()
        api.collector.update(event='merge_group', head_branch='gh-readonly-queue/main/pr-7-abcdef0', head_sha=MERGE)
        self.assertEqual(mod.resolve_targets(REPO, 1, api),
                         {'include': [{'number': 7, 'head': HEAD, 'target': MERGE}]})
        api.pr['head']['sha'] = 'bad'
        with self.assertRaises(mod.authority.AuthorityError):
            mod.resolve_targets(REPO, 1, api)
        api.collector['path'] = 'attacker.yml'
        with self.assertRaises(mod.authority.AuthorityError):
            mod.resolve_targets(REPO, 1, api)

    def test_review_dismissal_rechecks_the_current_queue_without_reposting_the_pr(self):
        api = GitHub()
        api.reviews = []
        api.queue_refs = [{'ref': 'refs/heads/gh-readonly-queue/main/pr-7-abcdef0',
                           'object': {'type': 'commit', 'sha': MERGE}}]
        targets = mod.resolve_targets(REPO, 1, api)['include']
        self.assertEqual({row['target'] for row in targets}, {HEAD, MERGE})
        posted = []
        def post(endpoint, body):
            posted.append(body)
            return {'app': {'id': 123}}
        mod.run_checks(REPO, 1, BOT, 123, api, post, expected=(7, HEAD, MERGE))
        self.assertEqual([(row['head_sha'], row['conclusion']) for row in posted], [(MERGE, 'failure')])

    def test_worker_revalidates_live_review_instead_of_reusing_old_event_result(self):
        api = GitHub()
        posted = []
        def post(endpoint, body):
            posted.append(body)
            return {'app': {'id': 123}}
        expected = (7, HEAD, HEAD)
        self.assertEqual(mod.run_checks(REPO, 1, BOT, 123, api, post, expected=expected)['checks'][0]['status'], 'authorized')
        api.reviews.clear()
        self.assertEqual(mod.run_checks(REPO, 2, BOT, 123, api, post, expected=expected)['checks'][0]['status'], 'review-required')
        self.assertEqual([body['conclusion'] for body in posted], ['success', 'failure'])
        self.assertTrue(all(body['head_sha'] == HEAD for body in posted))

    def test_obsolete_head_before_or_during_validation_never_posts(self):
        for during in (False, True):
            api = GitHub()
            if during:
                self.packet_validator.side_effect = lambda _: api.pr['head'].update(sha='e' * 40)
            else:
                api.pr['head']['sha'] = 'e' * 40
            with self.subTest(during=during):
                result = mod.run_checks(REPO, 1, BOT, 123, api,
                    lambda *_: self.fail('Obsolete worker must not post'), expected=(7, HEAD, HEAD))
                self.assertEqual(result['checks'][0]['status'], 'obsolete')

    def test_worker_rechecks_base_and_file_count_before_posting_success(self):
        for field, value in (('sha', MERGE), ('repo', {'full_name': 'fork/finite'}), ('changed_files', 2)):
            api = GitHub()

            def move_base(*args):
                target = api.pr if field == 'changed_files' else api.pr['base']
                target[field] = value
                return {'status': 'not-required'}

            with self.subTest(field=field), mock.patch.object(mod, 'check_pr', side_effect=move_base):
                result = mod.run_checks(REPO, 1, BOT, 123, api,
                    lambda *_: self.fail('Obsolete worker must not post'), expected=(7, HEAD, HEAD))
                self.assertEqual(result['checks'][0]['status'], 'obsolete')

    def test_worker_cannot_choose_unrelated_pr_or_target(self):
        for expected in ((8, HEAD, HEAD), (7, HEAD, MERGE), (7, 'bad', HEAD), (True, HEAD, HEAD)):
            with self.subTest(expected=expected), self.assertRaises(mod.authority.AuthorityError):
                mod.run_checks(REPO, 1, BOT, 123, GitHub(),
                    lambda *_: self.fail('Invalid worker must not post'), expected=expected)

    def test_replaced_queue_reference_never_receives_a_late_result(self):
        api = GitHub()
        api.collector.update(event='merge_group', head_branch='gh-readonly-queue/main/pr-7-abcdef0', head_sha=MERGE)
        self.packet_validator.side_effect = lambda _: setattr(api, 'queue_sha', HEAD)
        with self.assertRaises(mod.authority.AuthorityError):
            mod.run_checks(REPO, 1, BOT, 123, api,
                lambda *_: self.fail('Replaced queue must not post'), expected=(7, HEAD, MERGE))

    def test_discovery_bound_is_explicit_instead_of_truncating_targets(self):
        api = GitHub()
        with mock.patch.object(mod, 'collector_targets', return_value=[(7, None)] * 65):
            with self.assertRaisesRegex(mod.authority.AuthorityError, 'bounded matrix'):
                mod.resolve_targets(REPO, 1, api)

    def test_authority_workflow_serializes_writers_after_cheap_native_discovery(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/decision-authority.yml').read_text())
        discover = workflow['jobs']['discover']
        for guard in ("github.event.workflow_run.event == 'pull_request'",
                      "github.event.workflow_run.conclusion == 'success'",
                      "github.event.workflow_run.path == '.github/workflows/build.yml'",
                      'github.event.workflow_run.head_repository.id == github.event.repository.id',
                      'github.event.workflow_run.head_repository.full_name == github.repository'):
            self.assertIn(guard, discover['if'])
        self.assertEqual(discover['permissions'], {'contents': 'read', 'actions': 'read', 'pull-requests': 'read', 'checks': 'read'})
        self.assertFalse(any(s.get('uses') == '$/.github/actions/setup-nix'
                             or s.get('uses', '').startswith('actions/create-github-app-token@')
                             or s.get('uses') == '$/.github/actions/review-app-token'
                             for s in discover['steps']))
        writer = workflow['jobs']['authority']
        self.assertEqual(writer['needs'], 'discover')
        self.assertFalse(writer['strategy']['fail-fast'])
        self.assertFalse(writer['concurrency']['cancel-in-progress'])
        group = writer['concurrency']['group']
        self.assertIn('matrix.number', group)
        self.assertIn('matrix.target', group)
        self.assertNotIn('workflow_run.id', group)
        command = next(s['run'] for s in writer['steps'] if '--expected-head' in s.get('run', ''))
        self.assertIn('--target-sha', command)
        steps = writer['steps']
        tools = next(s for s in steps if s.get('id') == 'tools')
        token = next(s for s in steps if s.get('id') == 'review-token')
        self.assertLess(steps.index(tools), steps.index(token))
        self.assertIn('nix build --file scripts/ci/decision-tools.nix', tools['run'])
        self.assertNotIn('nix develop', command)
        self.assertNotIn('oras login', command)

    def test_security_authority_boundary_paths(self):
        for path in ('scripts/ci/applicability-evidence.py', 'scripts/bluebuild/future-scan-helper.py', 'flake.lock', 'flake.nix', 'cosign.pub', 'lib/mk-pkgs.nix',
                     'lib/project-policy.nix', 'lib/secretspec.nix', 'sources/bluefin-trust.json',
                     'sources/bluefin.pub', 'sources/cosign-runtime.json', 'secretspec.toml', 'lib/ci-tools.nix', 'lib/ci-secrets.nix',
                     'scripts/ci/security_decisions.py', '.github/actions/setup-nix/action.yml',
                     'scripts/bluebuild/publication.py', 'scripts/ci/release_readiness.py',
                     'automation/github/repository-security.json'):
            self.assertTrue(mod.governed(path), path)
        for boundary in ('verify-security-admission.py', 'decision-controller.py',
                         'verify-attestation-subject.py', 'inventory-evidence.py'):
            self.assertTrue(mod.governed('scripts/ci/' + boundary))
        self.assertTrue(mod.governed('scripts/ci/decision_revocation.py'))
        self.assertTrue(mod.governed('scripts/ci/execute-release-set.py'))
        self.assertFalse(mod.governed('docs/README.md'))


class RecoveryGitHub(GitHub):
    def __init__(self):
        super().__init__()
        self.controller = {'id': 55, 'path': mod.CONTROLLER, 'repository': {'full_name': REPO},
                           'head_repository': {'full_name': REPO}, 'head_branch': 'main',
                           'head_sha': 'e' * 40, 'status': 'in_progress', 'event': 'schedule', 'run_attempt': 1}
        self.checks = {}
        self.refs = []
        self.pr['number'] = 7

    def __call__(self, endpoint):
        if endpoint.endswith('/actions/runs/55'): return self.controller
        if endpoint.endswith('/actions/workflows/build.yml'): return self.workflow
        if '/git/matching-refs/' in endpoint: return self.refs
        if '/check-runs?' in endpoint:
            target = endpoint.split('/commits/')[1].split('/')[0]
            values = self.checks.get(target, [])
            return {'total_count': len(values), 'check_runs': deepcopy(values)}
        return super().__call__(endpoint)


class ApprovalRecovery(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(mod, 'validate_proposal_packet', return_value={})
        self.validator = patcher.start()
        self.addCleanup(patcher.stop)
        self.api = RecoveryGitHub()
        self.now = datetime(2026, 10, 26, 6, tzinfo=timezone.utc)
        self.posts = []

    def post(self, endpoint, body):
        self.assertEqual(endpoint, f'repos/{REPO}/check-runs')
        self.posts.append(body)
        return {'app': {'id': 123}}

    def stamp(self, state='success', target=HEAD, *, minutes=20, app=123):
        fingerprint = mod.review_fingerprint(self.api, REPO, 7, HEAD)
        row = {'id': 90, 'name': mod.CHECK_NAME, 'head_sha': target, 'app': {'id': app},
               'status': 'completed', 'conclusion': 'success' if state == 'success' else 'failure',
               'completed_at': (self.now - timedelta(minutes=minutes)).isoformat(),
               'external_id': mod.REVIEW_STAMP + fingerprint + ':' + state}
        self.api.checks[target] = [row]
        return row

    def targets(self, **kwargs):
        return mod.recovery_targets(REPO, 55, 123, kwargs.pop('api', self.api), now=self.now, **kwargs)

    def worker(self, target=HEAD, **kwargs):
        return mod.run_checks(REPO, 55, BOT, 123, kwargs.pop('api', self.api), self.post,
                              expected=(7, HEAD, target), recovery=True)

    def prepare_build(self):
        self.now = datetime.now(timezone.utc)
        repo = {'id': 1293375784, 'full_name': REPO}
        self.api.pr['id'] = 91
        self.api.pr['base'].update(sha=fixtures.MAIN, repo=repo.copy())
        self.api.pr['head']['repo'] = repo.copy()
        association = {'number': 7, 'id': 91}
        for side in ('base', 'head'):
            association[side] = {**self.api.pr[side], 'repo': {'id': repo['id']}}
        self.api.workflow = {'id': 309269603, 'path': mod.COLLECTOR, 'state': 'active'}
        self.api.collector.update(id=17, run_attempt=1, workflow_id=309269603, event='pull_request',
                                  repository=repo.copy(), head_repository=repo.copy(), pull_requests=[association])
        self.event = {'action': 'completed', 'repository': repo, 'workflow_run': deepcopy(self.api.collector)}
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.payload = Path(temporary.name) / 'event.json'
        self.payload.write_text(json.dumps(self.event))
        env = mock.patch.dict(mod.os.environ, {'GITHUB_EVENT_NAME': 'workflow_run', 'GITHUB_REPOSITORY': REPO,
            'GITHUB_WORKFLOW_REF': REPO + '/' + mod.CONTROLLER + '@refs/heads/main',
            'GITHUB_REF': 'refs/heads/main', 'GITHUB_EVENT_PATH': str(self.payload)})
        env.start()
        self.addCleanup(env.stop)

    def build_targets(self):
        return mod.resolve_targets(REPO, 17, self.api, app_id=123)['include']

    def build_worker(self, expected=(7, HEAD, HEAD)):
        return mod.run_checks(REPO, 17, BOT, 123, self.api, self.post, expected=expected)['checks']

    def test_queue_selection_is_limited_to_a_current_ready_dependabot_build(self):
        self.prepare_build()
        self.api.pr.update(user=deepcopy(mod.dependency.BOT), draft=False)
        def selected():
            return mod.resolve_targets(REPO, 17, self.api, app_id=123).get('dependabot')
        self.assertEqual(selected(), 7)
        for changes in [{'draft': True}, {'auto_merge': {'enabled': True}}, {'state': 'closed'},
                        {'user': dict(mod.dependency.BOT, id=42)}]:
            with self.subTest(changes=changes), mock.patch.dict(self.api.pr, changes):
                self.assertIsNone(selected())
        with mock.patch.dict(self.api.pr['head'], sha=MERGE):
            self.assertIsNone(selected())

    def test_successful_pr_build_recovers_only_its_head_and_never_supplies_approval(self):
        self.prepare_build()
        self.api.refs = [{'ref': 'refs/heads/gh-readonly-queue/main/pr-7-abcdef0',
                          'object': {'type': 'commit', 'sha': MERGE}}]
        self.api.reviews = []
        self.assertEqual(self.build_targets(), [{'number': 7, 'head': HEAD, 'target': HEAD}])
        self.assertFalse(any('/contents/' in call or '/orgs/' in call for call in self.api.calls))
        self.assertEqual(self.build_worker()[0]['authorityState'], 'review-required')
        self.assertEqual([(p['head_sha'], p['conclusion']) for p in self.posts], [(HEAD, 'failure')])
        self.api.files = [{'filename': 'docs/index.md', 'status': 'modified'}]
        self.assertEqual(self.build_worker()[0]['status'], 'not-required')
        self.assertEqual(self.posts[-1]['conclusion'], 'success')

    def test_pr_build_rejects_untrusted_context_forks_or_other_workflows(self):
        self.prepare_build()
        for field, value in (('GITHUB_EVENT_NAME', 'pull_request'), ('GITHUB_REF', 'refs/heads/topic'),
                             ('GITHUB_WORKFLOW_REF', REPO + '/' + mod.COLLECTOR + '@refs/heads/main')):
            with self.subTest(field=field), mock.patch.dict(mod.os.environ, {field: value}), self.assertRaises(ValueError):
                self.build_targets()
        for field, value in (('path', 'other.yml'), ('workflow_id', 1), ('id', 18), ('run_attempt', 0),
                             ('event', 'push'), ('conclusion', 'failure'), ('head_repository', {'full_name': 'fork/finite'})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.payload.write_text(json.dumps({**self.event, 'workflow_run': {**self.api.collector, field: value}}))
                self.build_targets()
        self.payload.write_text(json.dumps(self.event))
        for record, field, value in ((self.api.workflow, 'state', 'disabled_manually'),
                                     (self.api.workflow, 'id', 123), (self.api.workflow, 'path', '.github/workflows/other.yml'),
                                     (self.api.collector['repository'], 'id', 1),
                                     (self.api.collector['head_repository'], 'full_name', 'fork/finite')):
            with self.subTest(field=field), mock.patch.dict(record, {field: value}), self.assertRaises(ValueError):
                self.build_targets()
        for expected in (None, (8, HEAD, HEAD), (7, HEAD, MERGE), (7, MERGE, MERGE)):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                self.build_worker(expected)
        self.assertFalse(self.posts)

    def test_pr_build_skips_ambiguous_stale_or_moved_sources(self):
        self.prepare_build()
        run, pull = self.api.collector, self.api.pr
        source = run['pull_requests'][0]
        with mock.patch.dict(self.event['workflow_run']['pull_requests'][0], {'number': 8}):
            self.payload.write_text(json.dumps(self.event))
            self.assertEqual(self.build_targets(), [])
        self.payload.write_text(json.dumps(self.event))
        for record, key, value in (
                (run, 'id', 18), (run, 'run_attempt', 2), (run, 'conclusion', 'cancelled'),
                (run, 'pull_requests', []), (run, 'pull_requests', [source, source]),
                (source['base'], 'ref', 'other'), (source['head'], 'sha', MERGE), (source['head']['repo'], 'id', 1),
                (pull, 'state', 'closed'), (pull, 'id', 9), (pull['base'], 'ref', 'other'),
                (pull['base'], 'sha', MERGE), (pull['head'], 'sha', MERGE), (pull['head'], 'ref', 'other'),
                (pull['head']['repo'], 'full_name', 'fork/finite'), (pull['head']['repo'], 'id', 9)):
            with self.subTest(key=key, value=value), mock.patch.dict(record, {key: value}):
                self.assertEqual(self.build_targets(), [])
                self.build_worker()
                self.assertFalse(self.posts)

    def test_pr_build_skips_only_fresh_matching_app_stamps_even_after_discovery(self):
        self.prepare_build()
        self.assertEqual(len(self.build_targets()), 1)
        for state in ('success', 'review-required', 'invalid'):
            self.stamp(state, minutes=1)
            self.assertEqual(self.build_targets(), [])
            self.assertEqual(self.build_worker()[0]['reason'], 'fresh-check')
        self.assertFalse(self.posts)
        self.stamp('technical-error', minutes=1)
        self.assertEqual(len(self.build_targets()), 1)
        self.stamp(minutes=10)
        self.assertEqual(len(self.build_targets()), 1)
        self.stamp(minutes=1, app=999)
        self.assertEqual(len(self.build_targets()), 1)
        self.stamp(minutes=1)
        self.api.reviews = []
        self.assertEqual(len(self.build_targets()), 1)
        self.assertEqual(self.build_worker()[0]['authorityState'], 'review-required')

    def test_pr_build_rechecks_live_origin_before_posting(self):
        self.prepare_build()
        for record, field, value in ((self.api.collector, 'run_attempt', 2),
                                     (self.api.pr['head'], 'sha', MERGE), (self.api.pr['base'], 'sha', MERGE)):
            with self.subTest(field=field), mock.patch.dict(record, {}):
                self.validator.side_effect = lambda _: record.update({field: value})
                self.assertEqual(self.build_worker()[0]['status'], 'obsolete')
                self.assertFalse(self.posts)

    def test_late_approval_replaces_old_rejection_with_fresh_validation(self):
        approved = deepcopy(self.api.reviews)
        self.api.reviews = []
        self.stamp('review-required', minutes=3)
        self.assertEqual(self.targets(), {'include': []})
        self.api.reviews = approved
        self.api.reviews[0]['submitted_at'] = '2000-01-01T00:00:00Z'
        self.assertEqual(self.targets()['include'], [{'number': 7, 'head': HEAD, 'target': HEAD}])
        self.worker()
        self.assertEqual(self.posts[0]['conclusion'], 'success')
        self.assertTrue(self.posts[0]['external_id'].endswith(':success'))
        self.assertEqual(self.api.calls.count(f'repos/{REPO}/pulls/7/reviews?per_page=100&page=1') > 0, True)

    def test_recent_unchanged_review_result_avoids_duplicate_worker(self):
        for state in ('success', 'review-required', 'invalid'):
            with self.subTest(state=state):
                self.stamp(state, minutes=3)
                self.assertEqual(self.targets(), {'include': []})
        self.assertEqual(self.posts, [])

    def test_unchanged_reviews_periodically_revalidate_live_membership(self):
        for state in ('success', 'review-required', 'invalid'):
            with self.subTest(state=state):
                self.stamp(state, minutes=10)
                self.assertEqual(len(self.targets()['include']), 1)
        self.stamp('success', minutes=10000)
        self.api.members = []
        self.assertEqual(len(self.targets()['include']), 1)
        self.worker()
        self.assertEqual(self.posts[-1]['conclusion'], 'failure')
        self.assertTrue(self.posts[-1]['external_id'].endswith(':review-required'))

    def test_missing_foreign_or_unstamped_check_is_selected(self):
        self.assertEqual(len(self.targets()['include']), 1)
        self.stamp(app=999)
        self.assertEqual(len(self.targets()['include']), 1)
        row = self.stamp()
        row['external_id'] = None
        self.assertEqual(len(self.targets()['include']), 1)
        row['head_sha'] = MERGE
        with self.assertRaisesRegex(ValueError, 'native target'): self.targets()

    def test_event_grace_and_technical_retry_are_bounded(self):
        row = self.stamp('technical-error', minutes=1)
        self.assertEqual(self.targets(), {'include': []})
        row['completed_at'] = (self.now - timedelta(minutes=3)).isoformat()
        self.assertEqual(len(self.targets()['include']), 1)
        row['completed_at'] = self.now.replace(tzinfo=None).isoformat()
        with self.assertRaisesRegex(ValueError, 'timestamp'): self.targets()

    def test_manual_recheck_is_scoped_and_forces_live_validation(self):
        self.api.controller['event'] = 'workflow_dispatch'
        self.stamp()
        with self.assertRaisesRegex(ValueError, 'one PR'): self.targets()
        self.assertEqual(self.targets(number=7)['include'], [{'number': 7, 'head': HEAD, 'target': HEAD}])
        self.worker()
        self.assertEqual(len(self.posts), 1)
        self.api.controller['event'] = 'schedule'
        with self.assertRaisesRegex(ValueError, 'native open PRs'): self.targets(number=7)

    def test_recovery_cannot_bypass_missing_approval_or_revocation(self):
        for state in ('DISMISSED', 'CHANGES_REQUESTED'):
            with self.subTest(state=state):
                self.api.reviews[0]['state'] = state
                self.posts = []
                self.worker()
                self.assertEqual(self.posts[0]['conclusion'], 'failure')
                self.assertTrue(self.posts[0]['external_id'].endswith(':review-required'))
        self.api.reviews = []
        self.posts = []
        self.worker()
        self.assertEqual(self.posts[0]['conclusion'], 'failure')

    def test_review_dismissal_and_self_approval_edit_change_snapshot(self):
        before = mod.review_fingerprint(self.api, REPO, 7, HEAD)
        self.api.reviews[0]['state'] = 'DISMISSED'
        self.assertNotEqual(mod.review_fingerprint(self.api, REPO, 7, HEAD), before)
        self.api.reviews[0].update(state='COMMENTED', body='/decider approve ' + HEAD)
        approved = mod.review_fingerprint(self.api, REPO, 7, HEAD)
        self.api.reviews[0]['body'] = '/decider withdraw ' + HEAD
        self.assertNotEqual(mod.review_fingerprint(self.api, REPO, 7, HEAD), approved)

    def test_review_change_during_validation_cannot_post_late_success(self):
        self.validator.side_effect = lambda _: self.api.reviews.clear()
        result = self.worker()
        self.assertEqual(result['checks'][0]['status'], 'obsolete')
        self.assertEqual(result['checks'][0]['reason'], 'review-changed')
        self.assertEqual(self.posts, [])

    def test_moved_head_and_queue_replacement_cannot_receive_success(self):
        self.api.pr['head']['sha'] = 'b' * 40
        self.assertEqual(self.worker()['checks'][0]['status'], 'obsolete')
        self.assertEqual(self.posts, [])
        self.api.pr['head']['sha'] = HEAD
        self.api.refs = [{'ref': 'refs/heads/gh-readonly-queue/main/pr-7-abcdef0',
                          'object': {'type': 'commit', 'sha': MERGE}}]
        self.assertEqual({row['target'] for row in self.targets()['include']}, {HEAD, MERGE})
        self.validator.side_effect = lambda _: self.api.refs.clear()
        with self.assertRaisesRegex(ValueError, 'Queue target changed'): self.worker(MERGE)
        self.assertEqual(self.posts, [])

    def test_forged_recovery_origin_is_rejected_before_discovery_or_writes(self):
        original = deepcopy(self.api.controller)
        for change in ({'event': 'pull_request'}, {'head_branch': 'topic'}, {'path': 'attacker.yml'},
                       {'status': 'completed'}, {'id': 56}, {'run_attempt': True},
                       {'head_repository': {'full_name': 'attacker/repo'}}):
            with self.subTest(change=change):
                self.api.controller = {**original, **change}
                with self.assertRaises(ValueError): self.targets()
                with self.assertRaises(ValueError): self.worker()
        self.assertEqual(self.posts, [])

    def test_discovery_is_metadata_only_and_inventory_failures_do_not_spawn_writers(self):
        self.targets()
        self.assertFalse(any('/contents/' in endpoint or endpoint.startswith('orgs/') for endpoint in self.api.calls))
        def incomplete(endpoint):
            value = self.api(endpoint)
            if '/check-runs?' in endpoint: value['total_count'] += 1
            return value
        with self.assertRaisesRegex(ValueError, 'Incomplete'): self.targets(api=incomplete)
        self.assertEqual(self.posts, [])

    def test_transient_metadata_error_is_stamped_for_recovery_not_as_stable_rejection(self):
        def unavailable(endpoint):
            if '/files?' in endpoint:
                try:
                    raise mod.authority.GitHubReadError('temporary metadata failure')
                except mod.authority.GitHubReadError as error:
                    raise mod.authority.AuthorityError('metadata unavailable') from error
            return self.api(endpoint)
        result = self.worker(api=unavailable)
        self.assertEqual(result['checks'][0]['authorityState'], 'technical-error')
        self.assertEqual(self.posts[0]['conclusion'], 'failure')
        self.assertTrue(self.posts[0]['external_id'].endswith(':technical-error'))

    def test_review_snapshot_ignores_irrelevant_comments_but_binds_current_head(self):
        fingerprint = mod.review_fingerprint(self.api, REPO, 7, HEAD)
        extra = {**deepcopy(self.api.reviews[0]), 'id': 999, 'state': 'COMMENTED', 'body': 'Looks good'}
        self.api.reviews.append(extra)
        self.assertEqual(mod.review_fingerprint(self.api, REPO, 7, HEAD), fingerprint)
        self.assertNotEqual(mod.review_fingerprint(self.api, REPO, 7, MERGE), fingerprint)

    def test_review_snapshot_binds_the_exact_head_exception_tracking_comment(self):
        before = mod.review_fingerprint(self.api, REPO, 7, HEAD)
        review = {**self.api.reviews[0], 'id': 99, 'state': 'COMMENTED',
                  'body': '/decider approve ' + HEAD + '\nException owner: maintainer\n'
                          'Remediation: https://example.org/report'}
        self.api.reviews.append(review)
        approved = mod.review_fingerprint(self.api, REPO, 7, HEAD)
        self.assertNotEqual(approved, before)
        review['body'] = review['body'].replace('/report', '/other-report')
        self.assertNotEqual(mod.review_fingerprint(self.api, REPO, 7, HEAD), approved)
        review['body'] += '\nunsupported extra line'
        self.assertEqual(mod.review_fingerprint(self.api, REPO, 7, HEAD), before)

    def test_review_snapshot_observes_iso_revocation_review_edits(self):
        before = mod.review_fingerprint(self.api, REPO, 7, HEAD)
        review = {**self.api.reviews[0], 'id': 99, 'state': 'COMMENTED', 'body': '/decider revoke-iso ' + HEAD}
        self.api.reviews.append(review)
        self.assertNotEqual(mod.review_fingerprint(self.api, REPO, 7, HEAD), before)
        review['body'] = '    ' + review['body']
        self.assertEqual(mod.review_fingerprint(self.api, REPO, 7, HEAD), before)

    def test_manual_recovery_only_refreshes_check_not_test_jobs_or_publication(self):
        self.api.controller['event'] = 'workflow_dispatch'
        result = self.worker()
        self.assertEqual(result['recoveryRun'], 55)
        self.assertNotIn('collectorRun', result)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.posts[0]['name'], mod.CHECK_NAME)
        self.assertEqual(self.posts[0]['head_sha'], HEAD)
        self.assertFalse(any('/rerun' in endpoint or '/dispatches' in endpoint for endpoint in self.api.calls))

    def test_manual_closed_pr_and_inconsistent_check_result_are_not_successful_refresh(self):
        self.api.controller['event'] = 'workflow_dispatch'
        self.api.pr['state'] = 'closed'
        with self.assertRaisesRegex(ValueError, 'open main-targeting'): self.targets(number=7)
        self.api.pr['state'] = 'open'
        self.api.controller['event'] = 'schedule'
        row = self.stamp('success')
        row['conclusion'] = 'failure'
        self.assertEqual(len(self.targets()['include']), 1)

    def test_cli_distinguishes_published_review_rejection_from_worker_failure(self):
        import io
        from contextlib import redirect_stdout
        env = {'GITHUB_REPOSITORY': REPO, 'GITHUB_RUN_ID': '55',
               'GITHUB_WORKFLOW_REF': REPO + '/' + mod.CONTROLLER + '@refs/heads/main',
               'FINITE_REVIEW_BOT_LOGIN': BOT, 'FINITE_REVIEW_APP_ID': '123'}
        for source in ('--recovery-run', '--collector-run'):
            for status, authority_state, expected in (
                    ('review-required', 'review-required', 0),
                    ('review-required', 'technical-error', 1),
                    ('review-required', 'invalid', 1),
                    ('review-required', None, 1), ('unknown', None, 1),
                    ('authorized', None, 0), ('not-required', None, 0),
                    ('obsolete', None, 0)):
                with self.subTest(status=status), mock.patch.dict(mod.os.environ, env), \
                        mock.patch.object(sys, 'argv', ['check', source, '55', '--pull-request', '7',
                            '--expected-head', HEAD, '--target-sha', HEAD]), \
                        mock.patch.object(mod, 'run_checks', return_value={'checks': [{'status': status, 'authorityState': authority_state}]}), \
                        redirect_stdout(io.StringIO()):
                    self.assertEqual(mod.main(), expected)

    def test_cli_review_observation_preserves_app_failure_and_publication_errors(self):
        import io
        from contextlib import redirect_stdout
        real_run = mod.run_checks
        self.api.reviews = []
        env = {'GITHUB_REPOSITORY': REPO, 'GITHUB_RUN_ID': '55',
               'GITHUB_WORKFLOW_REF': REPO + '/' + mod.CONTROLLER + '@refs/heads/main',
               'FINITE_REVIEW_BOT_LOGIN': BOT, 'FINITE_REVIEW_APP_ID': '123'}
        def run(*args, **kwargs):
            return real_run(*args, **kwargs, github=self.api, api_post=self.post)
        with mock.patch.dict(mod.os.environ, env), \
                mock.patch.object(sys, 'argv', ['check', '--recovery-run', '55',
                    '--pull-request', '7', '--expected-head', HEAD, '--target-sha', HEAD]), \
                mock.patch.object(mod, 'run_checks', side_effect=run), redirect_stdout(io.StringIO()):
            self.assertEqual(mod.main(), 0)
            self.assertEqual(self.posts[-1]['name'], mod.CHECK_NAME)
            self.assertEqual(self.posts[-1]['conclusion'], 'failure')
            self.assertTrue(self.posts[-1]['external_id'].endswith(':review-required'))
            with mock.patch.object(self, 'post', side_effect=OSError('publication unavailable')):
                self.assertEqual(mod.main(), 2)
            self.assertEqual(len(self.posts), 1)

    def test_retired_target_event_cannot_discover_or_write_even_for_a_current_head(self):
        for branch in ('main', 'feature'):
            with self.subTest(branch=branch):
                self.api.controller.update(event='pull_request_target', head_branch=branch, head_sha=HEAD)
                with self.assertRaisesRegex(mod.authority.AuthorityError, 'trusted-main workflow'):
                    self.targets(number=7)
                with self.assertRaisesRegex(mod.authority.AuthorityError, 'trusted-main workflow'):
                    self.worker()
        self.assertFalse(self.posts)
        self.validator.assert_not_called()

    def test_manual_recovery_uses_live_head_when_a_build_association_becomes_stale(self):
        self.prepare_build()
        self.api.pr['head']['sha'] = MERGE
        self.assertEqual(self.build_targets(), [])
        self.api.controller['event'] = 'workflow_dispatch'
        with mock.patch.dict(mod.os.environ, {'GITHUB_EVENT_NAME': 'workflow_dispatch'}):
            self.assertEqual(self.targets(number=7)['include'], [{'number': 7, 'head': MERGE, 'target': MERGE}])
            self.assertEqual(self.worker()['checks'][0]['status'], 'obsolete')
            self.assertFalse(self.posts)
            # Approval of the old commit cannot authorize its replacement.
            mod.run_checks(REPO, 55, BOT, 123, self.api, self.post, expected=(7, MERGE, MERGE), recovery=True)
        self.assertEqual([(p['head_sha'], p['conclusion']) for p in self.posts], [(MERGE, 'failure')])

    def test_only_trusted_callbacks_and_main_rechecks_can_start_authority(self):
        import yaml
        authority = yaml.safe_load((ROOT / '.github/workflows/decision-authority.yml').read_text())
        triggers = authority.get('on', authority.get(True))
        self.assertEqual(set(triggers), {'workflow_run', 'schedule', 'workflow_dispatch'})
        self.assertEqual(triggers['workflow_run'], {'workflows': ['Build Finite'], 'types': ['completed']})
        discovery = authority['jobs']['discover']
        for event in ('pull_request', 'pull_request_review', 'merge_group'):
            self.assertIn(f"github.event.workflow_run.event == '{event}'", discovery['if'])
        self.assertIn("github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'", discovery['if'])
        self.assertNotIn('pull_request_target', discovery['if'])
        collector = yaml.safe_load((ROOT / mod.COLLECTOR).read_text())
        events = collector.get('on', collector.get(True))
        self.assertEqual(events['pull_request_review']['types'], ['submitted', 'edited', 'dismissed'])
        self.assertEqual(events['merge_group']['types'], ['checks_requested'])
        for name, job in authority['jobs'].items():
            for step in job['steps']:
                if step.get('uses', '').startswith('actions/checkout@'):
                    expected = '${{ github.sha }}' if name == 'queue-dependabot' else 'main'
                    self.assertEqual(step['with']['ref'], expected)
                    self.assertFalse(step['with']['persist-credentials'])
        self.assertEqual(discovery['steps'][-1]['env']['RECHECK_PR'], "${{ inputs.pull_request || '' }}")

    def test_only_read_only_verification_can_start_the_isolated_queue_writer(self):
        import yaml
        job = yaml.safe_load((ROOT / '.github/workflows/decision-authority.yml').read_text())['jobs']['queue-dependabot']
        self.assertEqual(job['needs'], 'discover')
        self.assertEqual(job['permissions'], {'contents': 'read', 'pull-requests': 'read'})
        self.assertIn('github.ref_protected', job['if'])
        self.assertIn("needs.discover.outputs.dependabot != ''", job['if'])
        self.assertEqual(job['env']['EXPECTED_HEAD'], '${{ github.event.workflow_run.head_sha }}')
        steps = job['steps']
        verify = next(i for i, step in enumerate(steps) if step.get('id') == 'pins')
        self.assertIn('dependency_queue.py verify', steps[verify]['run'])
        self.assertEqual(steps[verify]['env']['GH_TOKEN'], '${{ github.token }}')
        self.assertNotIn('secrets.', json.dumps(steps[:verify + 1]))
        token, request = steps[verify + 1:]
        self.assertEqual(token['uses'], '$/.github/actions/review-app-token')
        self.assertEqual(token['if'], "steps.pins.outputs.target != ''")
        self.assertEqual(request['if'], token['if'])
        self.assertEqual(request['env']['GH_TOKEN'], '${{ steps.queue-token.outputs.token }}')
        self.assertEqual(request['env']['VERIFIED_TARGET'], '${{ steps.pins.outputs.target }}')
        self.assertEqual(request['run'], 'python3 scripts/ci/dependency_queue.py queue')

    def test_workflow_exposes_main_only_manual_recheck_and_cheap_periodic_repair(self):
        import yaml
        value = yaml.safe_load((ROOT / '.github/workflows/decision-authority.yml').read_text())
        trigger = value.get('on', value.get(True))
        self.assertTrue(trigger['workflow_dispatch']['inputs']['pull_request']['required'])
        self.assertEqual(len(trigger['schedule']), 1)
        discover = value['jobs']['discover']
        self.assertIn("github.ref == 'refs/heads/main'", discover['if'])
        self.assertFalse(any('setup-nix' in step.get('uses', '') for step in discover['steps']))
        self.assertEqual(value['jobs']['authority']['if'], "needs.discover.outputs.has-targets == 'true'")


if __name__ == '__main__':
    unittest.main()
