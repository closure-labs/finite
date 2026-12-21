#!/usr/bin/env python3
"""Exercise manual channel selection through payload selection and the CI gate."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import gate
import impact
import payloads

spec = importlib.util.spec_from_file_location('release_selection', ROOT / 'scripts/ci/release-selection.py')
selection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selection)


class ReleaseSelection(unittest.TestCase):
    def test_diagnostic_is_explicit_single_channel_and_cannot_publish_or_resume(self):
        arguments = [True, 'workflow_dispatch', 'finite', False, '', '',
                     'closure-labs/finite', 'refs/heads/security/release-eligibility']
        selection.validate_diagnostic(*arguments)
        for index, value in ((0, 'true'), (1, 'pull_request'), (2, 'automatic'),
                             (2, 'finite-next'), (2, 'finite-dev-next'), (3, True),
                             (4, '123'), (5, 'sha256:' + 'a' * 64), (6, 'fork/finite'),
                             (7, 'refs/heads/main'), (7, 'refs/tags/v1')):
            changed = arguments.copy()
            changed[index] = value
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                selection.validate_diagnostic(*changed)
        selection.validate_diagnostic(False, 'push', 'automatic', False, '', '', '', '')

    def test_resume_requires_explicit_main_channel_and_both_origin_identifiers(self):
        arguments = ['workflow_dispatch', 'finite', False, '123', 'sha256:' + 'a' * 64,
                     'closure-labs/finite', 'refs/heads/main']
        selection.validate_resume(*arguments)
        for index, value in ((0, 'push'), (1, 'automatic'), (1, 'finite-next'), (1, 'finite-dev-next'),
                             (2, True), (3, ''), (3, '../123'),
                             (4, ''), (4, 'latest'), (5, 'other/repo'), (6, 'refs/heads/feature')):
            changed = arguments.copy()
            changed[index] = value
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                selection.validate_resume(*changed)
        selection.validate_resume('push', 'automatic', False, '', '', '', '')

    def test_each_channel_selects_only_its_profile_and_requires_checks(self):
        expected = {'finite': 'finite', 'finite-vintage': 'finite',
                    'finite-dev': 'finite-dev', 'finite-vintage-dev': 'finite-dev'}
        for channel, profile in expected.items():
            with self.subTest(channel=channel):
                plan = selection.select('workflow_dispatch', channel, False)
                self.assertEqual(plan, {'checks': True, 'nix': False, 'profiles': [profile]})
                def unexpected_evaluation(_revision):
                    self.fail('Explicit manual scope must not require a nonexistent base revision')
                selected, evidence = payloads.refine(plan, 'workflow_dispatch', {}, 'a' * 40,
                                                     evaluator=unexpected_evaluation)
                self.assertEqual(selected, [profile])
                self.assertIsNone(evidence)

    def test_manual_branch_vm_requires_an_explicit_unpublished_channel(self):
        env = {'FORCE_QUALIFY': 'true', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
               'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/qualification/foundation'}
        for target, profile in selection.CHANNELS.items():
            result, output, _ = self.invoke(**env, RELEASE_TARGET=target)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f'profiles=["{profile}"]', output)
        for target in ('automatic', 'finite-native'):
            result, output, _ = self.invoke(**env, RELEASE_TARGET=target)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output, '')
        for change in ({'GITHUB_REF': 'refs/tags/validation'}, {'GITHUB_REPOSITORY': 'fork/finite'}):
            result, output, _ = self.invoke(**{**env, **change}, RELEASE_TARGET='finite')
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output, '')

    def test_default_keeps_nonmanual_impact_and_dispatches_only_source_checks(self):
        for event in ('push', 'pull_request', 'merge_group', 'schedule', 'pull_request_review'):
            self.assertIsNone(selection.select(event, 'checks-only', False))
        for options in ({}, {'RELEASE_TARGET': 'checks-only'}):
            result, output, summary = self.invoke(**options)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('No images selected', summary)
            self.assertEqual(dict(line.split('=', 1) for line in output.splitlines()), {
                'selected': 'true', 'checks': 'true', 'nix': 'false', 'profiles': '[]', 'native_profiles': '[]',
            })
        for change in ({'RELEASE_TARGET': 'automatic'}, {'RECONCILE': 'true'}, {'FORCE_QUALIFY': 'true'},
                       {'DECISION_REQUEST': 'a' * 64}, {'DIAGNOSTIC_SECURITY': 'true'},
                       {'GNOME_WAYLAND': 'true'}, {'RECOVERY_REVISION': 'a' * 40},
                       {'RESUME_RUN': '42', 'RESUME_DIGEST': 'sha256:' + 'b' * 64},
                       {'PREPARE_RUN': '42'}, {'PROPOSAL_HASH': 'a' * 64}):
            with self.subTest(change=change):
                result, output, _ = self.invoke(GITHUB_REF='refs/heads/main',
                                                 GITHUB_REPOSITORY='closure-labs/finite', **change)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, '')

    def test_explicit_vintage_pair_and_reconciliation_require_main(self):
        trusted = {'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/main',
                   'RELEASE_TARGET': 'finite-vintage-pair'}
        result, output, _ = self.invoke(**trusted)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('profiles=["finite","finite-dev"]', output)
        self.assertNotIn('native_profiles', output)
        result, output, _ = self.invoke(**trusted, RECONCILE='true')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output, 'selected=false\n')
        for change in ({'GITHUB_REF': 'refs/heads/feature'}, {'GITHUB_REPOSITORY': 'fork/finite'},
                       {'GITHUB_EVENT_NAME': 'push'}, {'DECISION_REQUEST': 'a' * 64}):
            result, output, _ = self.invoke(**(trusted | change))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output, '')

    def test_gnome_qualification_stays_on_an_unpublished_finite_dev_dispatch(self):
        allowed = {'FORCE_QUALIFY': 'true', 'GNOME_WAYLAND': 'true',
                   'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REPOSITORY': 'closure-labs/finite',
                   'GITHUB_REF': 'refs/heads/qualification/foundation', 'RELEASE_TARGET': 'finite-dev'}
        result, output, _ = self.invoke(**allowed)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('profiles=["finite-dev"]', output)
        for key, value in (('GITHUB_REF', 'refs/heads/main'), ('GITHUB_REF', 'refs/tags/v1'),
                           ('GITHUB_EVENT_NAME', 'pull_request'), ('GITHUB_REPOSITORY', 'fork/finite'),
                           ('FORCE_QUALIFY', 'false'), ('RELEASE_TARGET', 'finite')):
            with self.subTest(key=key, value=value):
                result, output, _ = self.invoke(**{**allowed, key: value})
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, '')

    def test_nonmanual_events_cannot_narrow_required_checks(self):
        for event in ('push', 'pull_request', 'merge_group', 'schedule', 'unknown'):
            for channel in selection.CHANNELS:
                with self.subTest(event=event, channel=channel), self.assertRaises(ValueError):
                    selection.select(event, channel, False)

    def test_invalid_scope_and_conflicting_reconciliation_fail_closed(self):
        for target in ('finite-next', 'finite-dev-next', '', 'all', 'latest', 'bluefin-generic', '../finite', 'finite\nchecks=false', None, []):
            with self.subTest(target=target), self.assertRaises(ValueError):
                selection.select('workflow_dispatch', target, False)
        for channel in selection.CHANNELS:
            with self.subTest(channel=channel), self.assertRaises(ValueError):
                selection.select('workflow_dispatch', channel, True)
        for value in ('false', 0, None):
            with self.subTest(reconcile=value), self.assertRaises(ValueError):
                selection.select('workflow_dispatch', 'finite', value)

    def needs(self, channel, publish):
        plan = selection.select('workflow_dispatch', channel, False)
        profile = plan['profiles'][0]
        return {
            'impact': {'result': 'success', 'outputs': {key: json.dumps(value) for key, value in plan.items()}},
            'docs': {'result': 'success'},
            'repository-secrets': {'result': 'skipped'},
            'checks': {'result': 'success', 'outputs': {'images': 'true',
                       'matrix': json.dumps({'include': [{'profile': profile, 'channel': impact.PROFILES[profile]}]})}},
            'payload': {'result': 'success'},
            'images': {'result': 'skipped' if publish else 'success'},
            'publish': {'result': 'success' if publish else 'skipped'},
        }

    def test_target_cannot_skip_checks_or_failed_publication(self):
        for channel in selection.CHANNELS:
            for publish in (False, True):
                needs = self.needs(channel, publish)
                self.assertEqual(gate.failures(needs, publish, 'workflow_dispatch'), [])
                for job in ('docs', 'checks', 'publish' if publish else 'images'):
                    for status in ('failure', 'cancelled', 'skipped'):
                        bad = copy.deepcopy(needs)
                        bad[job]['result'] = status
                        with self.subTest(channel=channel, publish=publish, job=job, status=status):
                            self.assertTrue(gate.failures(bad, publish, 'workflow_dispatch'))
                missing = copy.deepcopy(needs)
                missing['checks']['outputs'] = {'images': 'false', 'matrix': '{"include":[]}'}
                self.assertTrue(gate.failures(missing, publish, 'workflow_dispatch'))

    def invoke(self, **environment):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'output'
            summary = Path(directory) / 'summary'
            result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/ci/release-selection.py')],
                                    env={**os.environ, 'GITHUB_EVENT_NAME': 'workflow_dispatch',
                                         'RECONCILE': 'false',
                                         'GITHUB_OUTPUT': str(output), 'GITHUB_STEP_SUMMARY': str(summary),
                                         **environment}, capture_output=True, text=True)
            return result, output.read_text() if output.exists() else '', summary.read_text() if summary.exists() else ''

    def test_command_outputs_are_compatible_with_github_and_payload_selection(self):
        for channel, profile in selection.CHANNELS.items():
            result, output, summary = self.invoke(RELEASE_TARGET=channel)
            self.assertEqual(result.returncode, 0, result.stderr)
            values = dict(line.split('=', 1) for line in output.splitlines())
            self.assertEqual(values.pop('selected'), 'true')
            plan = {key: json.loads(value) for key, value in values.items()}
            self.assertEqual(payloads.refine(plan, 'workflow_dispatch', {}, 'a' * 40)[0], [profile])
            self.assertIn(channel, summary)
        result, output, summary = self.invoke(GITHUB_EVENT_NAME='push')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output, 'selected=false\n')
        self.assertEqual(summary, '')

    def test_command_rejection_emits_no_partial_selection(self):
        for environment in ({'RELEASE_TARGET': 'latest'}, {'RECONCILE': 'yes'},
                            {'RELEASE_TARGET': 'finite', 'RECONCILE': 'true'},
                            {'RELEASE_TARGET': 'finite', 'RESUME_RUN': '123'},
                            {'RELEASE_TARGET': 'finite', 'GITHUB_EVENT_NAME': 'merge_group'}):
            result, output, summary = self.invoke(**environment)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Release selection failed:', result.stderr)
            self.assertEqual((output, summary), ('', ''))

    def test_channel_recovery_is_bound_to_main_and_automatic_profiles(self):
        trusted = {'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/main',
                   'GITHUB_SHA': 'a' * 40, 'RECOVERY_REVISION': 'a' * 40}
        for target in ('finite', 'finite-dev', 'finite-native-dev'):
            with self.subTest(target=target):
                result, output, _ = self.invoke(**trusted, RELEASE_TARGET=target)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'=["{target}"]\n', output)
        for change in ({'RELEASE_TARGET': 'finite-native'}, {'RELEASE_TARGET': 'automatic'},
                       {'GITHUB_SHA': 'b' * 40}, {'RECOVERY_REVISION': 'invalid'},
                       {'GITHUB_REF': 'refs/heads/next'}, {'GITHUB_REPOSITORY': 'fork/finite'},
                       {'GITHUB_EVENT_NAME': 'push'}, {'RECONCILE': 'true'}, {'DECISION_REQUEST': 'd' * 64},
                       {'RESUME_RUN': '123', 'RESUME_DIGEST': 'sha256:' + 'a' * 64}):
            with self.subTest(change=change):
                result, output, summary = self.invoke(**(trusted | {'RELEASE_TARGET': 'finite-native-dev'} | change))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((output, summary), ('', ''))

    def test_recovery_selects_only_the_approved_release_stage(self):
        trusted = {'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/main',
                   'RELEASE_TARGET': 'finite-vintage-pair'}
        for options in ({'PROPOSAL_HASH': 'a' * 64}, {'PREPARE_RUN': '19'}, {'PREPARE_RUN': '19/2'}):
            with self.subTest(options=options):
                result, output, _ = self.invoke(**trusted, **options)
                self.assertEqual(result.returncode, 0, result.stderr)
                values = dict(line.split('=', 1) for line in output.splitlines())
                self.assertEqual(values['publication_only'], 'true')
                self.assertEqual(values['checks'], 'false')
                self.assertEqual(values['profiles'], '[]')
                self.assertEqual(values.get('proposal'), options.get('PROPOSAL_HASH'))
        for extra in ({'PACKET_REF': 'only-a-packet'}, {'PROPOSAL_HASH': 'bad'},
                      {'PREPARE_RUN': '19/0'}, {'PREPARE_RUN': '19', 'PROPOSAL_HASH': 'a' * 64},
                      {'PREPARE_RUN': '19', 'RELEASE_TARGET': 'finite'}, {'PREPARE_RUN': '19', 'FORCE_QUALIFY': 'true'},
                      {'PREPARE_RUN': '19', 'GITHUB_REF': 'refs/heads/feature'}):
            with self.subTest(extra=extra):
                result, output, _ = self.invoke(**(trusted | extra))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, '')

    def test_manual_native_targets_select_only_the_requested_product(self):
        for channel in ('finite-native', 'finite-native-dev'):
            with self.subTest(channel=channel):
                result, output, _ = self.invoke(RELEASE_TARGET=channel, GITHUB_REF='refs/heads/main',
                                                GITHUB_REPOSITORY='closure-labs/finite')
                self.assertEqual(result.returncode, 0, result.stderr)
                values = dict(line.split('=', 1) for line in output.splitlines())
                self.assertEqual(json.loads(values['native_profiles']), [channel])
                self.assertEqual(json.loads(values['profiles']), [])
                self.assertEqual(values['checks'], 'true')
                for repo, ref in (('fork/finite', 'refs/heads/main'), ('closure-labs/finite', 'refs/heads/wip')):
                    result, output, _ = self.invoke(RELEASE_TARGET=channel, GITHUB_REF=ref, GITHUB_REPOSITORY=repo)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(output, '')

    def test_push_only_routes_a_new_release_manifest_at_its_exact_head(self):
        before, after, proposal = '1' * 40, '2' * 40, '3' * 64
        path = f'automation/decisions/releases/{proposal}.json'.encode()
        with tempfile.TemporaryDirectory() as directory:
            event = Path(directory) / 'event.json'
            event.write_text(json.dumps({'before': before, 'after': after}))
            env = {'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': after,
                   'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_EVENT_PATH': str(event)}
            for diff, expected in ((b'A\0' + path + b'\0', (proposal, True)),
                                   (b'A\0' + path + b'\0M\0recipes/finite.yml\0', (proposal, False)),
                                   (b'M\0' + path + b'\0', ('', False)), (b'M\0docs/boot.md\0', ('', False))):
                with self.subTest(diff=diff), patch.object(selection.subprocess, 'check_output', return_value=diff) as git:
                    self.assertEqual(selection.release_route(env), expected)
                    git.assert_called_once_with(['git', 'diff', '--name-status', '--no-renames', '-z', before, after, '--'])
            with patch.object(selection.subprocess, 'check_output', return_value=b'A\0' + path + b'\0A\0' +
                              path.replace(b'3', b'4') + b'\0'), self.assertRaises(ValueError):
                selection.release_route(env)
            with self.assertRaises(ValueError):
                selection.release_route(env | {'GITHUB_SHA': before})
            with patch.object(selection.subprocess, 'check_output') as git:
                self.assertEqual(selection.release_route(env | {'GITHUB_REPOSITORY': 'fork/finite'}), ('', False))
                git.assert_not_called()


if __name__ == '__main__':
    unittest.main()
