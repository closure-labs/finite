#!/usr/bin/env python3
"""Failure-path coverage for upstream resolution and candidate promotion."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
import py_compile
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


upstream = load('upstream', 'scripts/ci/bluefin-upstream.py')
publication = load('publication', 'scripts/bluebuild/publication.py')
app_identity = load('bluefin_pr_identity', 'scripts/ci/bluefin-pr-identity.py')
identity_module = load('identity_cache_contract', 'scripts/ci/image_identity.py')
NEW = 'sha256:' + 'a' * 64
IMAGE = 'sha256:' + 'b' * 64
IDENTITY = 'v1:' + 'c' * 64
PAYLOAD = '/nix/store/fixture.drv'
REVISION = 'f' * 40
RECOVERY_ENV = {'GITHUB_SHA': REVISION, 'GITHUB_REPOSITORY': upstream.PROJECT, 'GITHUB_REF': 'refs/heads/main'}


class BluefinProposalIdentity(unittest.TestCase):
    bot = {'id': 42, 'login': 'cl-decider[bot]', 'type': 'Bot'}
    expected_branch = 'automation/decider-update-bluefin'

    def proposal(self):
        repo = {'full_name': upstream.PROJECT}
        return {'state': 'open', 'title': 'sources: update Bluefin base digests', 'user': self.bot,
                'head': {'ref': self.expected_branch, 'repo': repo}, 'base': {'ref': 'main', 'repo': repo}}

    def test_bot_identity_matches_live_github_account_and_reserved_branch(self):
        for inventory in ([], [self.proposal()]):
            with (self.subTest(inventory=inventory),
                  patch.object(app_identity.subprocess, 'check_output', return_value=json.dumps(self.bot)) as account,
                  patch.object(app_identity, 'get_json', return_value=inventory) as pulls):
                self.assertEqual(app_identity.identity('cl-decider', 'cl-decider[bot]'), {
                    'name': 'cl-decider[bot]', 'email': '42+cl-decider[bot]@users.noreply.github.com',
                    'pr-author': 'app/cl-decider', 'branch': self.expected_branch})
                account.assert_called_once_with(['gh', 'api', 'users/cl-decider%5Bbot%5D'], text=True, timeout=30)
                pulls.assert_called_once_with('repos/closure-labs/finite/pulls?state=open&'
                                              'head=closure-labs%3Aautomation%2Fdecider-update-bluefin&per_page=2')

    def test_wrong_app_or_invalid_live_bot_identity_fails_before_branch_checks(self):
        with patch.object(app_identity.subprocess, 'check_output') as account:
            with self.assertRaisesRegex(ValueError, 'configured Decider'):
                app_identity.identity('other-app', 'cl-decider[bot]')
            account.assert_not_called()
        for record in ({**self.bot, 'type': 'User'}, {**self.bot, 'id': True}, {**self.bot, 'login': 'other[bot]'}):
            with (patch.object(app_identity.subprocess, 'check_output', return_value=json.dumps(record)),
                  patch.object(app_identity, 'get_json') as pulls):
                with self.assertRaisesRegex(ValueError, 'did not authenticate'):
                    app_identity.identity('cl-decider', 'cl-decider[bot]')
                pulls.assert_not_called()

    def test_proposal_conflicts_fail_before_opening_or_updating_a_pr(self):
        pull = self.proposal()
        for inventory in (
                [{**pull, 'user': {'id': 43, 'login': 'declarative-dale', 'type': 'User'}}],
                [{**pull, 'user': {**self.bot, 'id': 43}}],
                [{**pull, 'head': {**pull['head'], 'ref': 'automation/update-bluefin'}}],
                [{**pull, 'base': {**pull['base'], 'ref': 'topic'}}],
                [pull, pull]):
            with (self.subTest(inventory=inventory),
                  patch.object(app_identity.subprocess, 'check_output', return_value=json.dumps(self.bot)),
                  patch.object(app_identity, 'get_json', return_value=inventory)):
                with self.assertRaisesRegex(ValueError, 'Bluefin proposal'):
                    app_identity.identity('cl-decider', 'cl-decider[bot]')


class BluefinTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        shutil.copytree(ROOT / 'recipes', self.root / 'recipes')
        security = patch.object(publication.security, 'verify')
        security.start()
        self.addCleanup(security.stop)
        # This suite exercises upstream selection and promotion sequencing.
        # Receipt contents have dedicated desktop-qualification coverage; the
        # negative integration test below deliberately restores the real gate.
        self.desktop_verifier = publication.desktop.verify
        desktop = patch.object(publication.desktop, 'verify')
        self.desktop = desktop.start()
        self.addCleanup(desktop.stop)
        current_main = patch.object(publication, 'github', return_value={
            'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': 'f' * 40}})
        current_main.start()
        self.addCleanup(current_main.stop)
        self.approved = upstream.recipes(self.root)
        self.all_profiles = upstream.recipes(self.root, include_native=True)
        self.observed = {r['base']: r['digest'] for r in self.approved.values()}
        verification = patch.object(upstream, 'authenticate', return_value={'verified': True})
        verification.start()
        self.addCleanup(verification.stop)
        for module in (upstream, publication.upstream):
            mock = patch.object(module, 'image_identity', return_value=IDENTITY)
            mock.start()
            self.addCleanup(mock.stop)
            payload = patch.object(module, 'payload_derivation', return_value=PAYLOAD)
            payload.start()
            self.addCleanup(payload.stop)

    def snapshot(self):
        return {p.name: p.read_bytes() for p in (self.root / 'recipes').glob('*.yml')}

    def published(self, reference, **_kwargs):
        tag = reference.rsplit(':', 1)[1]
        profile, recipe = next((p, r) for p, r in self.all_profiles.items() if tag in r['tags'])
        return {'Digest': IMAGE, 'Labels': {
            'org.opencontainers.image.base.digest': recipe['digest'],
            'io.finite.profile': profile,
            'io.finite.build-inputs': IDENTITY,
            'io.finite.boot-architecture': 'native-composefs' if profile in upstream.NATIVE_PROFILES else None,
            'org.opencontainers.image.source': 'https://github.com/closure-labs/finite',
        }}

    def test_native_recipes_are_supported_without_changing_legacy_selection(self):
        self.assertEqual(set(upstream.recipes(self.root)), {'finite', 'finite-dev'})
        native = upstream.recipe('finite-native-dev', self.root)
        self.assertEqual(native['base'], 'ghcr.io/ublue-os/bluefin-dx')
        self.assertEqual(native['tags'], ['finite-native-dev'])
        self.assertEqual(set(upstream.recipes(self.root, include_native=True)),
                         {'finite', 'finite-dev', 'finite-native', 'finite-native-dev'})

    def test_observation_records_pending_updates_without_rewriting_recipes(self):
        before = self.snapshot()
        observed = {**self.observed, self.approved['finite']['base']: NEW}
        with patch.object(upstream, 'resolve_bases', return_value=observed):
            result = upstream.update(self.root, write=False)
        self.assertTrue(result['changed'])
        self.assertEqual(result['profiles'], ['finite', 'finite-native'])
        self.assertEqual(self.snapshot(), before)

    def test_proposal_rejects_main_or_upstream_inputs_that_advanced_while_pending(self):
        before = self.snapshot()
        base = self.approved['finite']['base']
        observed = {**self.observed, base: NEW}
        with patch.object(upstream, 'main_revision', return_value='e' * 40), \
                patch.object(upstream, 'resolve_bases') as resolve:
            with self.assertRaisesRegex(ValueError, 'Protected main changed'):
                upstream.apply_observation(observed, self.root, RECOVERY_ENV)
            resolve.assert_not_called()
        with patch.object(upstream, 'main_revision', return_value=REVISION), \
                patch.object(upstream, 'resolve_bases', return_value=self.observed):
            with self.assertRaisesRegex(ValueError, 'inputs changed while their proposal was pending'):
                upstream.apply_observation(observed, self.root, RECOVERY_ENV)
        self.assertEqual(self.snapshot(), before)
        with patch.object(upstream, 'main_revision', return_value=REVISION) as main, \
                patch.object(upstream, 'resolve_bases', return_value=observed):
            result = upstream.apply_observation(observed, self.root, RECOVERY_ENV)
        self.assertEqual(main.call_count, 2)
        self.assertEqual(result['observed'], observed)
        self.assertEqual(upstream.recipe('finite-native', self.root)['digest'], NEW)
        self.assertEqual(upstream.recipe('finite-dev', self.root)['digest'], self.approved['finite-dev']['digest'])

    def test_upstream_schedule_observes_both_families_but_only_proposes_gnome(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-bluefin.yml').read_text())
        events = workflow.get('on', workflow.get(True))
        self.assertIn('schedule', events)
        operation = events['workflow_dispatch']['inputs']['legacy_operation']
        self.assertEqual(operation['default'], 'observe')
        self.assertEqual(operation['options'], ['observe', 'update', 'recover'])
        jobs = workflow['jobs']
        protected = "github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main'"
        for job in ('check', 'dakota'):
            self.assertEqual(jobs[job]['if'], protected)
        self.assertEqual(jobs['dakota-proposal']['needs'], 'dakota')
        self.assertEqual(jobs['dakota-proposal']['if'], protected + " && needs.dakota.outputs.changed == 'true'")
        self.assertEqual(jobs['update']['if'], "github.event_name == 'workflow_dispatch' && "
                         "inputs.legacy_operation == 'update' && needs.check.outputs.changed == 'true'")
        self.assertEqual(jobs['recover']['if'], "github.event_name == 'workflow_dispatch' && "
                         "inputs.legacy_operation == 'recover' && " + protected)

    def test_observation_and_recovery_do_not_queue_behind_proposal_validation(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-bluefin.yml').read_text())
        self.assertNotIn('concurrency', workflow)
        observer, proposal, recovery = (workflow['jobs'][name] for name in ('check', 'update', 'recover'))
        self.assertNotIn('needs', observer)
        self.assertNotIn('needs', recovery)
        self.assertNotEqual(proposal['concurrency']['group'], recovery['concurrency']['group'])
        self.assertEqual(proposal['needs'], 'check')
        self.assertTrue(any(step.get('run', '').endswith('bluefin-upstream.py observe') for step in observer['steps']))
        confirms = next(step for step in observer['steps'] if step.get('name') == 'Confirm both configured Bluefin signatures')
        self.assertEqual(confirms['if'], "steps.resolve.outputs.held_for_signature == '{}'")

    def test_stable_pilot_compares_only_authenticated_classic_subjects(self):
        before = self.snapshot()
        base = self.approved['finite']['base']
        old = self.approved['finite']['digest']
        metadata = {'Architecture': 'amd64', 'Os': 'linux', 'Labels': {'org.opencontainers.image.version': '45'}}
        with (patch.object(upstream, 'resolve', return_value=NEW) as resolve,
              patch.object(upstream, 'inspect', return_value=metadata) as inspect,
              patch.object(upstream, 'authenticate', side_effect=lambda base, digest, root: {'image': base + '@' + digest}) as verify):
            result = upstream.stable_pilot(self.root)
        resolve.assert_called_once_with(base, 'stable')
        self.assertEqual([call.args for call in inspect.call_args_list], [(base + '@' + old,), (base + '@' + NEW,)])
        self.assertEqual([call.args for call in verify.call_args_list], [(base, old, self.root), (base, NEW, self.root)])
        self.assertEqual(result['profiles'], ['finite', 'finite-native'])
        self.assertEqual(result['approved']['digest'], old)
        self.assertEqual(result['candidate']['version'], '45')
        self.assertFalse(result['authorizesPublication'])
        self.assertEqual(self.snapshot(), before)

    def test_stable_pilot_rejects_unverified_candidate_without_editing_recipes(self):
        before = self.snapshot()
        with (patch.object(upstream, 'resolve', return_value=NEW),
              patch.object(upstream, 'inspect', return_value={'Architecture': 'amd64', 'Os': 'linux'}),
              patch.object(upstream, 'authenticate', side_effect=[{}, ValueError('bad signature')])):
            with self.assertRaisesRegex(ValueError, 'bad signature'):
                upstream.stable_pilot(self.root)
        self.assertEqual(self.snapshot(), before)

    def test_default_channel_cannot_silently_become_native(self):
        path = self.root / 'recipes/finite.yml'
        path.write_text(path.read_text().replace('labels:\n',
            'labels:\n  io.finite.boot-architecture: native-composefs\n', 1))
        with self.assertRaisesRegex(ValueError, 'boot architecture'):
            upstream.recipes(self.root)

    def test_unchanged_poll_is_noop(self):
        before = self.snapshot()
        with patch.object(upstream, 'resolve', side_effect=lambda base, _: self.observed[base]) as resolve:
            self.assertFalse(upstream.update(self.root)['changed'])
        self.assertEqual({call.args for call in resolve.call_args_list},
                         {(recipe['base'], recipe['channel']) for recipe in self.approved.values()})
        self.assertEqual(before, self.snapshot())

    def test_changed_foundation_updates_only_its_active_profile(self):
        self.observed['ghcr.io/ublue-os/bluefin'] = NEW
        before = self.snapshot()
        result = upstream.update(self.root, self.observed)
        self.assertEqual(set(result['profiles']), {'finite', 'finite-native'})
        for name, content in self.snapshot().items():
            if name.startswith('bluefin-dx'):
                self.assertEqual(content, before[name])
        self.assertFalse(upstream.update(self.root, self.observed)['changed'])

    def test_second_lookup_failure_changes_nothing(self):
        before = self.snapshot()
        with patch.object(upstream, 'resolve', side_effect=[NEW, RuntimeError('registry unavailable')]):
            with self.assertRaises(RuntimeError):
                upstream.update(self.root)
        self.assertEqual(before, self.snapshot())

    def test_invalid_observation_changes_nothing(self):
        before = self.snapshot()
        self.observed['ghcr.io/ublue-os/bluefin'] = 'stable'
        with self.assertRaises(ValueError):
            upstream.update(self.root, self.observed)
        self.assertEqual(before, self.snapshot())

    def test_signature_failure_does_not_change_any_recipe(self):
        before = self.snapshot()
        self.observed['ghcr.io/ublue-os/bluefin'] = NEW
        with patch.object(upstream, 'authenticate', side_effect=[{'verified': True},
                          subprocess.CalledProcessError(1, 'cosign')]):
            with self.assertRaises(subprocess.CalledProcessError):
                upstream.update(self.root, self.observed)
        self.assertEqual(before, self.snapshot())

    def test_relayed_observations_are_verified_before_apply(self):
        with patch.object(upstream, 'authenticate', return_value={'verified': True}) as verify:
            result = upstream.update(self.root, self.observed)
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(len(result['verified']), 2)

    def test_proposal_advances_the_signed_family_and_retains_the_other_pin(self):
        classic = self.approved['finite']['base']
        dx = self.approved['finite-dev']['base']
        observed = {classic: NEW, dx: IMAGE}
        before = self.snapshot()

        def verify(base, value, root, *, detect_missing=False):
            if (base, value) == (dx, IMAGE):
                self.assertTrue(detect_missing)
                raise upstream.MissingPublisherSignature('unsigned DX digest')
            return {'image': base + '@' + value}

        with (patch.object(upstream, 'resolve_bases', return_value=observed),
              patch.object(upstream, 'main_revision', return_value=REVISION),
              patch.object(upstream, 'authenticate', side_effect=verify), patch('sys.stderr')):
            result = upstream.update(self.root, write=False, hold_unsigned=True)
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(upstream.apply_observation(result['observed'], self.root, RECOVERY_ENV)['profiles'],
                             ['finite', 'finite-native'])
        self.assertEqual(result['held_for_signature'], {dx: {'observed': IMAGE, 'retained': self.observed[dx]}})
        self.assertEqual({proof['image'] for proof in result['verified']}, {classic + '@' + NEW, dx + '@' + self.observed[dx]})
        self.assertEqual(result['observed'], observed)
        self.assertEqual(upstream.recipe('finite-native', self.root)['digest'], NEW)
        for profile in ('finite-dev', 'finite-native-dev'):
            self.assertEqual(self.snapshot()[profile + '.yml'], before[profile + '.yml'])

    def test_missing_signature_on_approved_pin_cannot_be_held(self):
        before = self.snapshot()
        classic, dx = 'ghcr.io/ublue-os/bluefin', 'ghcr.io/ublue-os/bluefin-dx'
        missing = upstream.MissingPublisherSignature('signature absent')
        for dx_digest, failures in ((self.observed[dx], [missing]), (IMAGE, [missing, missing])):
            with self.subTest(dx_digest=dx_digest), \
                    patch.object(upstream, 'authenticate', side_effect=[{}, *failures]):
                with self.assertRaises(upstream.MissingPublisherSignature):
                    upstream.update(self.root, {classic: NEW, dx: dx_digest}, hold_unsigned=True)
            self.assertEqual(self.snapshot(), before)

    def test_retired_profiles_are_rejected_before_reconciliation(self):
        self.assertEqual(set(upstream.PROFILES), {'finite', 'finite-dev'})
        empty = {'checks': False, 'nix': False, 'profiles': []}
        for profile in ('bluefin-next', 'bluefin-dx-next'):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                upstream.merge_impact(empty, {**empty, 'profiles': [profile]})

    def test_single_manifest_is_hashed_then_inspected_by_digest(self):
        raw = b'{"schemaVersion":2,"config":{}}'
        expected = 'sha256:' + hashlib.sha256(raw).hexdigest()
        with patch.object(upstream, 'inspect', side_effect=[raw, {'Architecture': 'amd64', 'Os': 'linux'}]) as inspect:
            self.assertEqual(upstream.resolve('ghcr.io/ublue-os/bluefin'), expected)
        self.assertEqual(inspect.call_args.args[0], 'ghcr.io/ublue-os/bluefin@' + expected)

    def test_index_selects_only_linux_amd64_child(self):
        raw = json.dumps({'manifests': [
            {'digest': IMAGE, 'platform': {'os': 'linux', 'architecture': 'arm64'}},
            {'digest': NEW, 'platform': {'os': 'linux', 'architecture': 'amd64'}},
        ]}).encode()
        with patch.object(upstream, 'inspect', side_effect=[raw, {'Architecture': 'amd64', 'Os': 'linux'}]):
            self.assertEqual(upstream.resolve('base'), NEW)
        with patch.object(upstream, 'inspect', return_value=b'{"manifests":[]}'):
            with self.assertRaises(ValueError):
                upstream.resolve('base')

    def test_wrong_platform_fails(self):
        with patch.object(upstream, 'inspect', side_effect=[b'{}', {'Architecture': 'arm64', 'Os': 'linux'}]):
            with self.assertRaises(ValueError):
                upstream.resolve('base')

    def test_transient_registry_failures_have_bounded_retries(self):
        failure = subprocess.CompletedProcess([], 1, b'', b'502 Bad Gateway')
        success = subprocess.CompletedProcess([], 0, b'{}', b'')
        with patch.object(upstream.subprocess, 'run', side_effect=[failure, success]) as run, patch.object(upstream.time, 'sleep') as sleep:
            self.assertEqual(upstream.inspect('base'), {})
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args.kwargs['timeout'], 30)
            sleep.assert_called_once_with(2)
        with patch.object(upstream.subprocess, 'run', return_value=failure) as run, patch.object(upstream.time, 'sleep'):
            with self.assertRaises(RuntimeError):
                upstream.inspect('base')
            self.assertEqual(run.call_count, 4)

    def test_only_manifest_unknown_is_missing(self):
        for message in [b'unauthorized', b'403 Forbidden', b'404 Not Found']:
            with self.subTest(message=message), patch.object(upstream.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', message)) as run:
                with self.assertRaises(RuntimeError):
                    upstream.inspect('base', allow_missing=True)
                self.assertEqual(run.call_count, 1)
        with patch.object(upstream.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'manifest unknown')):
            self.assertIsNone(upstream.inspect('base', allow_missing=True))

    def test_reconciliation_uses_approved_pins_and_checks_aliases(self):
        with patch.object(upstream, 'inspect', side_effect=self.published):
            self.assertEqual(upstream.reconcile(self.root)['profiles'], [])
        def alias_drift(reference, **kwargs):
            image = self.published(reference, **kwargs)
            if reference.endswith(':latest'):
                image['Digest'] = NEW
            return image
        with patch.object(upstream, 'inspect', side_effect=alias_drift):
            self.assertEqual(upstream.reconcile(self.root)['profiles'], ['finite'])
        def missed_publication(reference, **kwargs):
            image = self.published(reference, **kwargs)
            if reference.endswith(':finite-dev'):
                image['Labels']['org.opencontainers.image.base.digest'] = NEW
            return image
        with patch.object(upstream, 'inspect', side_effect=missed_publication):
            self.assertEqual(upstream.reconcile(self.root)['profiles'], ['finite-dev'])

    def test_payload_failure_stops_before_identity_or_registry_reads(self):
        for error in (subprocess.CalledProcessError(1, 'nix'), subprocess.TimeoutExpired('nix', 300)):
            with self.subTest(error=error), patch.object(upstream, 'payload_derivation', side_effect=error), \
                    patch.object(upstream, 'image_identity') as identity, patch.object(upstream, 'inspect') as inspect:
                with self.assertRaises(type(error)):
                    upstream.reconcile(self.root)
                identity.assert_not_called()
                inspect.assert_not_called()

    def test_shared_payload_keeps_profile_and_alias_read_order(self):
        events = []
        def identity(profile, root, *, payload):
            self.assertEqual(payload, PAYLOAD)
            events.append('identity:' + profile)
            return IDENTITY
        def inspect(reference, **kwargs):
            events.append('inspect:' + reference.rsplit(':', 1)[1])
            return self.published(reference, **kwargs)
        def evaluate(root):
            events.append('payload')
            return PAYLOAD
        with patch.object(upstream, 'payload_derivation', side_effect=evaluate), \
                patch.object(upstream, 'image_identity', side_effect=identity), \
                patch.object(upstream, 'inspect', side_effect=inspect):
            self.assertEqual(upstream.reconcile(self.root)['profiles'], [])
        self.assertEqual(events, ['payload', 'identity:finite', 'inspect:finite-vintage', 'inspect:finite', 'inspect:latest',
                                  'identity:finite-dev', 'inspect:finite-vintage-dev', 'inspect:finite-dev'])

    def test_registry_failure_after_shared_evaluation_is_not_a_success(self):
        with patch.object(upstream, 'inspect', side_effect=RuntimeError('registry unavailable')):
            with self.assertRaisesRegex(RuntimeError, 'registry unavailable'):
                upstream.reconcile(self.root)

    def test_invalid_recipes_fail_before_payload_evaluation(self):
        with patch.object(upstream, 'recipes', side_effect=ValueError('Invalid recipe')), \
                patch.object(upstream, 'payload_derivation') as evaluate:
            with self.assertRaisesRegex(ValueError, 'Invalid recipe'):
                upstream.reconcile(self.root)
            evaluate.assert_not_called()

    def test_docs_push_recovers_replaced_pending_publication(self):
        docs = {'checks': False, 'nix': False, 'profiles': []}
        with patch.object(upstream, 'inspect', side_effect=self.published):
            self.assertEqual(upstream.merge_impact(upstream.reconcile(self.root), docs), docs)
        def unpublished(reference, **kwargs):
            image = self.published(reference, **kwargs)
            if reference.endswith(':finite-dev'):
                image['Labels']['io.finite.build-inputs'] = 'v1:' + 'd' * 64
            return image
        with patch.object(upstream, 'inspect', side_effect=unpublished):
            self.assertEqual(upstream.merge_impact(upstream.reconcile(self.root), docs),
                             {'checks': True, 'nix': False, 'profiles': ['finite-dev']})

    def test_reconciliation_preserves_diff_selection_and_payload_comparison(self):
        pending = {'checks': True, 'nix': False, 'profiles': ['finite-dev']}
        impact = {'checks': True, 'nix': True, 'profiles': ['finite']}
        self.assertEqual(upstream.merge_impact(pending, impact),
                         {'checks': True, 'nix': True, 'profiles': ['finite', 'finite-dev']})
        with self.assertRaises(ValueError):
            upstream.merge_impact(pending, {**impact, 'profiles': ['untrusted-profile']})

    def test_missing_channel_requires_recovery_but_outage_fails(self):
        with patch.object(upstream, 'inspect', return_value=None):
            self.assertEqual(set(upstream.reconcile(self.root)['profiles']), set(upstream.PROFILES))
        with patch.object(upstream, 'inspect', side_effect=RuntimeError('outage')):
            with self.assertRaises(RuntimeError):
                upstream.reconcile(self.root)

    def test_recovery_reports_stable_native_drift_without_dispatch(self):
        def only_stable_drift(reference, **kwargs):
            if reference.endswith(':finite-native'):
                return None
            return self.published(reference, **kwargs)

        with patch.dict(os.environ, RECOVERY_ENV), patch.object(upstream, 'inspect', side_effect=only_stable_drift), \
                patch.object(upstream, 'signed_publication', return_value=True) as signature, \
                patch.object(upstream, 'github') as github, patch.object(upstream.subprocess, 'run') as run:
            self.assertEqual(upstream.recover(self.root), {'sourceRevision': REVISION, 'channels': {
                'finite': 'signed-current', 'finite-dev': 'signed-current', 'finite-native': 'awaiting-protected-qualification',
                'finite-native-dev': 'signed-current',
            }})
            signature.assert_called_once_with(IMAGE, self.root)
            github.assert_not_called()
            run.assert_not_called()

    def test_matching_labels_with_unverified_signature_do_not_establish_delivery(self):
        matches = {'finite': IMAGE, 'finite-dev': NEW, 'finite-native': None, 'finite-native-dev': IMAGE}
        with patch.dict(os.environ, RECOVERY_ENV), patch.object(upstream, 'matching_publications', return_value=matches), \
                patch.object(upstream, 'signed_publication', side_effect=lambda digest, root: digest == IMAGE), \
                patch.object(upstream, 'github') as github, patch.object(upstream.subprocess, 'run') as run, \
                patch('sys.stderr'):
            states = upstream.recover(self.root)['channels']
        self.assertEqual(states['finite'], 'signed-current')
        self.assertEqual(states['finite-dev'], 'signature-unverified')
        self.assertEqual(states['finite-native'], 'awaiting-protected-qualification')
        github.assert_not_called()
        run.assert_not_called()

    def test_publication_signature_uses_finite_key_and_exact_digest(self):
        with patch.object(upstream.subprocess, 'run') as run:
            self.assertTrue(upstream.signed_publication(IMAGE, self.root))
        run.assert_called_once_with(['cosign', 'verify', '--new-bundle-format=false', '--key',
                                     str(self.root / 'cosign.pub'), upstream.REPOSITORY + '@' + IMAGE],
                                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        for failure in (subprocess.CalledProcessError(1, 'cosign'), subprocess.TimeoutExpired('cosign', 90)):
            with patch.object(upstream.subprocess, 'run', side_effect=failure):
                self.assertFalse(upstream.signed_publication(IMAGE, self.root))

    def test_recovery_dispatches_only_the_profile_without_active_publication(self):
        def inspect(reference, **kwargs):
            image = self.published(reference, **kwargs)
            if reference.endswith((':finite-dev', ':finite-native-dev')):
                image['Labels']['io.finite.build-inputs'] = 'v1:' + 'd' * 64
            return image

        active = {'id': 23, 'run_attempt': 2, 'event': 'push', 'status': 'in_progress', 'head_sha': REVISION,
                  'head_branch': 'main', 'path': '.github/workflows/build.yml',
                  'head_repository': {'full_name': upstream.PROJECT}, 'display_title': 'Build Finite'}

        def github(path):
            if path.startswith('actions/workflows/'):
                runs = [active] if '&status=in_progress&' in path else []
                return {'total_count': len(runs), 'workflow_runs': runs}
            if path == 'actions/runs/23/attempts/2/jobs?per_page=100':
                return {'total_count': 3, 'jobs': [
                    {'name': 'Publish (finite-dev) / qualification / phase (fresh)', 'status': 'in_progress'},
                    {'name': 'Native production / Verify exact production image and boot its ISO', 'status': 'completed'},
                    {'name': 'Publish release / publish', 'status': 'in_progress'},
                ]}
            if path == 'git/ref/heads/main':
                return {'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': REVISION}}
            self.fail(f'Unexpected request: {path}')

        with patch.dict(os.environ, RECOVERY_ENV), patch.object(upstream, 'inspect', side_effect=inspect), \
                patch.object(upstream, 'signed_publication', return_value=True), \
                patch.object(upstream, 'github', side_effect=github), patch.object(upstream.subprocess, 'run') as run:
            states = upstream.recover(self.root)['channels']
            self.assertEqual(states['finite-dev'], 'publication-active')
            self.assertEqual(states['finite-native-dev'], 'dispatched')
            run.assert_called_once_with(['gh', 'workflow', 'run', 'build.yml', '--repo', upstream.PROJECT,
                                         '--ref', 'main', '-f', 'target=finite-native-dev',
                                         '-f', 'manual_recovery=true', '-f', 'recovery_revision=' + REVISION], check=True, timeout=90)

    def test_automatic_run_defers_only_unresolved_lanes_before_matrix_jobs_appear(self):
        pending = {'finite', 'finite-dev', 'finite-native-dev'}
        run = {'id': 47878182409, 'run_attempt': 1, 'event': 'push', 'status': 'in_progress',
               'head_sha': REVISION, 'head_branch': 'main', 'path': '.github/workflows/build.yml',
               'head_repository': {'full_name': upstream.PROJECT}, 'display_title': 'Build Finite'}
        selecting = [{'name': 'Select checks', 'status': 'completed', 'conclusion': 'success'},
                     {'name': 'Nix and runtime contracts', 'status': 'in_progress'}]
        legacy = [{'name': 'Publish (finite-dev) / build / build', 'status': 'in_progress'}]
        native = [{'name': 'Native production / root / build', 'status': 'in_progress'}]
        native_skipped = [{'name': 'Native production / root', 'status': 'completed', 'conclusion': 'skipped'}]
        legacy_skipped = [{'name': 'Publish (${{ matrix.profile }})', 'status': 'completed', 'conclusion': 'skipped'}]
        cases = [([], set(), pending), (selecting, set(), pending),
                 (legacy, {'finite-dev'}, {'finite-native-dev'}),
                 (native, {'finite-native-dev'}, {'finite', 'finite-dev'}),
                 (legacy + native, {'finite-dev', 'finite-native-dev'}, set()),
                 (legacy + native_skipped, {'finite-dev'}, set()),
                 (legacy_skipped + native_skipped, set(), set())]
        for jobs, active, waiting in cases:
            with self.subTest(jobs=jobs):
                def github(path):
                    if path == 'actions/runs/47878182409/attempts/1/jobs?per_page=100':
                        return {'jobs': jobs, 'total_count': len(jobs)}
                    runs = [run] if '&status=in_progress&' in path else []
                    return {'workflow_runs': runs, 'total_count': len(runs)}
                with patch.object(upstream, 'github', side_effect=github):
                    self.assertEqual(upstream.active_publication_profiles(REVISION, pending), (active, waiting))

    def test_recovery_defers_dispatch_when_exact_automatic_plan_is_pending(self):
        with patch.dict(os.environ, RECOVERY_ENV), \
                patch.object(upstream, 'matching_publications', return_value={'finite-dev': None}), \
                patch.object(upstream, 'active_publication_profiles', return_value=(set(), {'finite-dev'})), \
                patch.object(upstream.subprocess, 'run') as run:
            self.assertEqual(upstream.recover(self.root)['channels']['finite-dev'], 'publication-selection-pending')
        run.assert_not_called()

    def test_explicit_queued_recovery_is_correlated_by_title_before_jobs_exist(self):
        active = {'id': 24, 'run_attempt': 1, 'event': 'workflow_dispatch', 'status': 'queued',
                  'head_sha': REVISION, 'head_branch': 'main', 'path': '.github/workflows/build.yml',
                  'head_repository': {'full_name': upstream.PROJECT},
                  'display_title': 'Build Finite [target:finite-native-dev]'}

        def github(path):
            self.assertIn('actions/workflows/build.yml/runs?', path)
            self.assertIn(f'head_sha={REVISION}', path)
            runs = [active] if '&status=queued&' in path else []
            return {'total_count': len(runs), 'workflow_runs': runs}

        with patch.object(upstream, 'github', side_effect=github):
            self.assertEqual(upstream.active_publication_profiles(REVISION, {'finite-native-dev'}), ({'finite-native-dev'}, set()))

        workflow = yaml.safe_load((ROOT / '.github/workflows/build.yml').read_text())
        self.assertIn("format(' [target:{0}]', inputs.target)", workflow['run-name'])
        self.assertIn("format(' [decision:{0}]', inputs.decision_request)", workflow['run-name'])

    def test_recovery_fails_closed_on_incomplete_run_inventory(self):
        with patch.object(upstream, 'github', return_value={'total_count': 12, 'workflow_runs': []}):
            with self.assertRaisesRegex(ValueError, 'Incomplete workflow_runs inventory'):
                upstream.active_publication_profiles(REVISION, {'finite-native-dev'})

    def test_advanced_main_prevents_stale_recovery_dispatch(self):
        with patch.dict(os.environ, RECOVERY_ENV), \
                patch.object(upstream, 'matching_publications', return_value={'finite-native-dev': None}), \
                patch.object(upstream, 'active_publication_profiles', return_value=(set(), set())), \
                patch.object(upstream, 'main_revision', return_value='e' * 40), patch.object(upstream.subprocess, 'run') as run:
            self.assertEqual(upstream.recover(self.root)['channels']['finite-native-dev'], 'superseded')
            run.assert_not_called()

    def test_freshness_accepts_independent_resolutions_even_if_both_parent_runs_failed(self):
        now = datetime(2026, 9, 7, 12, tzinfo=timezone.utc)
        run = {'id': 12, 'created_at': '2026-09-07T10:00:00Z', 'conclusion': 'failure'}
        job = {'name': 'Resolve Bluefin upstream', 'conclusion': 'success', 'completed_at': '2026-09-07T10:05:00Z',
               'html_url': 'https://github.com/check', 'steps': [
                   {'name': 'Resolve configured Bluefin linux/amd64 digests', 'conclusion': 'success'}]}
        later = {**run, 'id': 13, 'created_at': '2026-09-07T11:00:00Z'}
        dakota = {'name': 'Resolve Dakota stable', 'conclusion': 'success', 'completed_at': '2026-09-07T11:05:00Z',
                  'html_url': 'https://github.com/dakota'}
        with patch.object(upstream, 'github', side_effect=[{'workflow_runs': [later, run]},
                                                           {'jobs': [dakota]}, {'jobs': [job]}]):
            self.assertEqual(upstream.freshness(now), {'last_success': job['completed_at'], 'url': job['html_url'],
                             'dakota_last_success': dakota['completed_at'], 'dakota_url': dakota['html_url']})
        job['conclusion'] = 'failure'
        with patch.object(upstream, 'github', side_effect=[{'workflow_runs': [run]}, {'jobs': [job, dakota]}]):
            with self.assertRaisesRegex(RuntimeError, 'both configured Bluefin signatures'):
                upstream.freshness(now)
        with patch.object(upstream, 'github', return_value={'workflow_runs': []}):
            with self.assertRaises(RuntimeError):
                upstream.freshness(now)

    def test_freshness_does_not_count_a_successful_poll_with_an_unsigned_family(self):
        now = datetime(2026, 9, 7, 12, tzinfo=timezone.utc)
        run = {'id': 12, 'created_at': '2026-09-07T10:00:00Z'}
        job = {'name': 'Resolve Bluefin upstream', 'conclusion': 'success', 'completed_at': '2026-09-07T10:05:00Z',
               'html_url': 'https://github.com/check', 'steps': [
                   {'name': 'Check configured Bluefin Classic and DX signatures', 'conclusion': 'success'}]}
        dakota = {**job, 'name': 'Resolve Dakota stable'}
        for conclusion in (None, 'skipped', 'success'):
            steps = job['steps'] + ([{'name': 'Confirm both configured Bluefin signatures', 'conclusion': conclusion}]
                                    if conclusion is not None else [])
            with self.subTest(conclusion=conclusion), patch.object(upstream, 'github', side_effect=[
                    {'workflow_runs': [run]}, {'jobs': [{**job, 'steps': steps}, dakota]}]):
                if conclusion == 'success':
                    self.assertEqual(upstream.freshness(now)['last_success'], job['completed_at'])
                else:
                    with self.assertRaisesRegex(RuntimeError, 'both configured Bluefin signatures'):
                        upstream.freshness(now)

    def test_freshness_requires_a_successful_in_window_dakota_resolution(self):
        now = datetime(2026, 9, 7, 12, tzinfo=timezone.utc)
        run = {'id': 12, 'created_at': '2026-09-06T11:55:00Z', 'conclusion': 'success'}
        classic = {'name': 'Resolve Bluefin upstream', 'conclusion': 'success', 'completed_at': '2026-09-06T12:00:00Z',
                   'html_url': 'https://github.com/classic', 'steps': [
                       {'name': 'Confirm both configured Bluefin signatures', 'conclusion': 'success'}]}
        dakota = {**classic, 'name': 'Resolve Dakota stable'}
        cases = ([], [{**dakota, 'conclusion': 'skipped'}], [{**dakota, 'conclusion': 'failure'}],
                 [{**dakota, 'name': 'Propose Dakota stable update'}],
                 [{**dakota, 'completed_at': '2026-09-06T11:59:59Z'}],
                 [{**dakota, 'completed_at': '2026-09-07T12:00:01Z'}])
        for jobs in cases:
            with self.subTest(jobs=jobs), patch.object(upstream, 'github', side_effect=[
                    {'workflow_runs': [run]}, {'jobs': [classic, *jobs]}]):
                with self.assertRaisesRegex(RuntimeError, 'No check verified Dakota stable'):
                    upstream.freshness(now)
        with patch.object(upstream, 'github', side_effect=[{'workflow_runs': [run]}, {'jobs': [classic, dakota]}]):
            self.assertEqual(upstream.freshness(now)['dakota_last_success'], '2026-09-06T12:00:00Z')

    def prepare(self, publish=True):
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), patch.object(publication.upstream, 'inspect', side_effect=self.published), patch.object(publication.subprocess, 'run'):
            publication.prepare('finite', publish, self.root)

    def recovery_policy(self):
        path = self.root / 'automation/qualification-recovery.json'
        path.parent.mkdir(exist_ok=True)
        policy = {'schema': 1, 'profiles': {'finite': {
            'publishedDigest': IMAGE, 'baselineDigest': NEW, 'reason': 'Missing initramfs'}}}
        path.write_text(json.dumps(policy))
        return path, policy

    def prepare_recovery(self):
        self.recovery_policy()
        baseline = {'Digest': NEW, 'Labels': {'io.finite.profile': 'finite'}}
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), \
                patch.object(publication.upstream, 'inspect', side_effect=[self.published(upstream.REPOSITORY + ':finite-vintage'), baseline,
                             self.published(upstream.REPOSITORY + ':finite'), self.published(upstream.REPOSITORY + ':latest')]), \
                patch.object(publication.subprocess, 'run') as run:
            publication.prepare('finite', True, self.root)
        self.assertEqual([call.args[0][-1] for call in run.call_args_list],
                         [upstream.REPOSITORY + '@' + IMAGE, upstream.REPOSITORY + '@' + NEW])
        return self.root / '.bluebuild'

    def test_recovery_only_applies_to_exact_profile_and_broken_digest(self):
        self.recovery_policy()
        self.assertEqual(publication.recovery_baseline('finite', IMAGE, self.root),
                         (NEW, 'Missing initramfs'))
        self.assertEqual(publication.recovery_baseline('finite', NEW, self.root), (NEW, ''))
        self.assertEqual(publication.recovery_baseline('finite-dev', IMAGE, self.root), (IMAGE, ''))

    def test_invalid_recovery_policy_fails_closed(self):
        path, policy = self.recovery_policy()
        for key, value in [('publishedDigest', ''), ('baselineDigest', IMAGE), ('reason', '')]:
            invalid = json.loads(json.dumps(policy))
            invalid['profiles']['finite'][key] = value
            path.write_text(json.dumps(invalid))
            with self.assertRaises(ValueError):
                publication.recovery_baseline('finite', IMAGE, self.root)

    def test_recovery_forces_qualification_and_records_both_digests(self):
        evidence = self.prepare_recovery()
        record = json.loads((evidence / 'finite-publication.json').read_text())
        self.assertTrue(record['qualify'])
        self.assertEqual(record['publishedDigest'], IMAGE)
        self.assertEqual(record['previousDigest'], NEW)
        self.assertEqual(record['recoveryReason'], 'Missing initramfs')

    def test_wrong_profile_or_unsigned_recovery_never_mutates_recipe(self):
        self.recovery_policy()
        before = self.snapshot()
        wrong = {'Digest': NEW, 'Labels': {'io.finite.profile': 'finite-dev'}}
        with patch.object(publication.upstream, 'inspect', side_effect=[self.published(upstream.REPOSITORY + ':finite'), wrong]), \
                patch.object(publication.subprocess, 'run'):
            with self.assertRaisesRegex(ValueError, 'different profile'):
                publication.prepare('finite', True, self.root)
        with patch.object(publication.upstream, 'inspect', return_value=self.published(upstream.REPOSITORY + ':finite')), \
                patch.object(publication.subprocess, 'run', side_effect=[None, subprocess.CalledProcessError(1, 'cosign')]):
            with self.assertRaises(subprocess.CalledProcessError):
                publication.prepare('finite', True, self.root)
        self.assertEqual(self.snapshot(), before)

    def test_recovery_promotion_requires_exact_acceptance_and_unchanged_channel(self):
        evidence = self.prepare_recovery()
        candidate = upstream.REPOSITORY + '@sha256:' + 'd' * 64
        (evidence / 'finite-image-ref.txt').write_text(candidate)
        acceptance = {'accepted': True, 'candidate': candidate, 'previousDigest': NEW,
                      'profile': 'finite', 'revision': 'f' * 40,
                      'buildIdentity': IDENTITY, 'secureBoot': True, 'encryptedRoot': True}
        path = evidence / 'finite-acceptance.json'
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), patch.object(publication.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'lacks matching successful'):
                publication.promote('finite', self.root)
            for key, value in [('accepted', False), ('previousDigest', IMAGE), ('secureBoot', False)]:
                path.write_text(json.dumps({**acceptance, key: value}))
                with self.assertRaisesRegex(ValueError, 'lacks matching successful'):
                    publication.promote('finite', self.root)
            path.write_text(json.dumps(acceptance))
            with patch.object(publication.upstream, 'inspect', return_value={'Digest': NEW}):
                with self.assertRaisesRegex(ValueError, 'Public channel changed'):
                    publication.promote('finite', self.root)
            self.assertFalse(any(call.args[0][0] == 'skopeo' for call in run.call_args_list))
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), \
                self.promotion_registry({'finite-vintage': IMAGE, 'finite': IMAGE, 'latest': IMAGE}) as run:
            publication.promote('finite', self.root)
            self.assertEqual(run.call_count, 4)

    def test_recovery_record_cannot_skip_or_change_reviewed_baseline(self):
        evidence = self.prepare_recovery()
        path = evidence / 'finite-publication.json'
        original = json.loads(path.read_text())
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), patch.object(publication.subprocess, 'run') as run:
            for key, value in [('qualify', False), ('previousDigest', IMAGE), ('recoveryReason', '')]:
                path.write_text(json.dumps({**original, key: value}))
                with self.assertRaisesRegex(ValueError, 'reviewed recovery baseline'):
                    publication.promote('finite', self.root)
            run.assert_not_called()

    def test_candidate_preparation_never_exposes_channel_tags(self):
        self.prepare()
        recipe = upstream.yaml.safe_load((self.root / 'recipes/finite.yml').read_text())
        self.assertEqual(recipe['alt-tags'], ['candidate-finite'])
        self.assertEqual(recipe['image-version'], self.approved['finite']['channel'] + '@' + self.approved['finite']['digest'])
        record = json.loads((self.root / '.bluebuild/finite-publication.json').read_text())
        self.assertEqual(record['tags'], ['finite-vintage', 'finite', 'latest'])

    def test_first_vintage_publication_qualifies_the_signed_legacy_predecessor(self):
        for profile, tag in (('finite', 'finite-vintage'), ('finite-dev', 'finite-vintage-dev')):
            with self.subTest(profile=profile):
                recipe_path = self.root / 'recipes' / f'{profile}.yml'
                original_recipe = recipe_path.read_bytes()
                evidence = self.root / '.bluebuild'
                revision = 'f' * 40
                image = upstream.REPOSITORY + '@' + NEW

                def inspect(reference, **kwargs):
                    return None if reference.endswith(':' + tag) else self.published(reference, **kwargs)

                with patch.dict(os.environ, GITHUB_SHA=revision), \
                        patch.object(publication.upstream, 'inspect', side_effect=inspect), \
                        patch.object(publication, 'authenticate_predecessor') as authenticate:
                    publication.prepare(profile, True, self.root)
                    authenticate.assert_called_once_with(profile, IMAGE, self.root)
                recipe_path.write_bytes(original_recipe)
                record = json.loads((evidence / f'{profile}-publication.json').read_text())
                self.assertEqual(record['publishedDigest'], '')
                self.assertEqual(record['previousDigest'], IMAGE)
                self.assertEqual(record['publishedAliases'][profile], IMAGE)
                acceptance = {'accepted': True, 'candidate': image, 'previousDigest': IMAGE,
                              'profile': profile, 'revision': revision, 'buildIdentity': IDENTITY,
                              'secureBoot': True, 'encryptedRoot': True}
                (evidence / f'{profile}-image-ref.txt').write_text(image)
                (evidence / f'{profile}-acceptance.json').write_text(json.dumps(acceptance))
                tags = record['publishedAliases'].copy()
                with patch.dict(os.environ, GITHUB_SHA=revision), self.promotion_registry(tags) as run:
                    publication.promote(profile, self.root)
                    written_tags = [call.args[0][-1].rsplit(':', 1)[1]
                                    for call in run.call_args_list if call.args[0][0] == 'skopeo']
                    self.assertEqual(written_tags, record['tags'])
                self.assertEqual(tags, dict.fromkeys(record['tags'], NEW))

    def test_manual_qualification_overrides_matching_input_identity(self):
        with patch.dict(os.environ, FORCE_QUALIFICATION='true'):
            self.prepare()
        record = json.loads((self.root / '.bluebuild/finite-publication.json').read_text())
        self.assertTrue(record['qualify'])

    def test_untrusted_predecessor_never_mutates_recipe(self):
        before = self.snapshot()
        with patch.object(publication.upstream, 'inspect', side_effect=self.published), \
                patch.object(publication.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'cosign')):
            with self.assertRaises(subprocess.CalledProcessError):
                publication.prepare('finite', True, self.root)
        self.assertEqual(before, self.snapshot())

    def test_validation_keeps_recipe_and_cannot_promote(self):
        before = self.snapshot()
        self.prepare(False)
        after = self.snapshot()
        self.assertEqual(before['finite-dev.yml'], after['finite-dev.yml'])
        self.assertEqual(upstream.yaml.safe_load(after['finite.yml'])['alt-tags'], ['finite-vintage', 'finite', 'latest'])
        with self.assertRaises(ValueError), patch.object(publication.subprocess, 'run') as run:
            publication.promote('finite', self.root)
        run.assert_not_called()

    def test_unverified_candidate_cannot_promote(self):
        self.prepare()
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), patch.object(publication.subprocess, 'run') as run:
            with self.assertRaises(FileNotFoundError):
                publication.promote('finite', self.root)
            run.assert_not_called()

    def accepted_candidate(self, image):
        acceptance = {'accepted': True, 'candidate': image, 'previousDigest': IMAGE,
                      'profile': 'finite', 'revision': 'f' * 40,
                      'buildIdentity': IDENTITY, 'secureBoot': True, 'encryptedRoot': True}
        (self.root / '.bluebuild/finite-acceptance.json').write_text(json.dumps(acceptance))

    @contextmanager
    def promotion_registry(self, tags, *, stop_before=None):
        def inspect(reference, **_kwargs):
            tag = reference.removeprefix(upstream.REPOSITORY + ':')
            self.assertIn(tag, {name for recipe in self.approved.values() for name in recipe['tags']})
            return {'Digest': tags[tag]} if tag in tags else None

        def run(command, **_kwargs):
            if command[0] == 'skopeo':
                tag = command[-1].removeprefix('docker://' + upstream.REPOSITORY + ':')
                if tag == stop_before:
                    raise subprocess.CalledProcessError(1, command)
                tags[tag] = command[-2].split('@', 1)[1]

        with patch.object(publication.upstream, 'inspect', side_effect=inspect), \
                patch.object(publication.subprocess, 'run', side_effect=run) as commands:
            yield commands

    def test_missing_vm_receipt_blocks_before_registry_access(self):
        self.prepare()
        image = upstream.REPOSITORY + '@' + IMAGE
        (self.root / '.bluebuild/finite-image-ref.txt').write_text(image + '\n')
        self.accepted_candidate(image)
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), \
                patch.object(publication.desktop, 'verify', self.desktop_verifier), \
                patch.object(publication.subprocess, 'run') as run, \
                patch.object(publication.upstream, 'inspect') as inspect:
            with self.assertRaisesRegex(ValueError, 'Missing hash-bound VM security receipt'):
                publication.promote('finite', self.root)
            run.assert_not_called()
            inspect.assert_not_called()
        self.assertFalse((self.root / '.bluebuild/finite-promoted.json').exists())

    def test_promotion_uses_verified_digest_for_primary_and_aliases(self):
        self.prepare()
        image = upstream.REPOSITORY + '@' + NEW
        (self.root / '.bluebuild/finite-image-ref.txt').write_text(image + '\n')
        self.accepted_candidate(image)
        tags = {'finite-vintage': IMAGE, 'finite': IMAGE, 'latest': IMAGE}
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), self.promotion_registry(tags) as run:
            publication.promote('finite', self.root)
            self.desktop.assert_called_once()
            self.assertEqual(self.desktop.call_args.args[0], self.root / '.bluebuild')
            self.assertEqual(self.desktop.call_args.args[1]['candidate'], image)
            self.assertEqual(run.call_count, 4)
            self.assertEqual(run.call_args_list[0].args[0], ['cosign', 'verify', '--new-bundle-format=false', '--key', str(self.root / 'cosign.pub'), image])
            for call in run.call_args_list[1:]:
                self.assertIn('docker://' + image, call.args[0])
                self.assertIn('--preserve-digests', call.args[0])
            self.assertEqual(tags, {'finite-vintage': NEW, 'finite': NEW, 'latest': NEW})
            self.assertTrue((self.root / '.bluebuild/finite-promoted.json').exists())

    def test_qualified_overlap_never_overwrites_the_winning_candidate(self):
        self.prepare()
        image_ref = self.root / '.bluebuild/finite-image-ref.txt'
        first = upstream.REPOSITORY + '@' + NEW
        second = upstream.REPOSITORY + '@sha256:' + 'd' * 64
        tags = {'finite-vintage': IMAGE, 'finite': IMAGE, 'latest': IMAGE}
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), self.promotion_registry(tags) as run:
            image_ref.write_text(first)
            self.accepted_candidate(first)
            publication.promote('finite', self.root)
            (self.root / '.bluebuild/finite-promoted.json').unlink()
            image_ref.write_text(second)
            self.accepted_candidate(second)
            with self.assertRaisesRegex(ValueError, 'Public channel changed'):
                publication.promote('finite', self.root)
            self.assertEqual([call.args[0][-2] for call in run.call_args_list if call.args[0][0] == 'skopeo'],
                             ['docker://' + first] * 3)
            self.assertEqual(tags, {'finite-vintage': NEW, 'finite': NEW, 'latest': NEW})
            self.assertFalse((self.root / '.bluebuild/finite-promoted.json').exists())

    def test_retry_repairs_only_unfinished_alias_and_records_verified_readback(self):
        self.prepare()
        image = upstream.REPOSITORY + '@' + NEW
        (self.root / '.bluebuild/finite-image-ref.txt').write_text(image)
        self.accepted_candidate(image)
        tags = {'finite-vintage': IMAGE, 'finite': IMAGE, 'latest': IMAGE}
        receipt = self.root / '.bluebuild/finite-promoted.json'
        with patch.dict(os.environ, GITHUB_SHA='f' * 40):
            with self.promotion_registry(tags, stop_before='latest'):
                with self.assertRaises(subprocess.CalledProcessError):
                    publication.promote('finite', self.root)
            self.assertEqual(tags, {'finite-vintage': NEW, 'finite': NEW, 'latest': IMAGE})
            self.assertFalse(receipt.exists())
            with self.promotion_registry(tags) as run:
                publication.promote('finite', self.root)
                copies = [call.args[0][-1] for call in run.call_args_list if call.args[0][0] == 'skopeo']
                self.assertEqual(copies, ['docker://' + upstream.REPOSITORY + ':latest'])
            with self.promotion_registry(tags) as run:
                publication.promote('finite', self.root)
                self.assertEqual([call.args[0][0] for call in run.call_args_list], ['cosign'])
        self.assertEqual(tags, {'finite-vintage': NEW, 'finite': NEW, 'latest': NEW})
        self.assertEqual(json.loads(receipt.read_text())['image'], image)

    def test_alias_change_blocks_primary_mutation_and_partial_retry(self):
        self.prepare()
        image = upstream.REPOSITORY + '@' + NEW
        (self.root / '.bluebuild/finite-image-ref.txt').write_text(image)
        self.accepted_candidate(image)
        for primary in (IMAGE, NEW):
            tags = {'finite-vintage': primary, 'finite': IMAGE, 'latest': 'sha256:' + 'd' * 64}
            with self.subTest(primary=primary), patch.dict(os.environ, GITHUB_SHA='f' * 40), \
                    self.promotion_registry(tags) as run:
                with self.assertRaisesRegex(ValueError, 'public alias changed'):
                    publication.promote('finite', self.root)
                self.assertEqual([call.args[0][0] for call in run.call_args_list], ['cosign'])
                self.assertEqual(tags['finite-vintage'], primary)

    def test_receipt_without_alias_snapshot_can_finish_same_candidate(self):
        self.prepare()
        path = self.root / '.bluebuild/finite-publication.json'
        record = json.loads(path.read_text())
        del record['publishedAliases']
        path.write_text(json.dumps(record))
        image = upstream.REPOSITORY + '@' + NEW
        (self.root / '.bluebuild/finite-image-ref.txt').write_text(image)
        self.accepted_candidate(image)
        tags = {'finite-vintage': NEW, 'finite': IMAGE, 'latest': IMAGE}
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), self.promotion_registry(tags):
            publication.promote('finite', self.root)
        self.assertEqual(tags, dict.fromkeys(record['tags'], NEW))

    def test_missing_primary_does_not_allow_deletion_of_captured_predecessor(self):
        self.prepare()
        path = self.root / '.bluebuild/finite-publication.json'
        record = json.loads(path.read_text())
        record['publishedDigest'] = ''
        path.write_text(json.dumps(record))
        image = upstream.REPOSITORY + '@' + NEW
        (self.root / '.bluebuild/finite-image-ref.txt').write_text(image)
        self.accepted_candidate(image)
        tags = {'latest': IMAGE}
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), self.promotion_registry(tags) as run:
            with self.assertRaisesRegex(ValueError, 'public alias changed'):
                publication.promote('finite', self.root)
            self.assertEqual([call.args[0][0] for call in run.call_args_list], ['cosign'])
        self.assertEqual(tags, {'latest': IMAGE})

    def test_alias_can_finish_predecessor_promotion_while_candidate_builds(self):
        self.prepare()
        record_path = self.root / '.bluebuild/finite-publication.json'
        record = json.loads(record_path.read_text())
        record['publishedAliases']['latest'] = 'sha256:' + 'd' * 64
        record_path.write_text(json.dumps(record))
        image = upstream.REPOSITORY + '@' + NEW
        (self.root / '.bluebuild/finite-image-ref.txt').write_text(image)
        self.accepted_candidate(image)
        tags = {'finite-vintage': IMAGE, 'finite': IMAGE, 'latest': IMAGE}
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), self.promotion_registry(tags):
            publication.promote('finite', self.root)
        self.assertEqual(tags, {'finite-vintage': NEW, 'finite': NEW, 'latest': NEW})

    def test_main_advance_after_alias_preflight_blocks_public_writes(self):
        self.prepare()
        image = upstream.REPOSITORY + '@' + NEW
        (self.root / '.bluebuild/finite-image-ref.txt').write_text(image)
        self.accepted_candidate(image)
        tags = {'finite-vintage': IMAGE, 'finite': IMAGE, 'latest': IMAGE}
        current = {'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': 'f' * 40}}
        moved = {**current, 'object': {**current['object'], 'sha': 'e' * 40}}
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), self.promotion_registry(tags) as run, \
                patch.object(publication, 'github', side_effect=[current, moved]):
            with self.assertRaisesRegex(ValueError, 'Main changed during the public tag transaction'):
                publication.promote('finite', self.root)
            self.assertEqual([call.args[0][0] for call in run.call_args_list], ['cosign'])
        self.assertEqual(tags, {'finite-vintage': IMAGE, 'finite': IMAGE, 'latest': IMAGE})

    def test_failed_promotion_does_not_report_success(self):
        self.prepare()
        (self.root / '.bluebuild/finite-image-ref.txt').write_text(upstream.REPOSITORY + '@' + IMAGE)
        self.accepted_candidate(upstream.REPOSITORY + '@' + IMAGE)
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), patch.object(publication.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'skopeo')):
            with self.assertRaises(subprocess.CalledProcessError):
                publication.promote('finite', self.root)
        self.assertFalse((self.root / '.bluebuild/finite-promoted.json').exists())

    def test_inspection_failure_never_creates_verified_marker(self):
        self.prepare()
        (self.root / '.bluebuild/finite-build-digests.json').write_text(json.dumps({
            upstream.REPOSITORY + ':candidate-finite': IMAGE,
        }))
        bindir = self.root / 'bin'
        bindir.mkdir()
        shutil.copytree(ROOT / 'sources', self.root / 'sources')
        recipe = self.approved['finite']
        labels = {'org.opencontainers.image.base.digest': recipe['digest'], 'org.opencontainers.image.revision': 'f' * 40,
                  'io.finite.build-inputs': IDENTITY,
                  'io.finite.profile': 'finite', 'org.opencontainers.image.source': 'https://github.com/closure-labs/finite'}
        (self.root / 'image.json').write_text(json.dumps([{'Config': {'Labels': labels}}]))
        for name, script in {
            'skopeo': 'echo \'{"Digest":"' + IMAGE + '"}\'',
            'docker': 'case "$1" in pull) exit 0;; inspect) cat image.json;; run) exit "${RUNTIME_STATUS:-0}";; *) exit 1;; esac',
        }.items():
            path = bindir / name
            path.write_text('#!' + shutil.which('bash') + '\n' + script + '\n')
            path.chmod(0o755)
        env = {**os.environ, 'PATH': str(bindir) + ':' + os.environ['PATH'], 'GITHUB_SHA': 'f' * 40}
        command = ['bash', str(ROOT / 'scripts/bluebuild/inspect-built.sh'), 'finite', 'finite', 'true']
        marker = self.root / '.bluebuild/finite-image-ref.txt'
        for failure in [{'RUNTIME_STATUS': '1'}]:
            result = subprocess.run(command, cwd=self.root, env={**env, **failure}, capture_output=True)
            self.assertNotEqual(result.returncode, 0, result.stderr)
            self.assertFalse(marker.exists())
        labels['org.opencontainers.image.base.digest'] = NEW
        (self.root / 'image.json').write_text(json.dumps([{'Config': {'Labels': labels}}]))
        self.assertNotEqual(subprocess.run(command, cwd=self.root, env=env, capture_output=True).returncode, 0)
        self.assertFalse(marker.exists())
        labels['org.opencontainers.image.base.digest'] = recipe['digest']
        (self.root / 'image.json').write_text(json.dumps([{'Config': {'Labels': labels}}]))
        result = subprocess.run(command, cwd=self.root, env=env, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(marker.read_text().strip(), upstream.REPOSITORY + '@' + IMAGE)

    def test_same_base_with_stale_or_missing_payload_requires_recovery(self):
        for identity in ('v1:' + 'd' * 64, None):
            def stale(reference, **kwargs):
                image = self.published(reference, **kwargs)
                image['Labels']['io.finite.build-inputs'] = identity
                return image
            with patch.object(upstream, 'inspect', side_effect=stale):
                self.assertEqual(set(upstream.reconcile(self.root)['profiles']), set(upstream.PROFILES))

    def test_enforced_qualification_requires_exact_evidence(self):
        self.prepare()
        evidence = self.root / '.bluebuild'
        path = evidence / 'finite-publication.json'
        record = json.loads(path.read_text())
        record.update(qualify=True, qualificationMode='enforce')
        path.write_text(json.dumps(record))
        image = upstream.REPOSITORY + '@' + IMAGE
        (evidence / 'finite-image-ref.txt').write_text(image)
        accepted = {'accepted': True, 'candidate': image, 'previousDigest': IMAGE,
                    'profile': 'finite', 'revision': 'f' * 40,
                    'buildIdentity': IDENTITY, 'secureBoot': True, 'encryptedRoot': True}
        with patch.dict(os.environ, GITHUB_SHA='f' * 40, FINITE_QUALIFICATION_MODE='enforce'), patch.object(publication.subprocess, 'run') as run:
            with self.assertRaises(ValueError):
                publication.promote('finite', self.root)
            for field in accepted:
                (evidence / 'finite-acceptance.json').write_text(json.dumps({**accepted, field: None}))
                with self.assertRaises(ValueError):
                    publication.promote('finite', self.root)
            run.assert_not_called()
            (evidence / 'finite-acceptance.json').write_text(json.dumps(accepted))
            with patch.object(publication.upstream, 'inspect', return_value={'Digest': IMAGE}):
                publication.promote('finite', self.root)
            self.desktop.assert_called_once()
            self.assertEqual(self.desktop.call_args.args[0], self.root / '.bluebuild')
            self.assertEqual(self.desktop.call_args.args[1]['candidate'], image)
            self.assertEqual(run.call_count, 1)

    def test_shadow_mode_cannot_prepare_or_promote(self):
        with patch.dict(os.environ, FINITE_QUALIFICATION_MODE='shadow'):
            with self.assertRaisesRegex(ValueError, 'must be enforced'):
                self.prepare()
        self.prepare()
        evidence = self.root / '.bluebuild'
        path = evidence / 'finite-publication.json'
        record = json.loads(path.read_text())
        record.update(qualify=True, qualificationMode='shadow')
        path.write_text(json.dumps(record))
        (evidence / 'finite-image-ref.txt').write_text(upstream.REPOSITORY + '@' + IMAGE)
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), patch.object(publication.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'must be enforced'):
                publication.promote('finite', self.root)
            run.assert_not_called()

    def test_default_policy_rejects_failed_qualification(self):
        with patch.dict(os.environ, FORCE_QUALIFICATION='true'):
            self.prepare()
        evidence = self.root / '.bluebuild'
        (evidence / 'finite-image-ref.txt').write_text(upstream.REPOSITORY + '@' + IMAGE)
        (evidence / 'finite-qualification-outcome.json').write_text('{"outcome":"failure"}')
        with patch.dict(os.environ, GITHUB_SHA='f' * 40), patch.object(publication.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'lacks matching successful'):
                publication.promote('finite', self.root)
            run.assert_not_called()


class PublisherAuthentication(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        shutil.copytree(ROOT / 'sources', self.root / 'sources')
        shutil.copytree(ROOT / 'recipes', self.root / 'recipes')
        self.policy_path = self.root / 'sources/bluefin-trust.json'
        self.policy = json.loads(self.policy_path.read_text())
        self.base = 'ghcr.io/ublue-os/bluefin'

    def test_exact_digest_and_reviewed_key_are_verified(self):
        with patch.object(upstream.subprocess, 'run') as run:
            evidence = upstream.authenticate(self.base, NEW, self.root)
        run.assert_called_once_with(
            ['cosign', 'verify', '--new-bundle-format=false', '--key',
             str(self.root / 'sources/bluefin.pub'), self.base + '@' + NEW],
            check=True, stdout=subprocess.DEVNULL, timeout=150)
        self.assertEqual(evidence, {'image': self.base + '@' + NEW,
                                   'keySha256': self.policy['keySha256'], 'signatureFormat': 'legacy'})

    def test_successful_build_verification_retains_exact_publisher_receipt(self):
        verify = upstream.verify
        with patch.object(upstream, 'ROOT', self.root), patch.object(upstream, 'verify', lambda: verify(self.root)), \
                patch.object(upstream.subprocess, 'run'), patch('sys.argv', ['bluefin-upstream.py', 'verify']), \
                patch.dict(os.environ, GITHUB_SHA='f' * 40, GITHUB_OUTPUT='', GITHUB_STEP_SUMMARY=''), patch('builtins.print'):
            upstream.main()
        receipt = json.loads((self.root / '.bluebuild/upstream-verified.json').read_text())
        self.assertEqual(receipt['sourceRevision'], 'f' * 40)
        self.assertEqual(receipt['trustPolicySha256'], hashlib.sha256(self.policy_path.read_bytes()).hexdigest())
        self.assertEqual(receipt['repository'], 'closure-labs/finite')
        self.assertEqual({entry['image'] for entry in receipt['verified']},
                         {recipe['base'] + '@' + recipe['digest'] for recipe in upstream.recipes(self.root).values()})

    def test_failed_publisher_verification_cannot_emit_build_receipt(self):
        verify = upstream.verify
        with patch.object(upstream, 'ROOT', self.root), patch.object(upstream, 'verify', lambda: verify(self.root)), \
                patch.object(upstream.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'cosign')), \
                patch('sys.argv', ['bluefin-upstream.py', 'verify']), patch.dict(os.environ, GITHUB_SHA='f' * 40):
            with self.assertRaises(subprocess.CalledProcessError):
                upstream.main()
        self.assertFalse((self.root / '.bluebuild/upstream-verified.json').exists())

    def test_invalid_policy_never_invokes_verifier(self):
        for field, value in [('schema', 0), ('signatureFormat', 'unknown'),
                             ('key', '../unreviewed.pub'), ('keySha256', '0' * 64),
                             ('repositories', [self.base, 'ghcr.io/untrusted/image'])]:
            with self.subTest(field=field):
                self.policy_path.write_text(json.dumps({**self.policy, field: value}))
                with patch.object(upstream.subprocess, 'run') as run:
                    with self.assertRaises(ValueError):
                        upstream.authenticate(self.base, NEW, self.root)
                    run.assert_not_called()

    def test_replaced_key_unapproved_repository_and_mutable_tag_rejected(self):
        for base, digest in [('ghcr.io/attacker/bluefin', NEW), (self.base, 'stable')]:
            with self.subTest(base=base, digest=digest), patch.object(upstream.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    upstream.authenticate(base, digest, self.root)
                run.assert_not_called()
        (self.root / 'sources/bluefin.pub').write_text('substituted key')
        with patch.object(upstream.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'fingerprint'):
                upstream.authenticate(self.base, NEW, self.root)
            run.assert_not_called()

    def test_unsigned_wrong_signer_and_timeout_keep_all_pins(self):
        observed = {recipe['base']: NEW for recipe in upstream.recipes(self.root).values()}
        before = {p.name: p.read_bytes() for p in (self.root / 'recipes').glob('*.yml')}
        errors = [subprocess.CalledProcessError(1, 'cosign', stderr='no matching signatures'),
                  subprocess.CalledProcessError(1, 'cosign', stderr='invalid signature'),
                  subprocess.TimeoutExpired('cosign', 150)]
        for error in errors:
            with self.subTest(error=str(error)), patch.object(upstream.subprocess, 'run', side_effect=[None, error]):
                with self.assertRaises(type(error)):
                    upstream.update(self.root, observed)
            self.assertEqual(before, {p.name: p.read_bytes() for p in (self.root / 'recipes').glob('*.yml')})

    def test_only_explicit_cosign_signature_absence_is_reported_as_a_hold(self):
        for status, message, expected in (
                (10, 'Error: no signatures found\nerror during command execution: no signatures found\n',
                 upstream.MissingPublisherSignature),
                (10, 'Error: no matching signatures\n', subprocess.CalledProcessError),
                (1, 'Error: no signatures found\n', subprocess.CalledProcessError),
                (1, 'Error: failed to read signature: unauthorized\n', subprocess.CalledProcessError)):
            error = subprocess.CalledProcessError(status, 'cosign', stderr=message)
            with (self.subTest(status=status, message=message), patch.object(upstream.subprocess, 'run', side_effect=error),
                  patch('sys.stderr'), self.assertRaises(expected)):
                upstream.authenticate(self.base, NEW, self.root, detect_missing=True)

    def test_verify_checks_both_approved_foundations(self):
        with patch.object(upstream.subprocess, 'run') as run:
            evidence = upstream.verify(self.root)
        self.assertEqual(len(evidence['verified']), 2)
        self.assertEqual({call.args[0][-1] for call in run.call_args_list},
                         {recipe['base'] + '@' + recipe['digest'] for recipe in upstream.recipes(self.root).values()})

    def test_native_verification_refuses_a_recipe_digest_that_diverges(self):
        recipe_file = self.root / 'recipes/finite-native.yml'
        recipe = yaml.safe_load(recipe_file.read_text())
        recipe['image-version'] = upstream.recipe('finite-native', self.root)['channel'] + '@' + NEW
        recipe_file.write_text(yaml.safe_dump(recipe))
        with patch.object(upstream.subprocess, 'run') as run:
            self.assertEqual(len(upstream.verify(self.root)['verified']), 2)
            run.reset_mock()
            with self.assertRaisesRegex(ValueError, 'Inconsistent approved digests'):
                upstream.verify(self.root, include_native=True)
            run.assert_not_called()


class DeterministicIdentity(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for directory in ('recipes', 'files', 'sources', 'scripts', '.github', 'lib'):
            shutil.copytree(ROOT / directory, self.root / directory,
                            ignore=shutil.ignore_patterns('payload', '__pycache__', '*.pyc', '*.pyo'))
        shutil.copy2(ROOT / 'cosign.pub', self.root / 'cosign.pub')

    def identity(self, profile='finite'):
        return identity_module.identity(profile, self.root, '/nix/store/fixture.drv')

    def published(self, reference, **kwargs):
        profile = 'finite-dev' if reference.endswith((':finite-dev', ':finite-vintage-dev')) else 'finite'
        recipe = upstream.recipes(self.root)[profile]
        return {'Digest': IMAGE, 'Labels': {'org.opencontainers.image.base.digest': recipe['digest'],
                'io.finite.profile': profile, 'io.finite.build-inputs': self.identity(profile),
                'org.opencontainers.image.source': 'https://github.com/closure-labs/finite'}}

    def test_one_evaluation_preserves_both_real_profile_identities_and_recipes(self):
        before = {p: (self.root / 'recipes' / f'{p}.yml').read_bytes() for p in upstream.PROFILES}
        with patch.object(upstream.subprocess, 'check_output', return_value=PAYLOAD + '\n') as evaluate, \
                patch.object(upstream, 'inspect', side_effect=self.published):
            self.assertEqual(upstream.reconcile(self.root)['profiles'], [])
        evaluate.assert_called_once()
        self.assertEqual({p: (self.root / 'recipes' / f'{p}.yml').read_bytes() for p in upstream.PROFILES}, before)

    def test_payload_command_timeout_and_configuration_match_identity_contract(self):
        with patch.object(identity_module.subprocess, 'check_output', return_value=PAYLOAD) as baseline:
            identity_module.identity('finite', self.root)
        with patch.object(upstream.subprocess, 'check_output', return_value=PAYLOAD + '\n') as shared:
            self.assertEqual(upstream.payload_derivation(self.root), PAYLOAD)
        self.assertEqual(shared.call_args, baseline.call_args)

    def test_payload_is_refreshed_each_invocation_and_changes_both_profile_selection(self):
        with patch.object(upstream.subprocess, 'check_output', side_effect=[PAYLOAD, '/nix/store/changed.drv']) as evaluate, \
                patch.object(upstream, 'inspect', side_effect=self.published):
            self.assertEqual(upstream.reconcile(self.root)['profiles'], [])
            self.assertEqual(upstream.reconcile(self.root)['profiles'], sorted(upstream.PROFILES))
        self.assertEqual(evaluate.call_count, 2)

    def test_invalid_shared_payload_cannot_reach_registry_reads(self):
        with patch.object(upstream.subprocess, 'check_output', return_value='not-a-derivation'), \
                patch.object(upstream, 'inspect') as inspect:
            with self.assertRaisesRegex(ValueError, 'Invalid Nix payload identity'):
                upstream.reconcile(self.root)
        inspect.assert_not_called()

    def test_channel_helper_bytes_are_not_part_of_either_image_identity(self):
        before = {p: self.identity(p) for p in upstream.PROFILES}
        helper = self.root / 'scripts/ci/bluefin-upstream.py'
        helper.write_bytes(helper.read_bytes() + b'\n# Channel reconciliation only\n')
        self.assertEqual({p: self.identity(p) for p in upstream.PROFILES}, before)

    def test_timestamp_bytecode_presence_and_changed_headers_do_not_change_identity(self):
        source = self.root / 'scripts/bluebuild/publication.py'
        original = {profile: self.identity(profile) for profile in ('finite', 'finite-dev')}
        first = Path(py_compile.compile(str(source), doraise=True,
                                       invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP))
        first_bytes = first.read_bytes()
        for profile, expected in original.items():
            self.assertEqual(expected, self.identity(profile))
        os.utime(source, (source.stat().st_atime, source.stat().st_mtime + 60))
        py_compile.compile(str(source), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        self.assertNotEqual(first_bytes, first.read_bytes())
        (source.parent / 'publication.pyc').write_bytes(b'different interpreter cache')
        (source.parent / 'publication.pyo').write_bytes(b'legacy optimization cache')
        nested = source.parent / 'nested/__pycache__'
        nested.mkdir(parents=True)
        (nested / 'helper.cpython-999.pyc').write_bytes(b'other cache')
        for profile, expected in original.items():
            self.assertEqual(expected, self.identity(profile))
        first.unlink()
        for profile, expected in original.items():
            self.assertEqual(expected, self.identity(profile))

    def test_authored_helper_bytes_still_change_both_profile_identities(self):
        before = {profile: self.identity(profile) for profile in ('finite', 'finite-dev')}
        source = self.root / 'scripts/bluebuild/build.sh'
        source.write_bytes(source.read_bytes() + b'\n# Authored change\n')
        for profile, expected in before.items():
            self.assertNotEqual(expected, self.identity(profile))

    def test_authored_source_inside_cache_directory_remains_an_input(self):
        for name in ('helper.py', 'helper.sh'):
            before = self.identity()
            path = self.root / 'scripts/bluebuild/__pycache__' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# Authored source in an unusual directory\n')
            self.assertNotEqual(before, self.identity())
            before = self.identity()
            path.write_text('# Changed authored source\n')
            self.assertNotEqual(before, self.identity())

    def test_python_cache_names_in_shipped_inputs_are_not_excluded(self):
        for relative in ('files/scripts/example.pyc', 'files/system/__pycache__/example.pyc'):
            before = self.identity()
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'shipped bytes must remain an input')
            self.assertNotEqual(before, self.identity())
            before = self.identity()
            path.write_bytes(b'changed shipped bytes')
            self.assertNotEqual(before, self.identity())

    def test_upstream_kernel_preservation_helper_changes_both_active_identities(self):
        before = {profile: self.identity(profile) for profile in upstream.PROFILES}
        path = self.root / 'files/scripts/upstream-kernel.py'
        path.write_bytes(path.read_bytes() + b'\n# Authored preservation contract change\n')
        for profile, expected in before.items():
            self.assertNotEqual(expected, self.identity(profile))

    def test_new_input_schema_changes_hash_without_changing_transport_format(self):
        captured = []
        dumps = identity_module.json.dumps
        def observe(value, **kwargs):
            captured.append(value)
            return dumps(value, **kwargs)
        with patch.object(identity_module.json, 'dumps', side_effect=observe):
            current = self.identity()
        self.assertEqual(captured[0]['schema'], 5)
        self.assertRegex(current, r'^v1:[a-f0-9]{64}$')
        for schema in range(1, 5):
            previous_contract = {**captured[0], 'schema': schema}
            prior = 'v1:' + hashlib.sha256(dumps(previous_contract, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            self.assertNotEqual(current, prior)


if __name__ == '__main__':
    unittest.main()
