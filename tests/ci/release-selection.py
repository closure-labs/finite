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
        arguments = [True, 'workflow_dispatch', 'finite-vintage', '', '',
                     'closure-labs/finite', 'refs/heads/security/release-eligibility']
        selection.validate_diagnostic(*arguments)
        for index, value in ((0, 'true'), (1, 'pull_request'), (2, 'automatic'),
                             (2, 'finite-next'), (2, 'finite-dev-next'),
                             (3, '123'), (4, 'sha256:' + 'a' * 64), (5, 'fork/finite'),
                             (6, 'refs/heads/main'), (6, 'refs/tags/v1')):
            changed = arguments.copy()
            changed[index] = value
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                selection.validate_diagnostic(*changed)
        selection.validate_diagnostic(False, 'push', 'automatic', '', '', '', '')

    def test_resume_requires_explicit_main_channel_and_both_origin_identifiers(self):
        arguments = ['workflow_dispatch', 'finite-vintage', '123', 'sha256:' + 'a' * 64,
                     'closure-labs/finite', 'refs/heads/main']
        selection.validate_resume(*arguments)
        for index, value in ((0, 'push'), (1, 'automatic'), (1, 'finite-next'), (1, 'finite-dev-next'),
                             (2, ''), (2, '../123'), (3, ''), (3, 'latest'), (4, 'other/repo'),
                             (5, 'refs/heads/feature')):
            changed = arguments.copy()
            changed[index] = value
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                selection.validate_resume(*changed)
        selection.validate_resume('push', 'automatic', '', '', '', '')

    def test_each_channel_selects_only_its_profile_and_requires_checks(self):
        expected = {'finite-vintage': 'finite', 'finite-vintage-dev': 'finite-dev'}
        self.assertEqual(selection.CHANNELS, expected)
        for channel, profile in expected.items():
            with self.subTest(channel=channel):
                plan = selection.select('workflow_dispatch', channel)
                self.assertEqual(plan, {'checks': True, 'nix': False, 'profiles': [profile]})
                def unexpected_evaluation(_revision):
                    self.fail('Explicit manual scope must not require a nonexistent base revision')
                selected, evidence = payloads.refine(plan, 'workflow_dispatch', {}, 'a' * 40,
                                                     evaluator=unexpected_evaluation)
                self.assertEqual(selected, [profile])
                self.assertIsNone(evidence)

    def test_profile_names_cannot_dispatch_builds_or_recovery(self):
        main = {'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/main'}
        branch = {**main, 'GITHUB_REF': 'refs/heads/qualification/foundation'}
        for alias in ('finite', 'finite-dev', 'finite-native', 'finite-native-dev'):
            for options in (main, {**main, 'RESUME_RUN': '42', 'RESUME_DIGEST': 'sha256:' + 'a' * 64},
                            {**branch, 'FORCE_QUALIFY': 'true'}, {**branch, 'DIAGNOSTIC_SECURITY': 'true'}):
                with self.subTest(target=alias, options=options):
                    result, output, summary = self.invoke(**options, RELEASE_TARGET=alias)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('Release selection failed:', result.stderr)
                    self.assertEqual((output, summary), ('', ''))

    def test_manual_branch_vm_requires_an_explicit_unpublished_channel(self):
        env = {'FORCE_QUALIFY': 'true', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
               'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/qualification/foundation'}
        for target, profile in selection.CHANNELS.items():
            for diagnostic in ('false', 'true'):
                result, output, _ = self.invoke(**env, RELEASE_TARGET=target, DIAGNOSTIC_SECURITY=diagnostic)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'profiles=["{profile}"]', output)
        for target in ('checks-only', 'finite-vintage-pair', 'automatic', 'finite-native'):
            result, output, _ = self.invoke(**env, RELEASE_TARGET=target)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output, '')
        for change in ({'GITHUB_REF': 'refs/tags/validation'}, {'GITHUB_REPOSITORY': 'fork/finite'}):
            result, output, _ = self.invoke(**{**env, **change}, RELEASE_TARGET='finite-vintage')
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output, '')

    def test_default_keeps_nonmanual_impact_and_dispatches_only_source_checks(self):
        for event in ('push', 'pull_request', 'merge_group', 'schedule', 'pull_request_review'):
            self.assertIsNone(selection.select(event, 'checks-only'))
        for options in ({}, {'RELEASE_TARGET': 'checks-only'}):
            result, output, summary = self.invoke(**options)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('No images selected', summary)
            self.assertEqual(dict(line.split('=', 1) for line in output.splitlines()), {
                'selected': 'true', 'checks': 'true', 'nix': 'false', 'profiles': '[]',
            })
        for change in ({'RELEASE_TARGET': 'automatic'}, {'RECONCILE': 'true'}, {'FORCE_QUALIFY': 'true'},
                       {'DIAGNOSTIC_SECURITY': 'true'},
                       {'RESUME_RUN': '42', 'RESUME_DIGEST': 'sha256:' + 'b' * 64},
                       {'PREPARE_RUN': '42'}, {'PROPOSAL_HASH': 'a' * 64}):
            with self.subTest(change=change):
                result, output, _ = self.invoke(GITHUB_REF='refs/heads/main',
                                                 GITHUB_REPOSITORY='closure-labs/finite', **change)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, '')

    def test_main_rejects_all_new_vintage_builds_before_selection(self):
        trusted = {'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/main'}
        for target in (*selection.CHANNELS, 'finite-vintage-pair'):
            for options in ({}, {'FORCE_QUALIFY': 'true'}, {'RESUME_RUN': '19'},
                            {'RESUME_DIGEST': 'sha256:' + 'a' * 64}, {'GITHUB_REF': 'refs/tags/v1'}):
                with self.subTest(target=target, options=options):
                    result, output, summary = self.invoke(RELEASE_TARGET=target, **(trusted | options))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual((output, summary), ('', ''))
        with self.assertRaises(ValueError):
            selection.select('workflow_dispatch', 'finite-vintage-pair')

    def test_nonmanual_events_cannot_narrow_required_checks(self):
        for event in ('push', 'pull_request', 'merge_group', 'schedule', 'unknown'):
            for channel in selection.CHANNELS:
                with self.subTest(event=event, channel=channel), self.assertRaises(ValueError):
                    selection.select(event, channel)

    def test_invalid_scope_fails_closed(self):
        for target in ('finite-next', 'finite-dev-next', '', 'all', 'latest', 'bluefin-generic', '../finite', 'finite\nchecks=false', None, []):
            with self.subTest(target=target), self.assertRaises(ValueError):
                selection.select('workflow_dispatch', target)

    def test_retired_drift_input_cannot_turn_into_a_pair_build_or_release(self):
        target = 'finite-vintage-pair'
        trusted = {'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/main',
                   'RELEASE_TARGET': target}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'event.json'
            path.write_text(json.dumps({'inputs': {'target': target}}))
            result, output, _ = self.invoke(**trusted, GITHUB_EVENT_PATH=str(path), PROPOSAL_HASH='a' * 64)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('profiles=[]', output)
            self.assertIn('proposal=' + 'a' * 64, output)
            for value in ('19', '19/2', '', None):
                path.write_text(json.dumps({'inputs': {'target': target, 'prepare_run': value}}))
                result, output, summary = self.invoke(**trusted, GITHUB_EVENT_PATH=str(path), PROPOSAL_HASH='a' * 64)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('preparation is retired', result.stderr)
                self.assertEqual((output, summary), ('', ''))
            for value in ('true', True, 'false', None):
                path.write_text(json.dumps({'inputs': {'target': target, 'reconcile': value}}))
                for options in ({}, {'PREPARE_RUN': '19'}, {'PROPOSAL_HASH': 'a' * 64}):
                    with self.subTest(value=value, options=options):
                        result, output, summary = self.invoke(**trusted, GITHUB_EVENT_PATH=str(path), **options)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn('retired reconcile', result.stderr)
                        self.assertEqual((output, summary), ('', ''))
        result, output, summary = self.invoke(**trusted, RECONCILE='true')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((output, summary), ('', ''))

    def needs(self, channel, publish):
        plan = selection.select('workflow_dispatch', channel)
        profile = plan['profiles'][0]
        return {
            'impact': {'result': 'success', 'outputs': {key: json.dumps(value) for key, value in plan.items()}},
            'docs': {'result': 'success'},
            'repository-secrets': {'result': 'skipped'},
            'checks': {'result': 'success', 'outputs': {'images': 'true',
                       'matrix': json.dumps({'include': [{'profile': profile, 'channel': impact.PROFILES[profile]}]})}},
            'payload': {'result': 'skipped' if publish else 'success'},
            'images': {'result': 'skipped' if publish else 'success'},
            'publish': {'result': 'success' if publish else 'skipped'},
        }

    def test_target_cannot_skip_checks_or_failed_publication(self):
        for channel in selection.CHANNELS:
            for publish in (False, True):
                needs = self.needs(channel, publish)
                self.assertEqual(gate.failures(needs, publish, 'workflow_dispatch', publish), [])
                for job in ('docs', 'checks', 'publish' if publish else 'images'):
                    for status in ('failure', 'cancelled', 'skipped'):
                        bad = copy.deepcopy(needs)
                        bad[job]['result'] = status
                        with self.subTest(channel=channel, publish=publish, job=job, status=status):
                            self.assertTrue(gate.failures(bad, publish, 'workflow_dispatch', publish))
                missing = copy.deepcopy(needs)
                missing['checks']['outputs'] = {'images': 'false', 'matrix': '{"include":[]}'}
                self.assertTrue(gate.failures(missing, publish, 'workflow_dispatch', publish))

    def invoke(self, **environment):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'output'
            summary = Path(directory) / 'summary'
            result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/ci/release-selection.py')],
                                    env={**os.environ, 'GITHUB_EVENT_NAME': 'workflow_dispatch',
                                         'GITHUB_EVENT_PATH': '',
                                         'GITHUB_OUTPUT': str(output), 'GITHUB_STEP_SUMMARY': str(summary),
                                         **environment}, capture_output=True, text=True)
            return result, output.read_text() if output.exists() else '', summary.read_text() if summary.exists() else ''

    def test_command_outputs_are_compatible_with_github_and_payload_selection(self):
        for channel, profile in selection.CHANNELS.items():
            result, output, summary = self.invoke(RELEASE_TARGET=channel, GITHUB_REF='refs/heads/validation')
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
                            {'RELEASE_TARGET': 'finite-vintage', 'RECONCILE': 'true'},
                            {'RELEASE_TARGET': 'finite-vintage', 'RESUME_RUN': '123'},
                            {'RELEASE_TARGET': 'finite-vintage', 'GITHUB_EVENT_NAME': 'merge_group'}):
            result, output, summary = self.invoke(**environment)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Release selection failed:', result.stderr)
            self.assertEqual((output, summary), ('', ''))

    def test_only_explicit_vintage_channels_can_resume_exact_candidates(self):
        trusted = {'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/main',
                   'RESUME_RUN': '42', 'RESUME_DIGEST': 'sha256:' + 'a' * 64}
        for target, profile in selection.CHANNELS.items():
            result, output, _ = self.invoke(**trusted, RELEASE_TARGET=target)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f'profiles=["{profile}"]', output)
            self.assertIn('checks=true', output)
        for target in ('finite-native', 'finite-native-dev', 'finite-vintage-pair', 'checks-only'):
            result, output, _ = self.invoke(**trusted, RELEASE_TARGET=target)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output, '')

    def test_recovery_selects_only_the_approved_release_stage(self):
        trusted = {'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_REF': 'refs/heads/main',
                   'RELEASE_TARGET': 'finite-vintage-pair'}
        for options in ({'PROPOSAL_HASH': 'a' * 64},
                        {'PROPOSAL_HASH': 'a' * 64, 'PACKET_REF': 'ghcr.io/closure-labs/finite-decisions@sha256:' + 'b' * 64}):
            with self.subTest(options=options):
                result, output, _ = self.invoke(**trusted, **options)
                self.assertEqual(result.returncode, 0, result.stderr)
                values = dict(line.split('=', 1) for line in output.splitlines())
                self.assertEqual(values['selected'], 'true')
                self.assertEqual(values['checks'], 'false')
                self.assertEqual(values['profiles'], '[]')
                self.assertEqual(values.get('proposal'), options.get('PROPOSAL_HASH'))
                needs = {job: {'result': 'skipped'} for job in ('checks', 'payload', 'images', 'publish', 'repository-secrets')}
                needs.update(impact={'result': 'success', 'outputs': values}, docs={'result': 'success'})
                self.assertEqual(gate.failures(needs, True, 'workflow_dispatch'), [])
                needs['docs']['result'] = 'failure'
                self.assertTrue(gate.failures(needs, True, 'workflow_dispatch'))
        for extra in ({'PACKET_REF': 'only-a-packet'}, {'PROPOSAL_HASH': 'bad'}, {'PROPOSAL_HASH': 'A' * 64},
                      {'PROPOSAL_HASH': 'a' * 64, 'RELEASE_TARGET': 'finite-vintage-dev'},
                      {'PROPOSAL_HASH': 'a' * 64, 'GITHUB_REPOSITORY': 'fork/finite'},
                      {'PROPOSAL_HASH': 'a' * 64, 'GITHUB_REF': 'refs/heads/other'},
                      {'PREPARE_RUN': '19'}, {'PREPARE_RUN': '19/2'},
                      {'PREPARE_RUN': '19/0'}, {'PREPARE_RUN': '19', 'PROPOSAL_HASH': 'a' * 64},
                      {'PREPARE_RUN': '19', 'RELEASE_TARGET': 'finite-vintage'}, {'PREPARE_RUN': '19', 'FORCE_QUALIFY': 'true'},
                      {'PREPARE_RUN': '19', 'GITHUB_REF': 'refs/heads/feature'}):
            with self.subTest(extra=extra):
                result, output, _ = self.invoke(**(trusted | extra))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, '')

    def test_release_decision_push_always_runs_normal_source_selection(self):
        before, after, proposal = '1' * 40, '2' * 40, '3' * 64
        decision = f'automation/decisions/releases/{proposal}.json'
        with tempfile.TemporaryDirectory() as directory:
            event = Path(directory) / 'event.json'
            env = {'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/heads/main', 'GITHUB_SHA': after,
                   'GITHUB_REPOSITORY': 'closure-labs/finite', 'GITHUB_EVENT_PATH': str(event)}
            for paths in ([decision], [decision, 'recipes/finite.yml']):
                event.write_text(json.dumps({'before': before, 'after': after, 'commits': [{'added': paths}]}))
                result, output, summary = self.invoke(**env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((output, summary), ('selected=false\n', ''))

    def test_explicit_release_inputs_cannot_override_a_non_dispatch_event(self):
        for event in ('push', 'schedule', 'pull_request', 'merge_group'):
            for request in ({'PROPOSAL_HASH': 'a' * 64}, {'PREPARE_RUN': '19'}):
                with self.subTest(event=event, request=request):
                    result, output, summary = self.invoke(GITHUB_EVENT_NAME=event, GITHUB_REF='refs/heads/main',
                                                          GITHUB_REPOSITORY='closure-labs/finite',
                                                          RELEASE_TARGET='finite-vintage-pair', **request)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual((output, summary), ('', ''))


if __name__ == '__main__':
    unittest.main()
