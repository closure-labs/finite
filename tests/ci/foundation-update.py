"""Offline regressions for CI-qualified, transactional Foundation proposals."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
spec = importlib.util.spec_from_file_location('foundation_update', ROOT / 'scripts/ci/update-foundation.py')
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)
REV = 'a' * 40
OLD = 'b' * 40
LINE_HEAD = 'c' * 40
HASH = 'sha256-' + 'A' * 43 + '='
LOCKED = {'type': 'github', 'owner': 'closure-labs', 'repo': 'foundation',
          'rev': REV, 'narHash': HASH, 'lastModified': 100}
METADATA = {'schema': 1, 'compatibility': 1, 'version': '0.5.1', 'rev': REV, 'narHash': HASH}
RUN = {'id': 42, 'run_number': 10, 'run_attempt': 2, 'workflow_id': 7,
       'path': updater.WORKFLOW, 'head_sha': REV, 'head_branch': 'main', 'event': 'push',
       'repository': {'full_name': updater.REPOSITORY},
       'head_repository': {'full_name': updater.REPOSITORY},
       'status': 'completed', 'conclusion': 'success'}
GATE = {'name': 'CI gate', 'head_sha': REV, 'status': 'completed', 'conclusion': 'success'}
TAG = 'v0.6.0'
LINE = 'release-0.6'
RELEASE = {'id': 81, 'tag_name': TAG, 'draft': False, 'prerelease': False,
           'immutable': True, 'published_at': '2026-12-05T12:00:00Z', 'html_url': updater.release_url(TAG)}
SELECTION = {'tag': TAG, 'rev': REV, 'id': RELEASE['id'], 'url': RELEASE['html_url']}


class Qualification(unittest.TestCase):
    def check(self, run=None, gates=None, runs=None, tag=None):
        inventory = [RUN] if runs is None else runs
        workflow = updater.RELEASE_WORKFLOW if tag else updater.WORKFLOW
        responses = [{'id': 7, 'path': workflow, 'state': 'active'},
                     {'total_count': len(inventory), 'workflow_runs': inventory},
                     run or RUN,
                     {'total_count': len(gates if gates is not None else [GATE]),
                      'jobs': gates if gates is not None else [GATE]}, run or RUN]
        with patch.object(updater, 'api', side_effect=responses) as api:
            result = updater.qualification(REV, tag=tag)
            return result, api

    def test_public_transport_requires_explicit_opt_in(self):
        for value, expected in [('', False), ('true', False), ('1', True)]:
            with self.subTest(value=value), patch.dict(os.environ, {'FINITE_FOUNDATION_PUBLIC_API': value}), \
                    patch.object(updater, 'get_json', return_value={}) as get:
                updater.api('git/ref/heads/main')
            get.assert_called_once_with('repos/closure-labs/foundation/git/ref/heads/main', missing=False, public=expected)

    def test_exact_push_success_and_attempt_specific_gate(self):
        result, api = self.check()
        self.assertEqual(result['runId'], 42)
        self.assertEqual(result['runAttempt'], 2)
        self.assertIn('attempts/2/jobs', api.call_args_list[-2].args[0])

    def test_no_canonical_run_waits_without_fetching_jobs(self):
        result, api = self.check(runs=[])
        self.assertIsNone(result)
        self.assertEqual(api.call_count, 2)
        self.assertIn('head_sha=' + REV, api.call_args.args[0])

    def test_pending_or_failed_latest_run_never_falls_back(self):
        for status, conclusion in [('queued', None), ('in_progress', None), ('completed', 'failure'), ('completed', 'cancelled')]:
            with self.subTest(status=status, conclusion=conclusion):
                result, api = self.check(run={**RUN, 'status': status, 'conclusion': conclusion},
                                         runs=[{**RUN, 'id': 1, 'run_number': 1}, RUN])
                self.assertIsNone(result)
                self.assertEqual(api.call_args.args[0], 'actions/runs/42')

    def test_reject_wrong_origin_revision_event_workflow_attempt(self):
        for key, value in [('path', '.github/workflows/other.yml'), ('workflow_id', 8),
                           ('head_sha', OLD), ('head_branch', 'feature'), ('event', 'pull_request'),
                           ('repository', {'full_name': 'attacker/foundation'}),
                           ('head_repository', {'full_name': 'attacker/foundation'}), ('run_attempt', True)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(run={**RUN, key: value})

    def test_reject_missing_skipped_wrong_or_duplicate_gate(self):
        for gates in [[], [GATE, GATE], [{**GATE, 'conclusion': 'skipped'}], [{**GATE, 'head_sha': OLD}]]:
            with self.subTest(gates=gates), self.assertRaises(ValueError):
                self.check(gates=gates)

    def test_rerun_during_jobs_read_is_not_qualified(self):
        responses = [{'id': 7, 'path': updater.WORKFLOW, 'state': 'active'},
                     {'total_count': 1, 'workflow_runs': [RUN]}, RUN,
                     {'total_count': 1, 'jobs': [GATE]},
                     {**RUN, 'run_attempt': 3, 'status': 'queued', 'conclusion': None}]
        with patch.object(updater, 'api', side_effect=responses):
            self.assertIsNone(updater.qualification(REV))

    def test_incomplete_inventory_fails_closed(self):
        with patch.object(updater, 'api', side_effect=[{'id': 7, 'path': updater.WORKFLOW, 'state': 'active'},
                                                     {'total_count': 101, 'workflow_runs': [RUN]}]), self.assertRaises(ValueError):
            updater.qualification(REV)

    def test_release_requires_exact_tag_push_and_nested_full_gate(self):
        release_run = {**RUN, 'path': updater.RELEASE_WORKFLOW, 'head_branch': TAG}
        release_gate = {**GATE, 'name': 'Release validation / CI gate'}
        result, api = self.check(run=release_run, gates=[release_gate], tag=TAG)
        self.assertEqual(result['workflow'], updater.RELEASE_WORKFLOW)
        self.assertEqual(api.call_args_list[1].args[0],
                         f'actions/workflows/7/runs?branch={TAG}&event=push&head_sha={REV}&per_page=100')
        for invalid in ({**release_run, 'event': 'workflow_dispatch'}, {**release_run, 'head_branch': 'main'}):
            with self.subTest(run=invalid), self.assertRaisesRegex(ValueError, 'canonical push'):
                self.check(run=invalid, gates=[release_gate], tag=TAG)
        with self.assertRaisesRegex(ValueError, 'CI gate did not qualify'):
            self.check(run=release_run, gates=[GATE], tag=TAG)

    def test_release_ref_can_be_lightweight_or_annotated(self):
        ref = {'ref': f'refs/tags/{TAG}', 'object': {'type': 'commit', 'sha': REV}}
        with patch.object(updater, 'api', side_effect=[RELEASE, ref]) as api:
            self.assertEqual(updater.release_selection(TAG), SELECTION)
            self.assertEqual([c.args[0] for c in api.call_args_list], [f'releases/tags/{TAG}', f'git/ref/tags/{TAG}'])
        annotated_ref = {**ref, 'object': {'type': 'tag', 'sha': OLD}}
        annotated = {'tag': TAG, 'sha': OLD, 'object': ref['object']}
        with patch.object(updater, 'api', side_effect=[RELEASE, annotated_ref, annotated]) as api:
            self.assertEqual(updater.release_selection(TAG), SELECTION)
            self.assertEqual(api.call_args.args[0], f'git/tags/{OLD}')
        with patch.object(updater, 'api', side_effect=[RELEASE, annotated_ref, {**annotated, 'tag': 'wrong'}]), \
                self.assertRaisesRegex(ValueError, 'annotated tag'):
            updater.release_selection(TAG)

    def test_unpublished_prerelease_or_mutable_release_is_rejected_before_resolving_tag(self):
        for change in [{'draft': True}, {'prerelease': True}, {'immutable': False}, {'published_at': None},
                       {'tag_name': 'v0.5.1'}, {'id': True}, {'html_url': 'https://example.com'}]:
            with self.subTest(change=change), patch.object(updater, 'api', return_value={**RELEASE, **change}) as api, \
                    self.assertRaisesRegex(ValueError, 'published immutable stable release'):
                updater.release_selection(TAG)
            api.assert_called_once()

    def test_discovery_skips_unpublished_immutable_pending_and_unstable_tags(self):
        for release in (None, {**RELEASE, 'draft': True}, {**RELEASE, 'prerelease': True}, {**RELEASE, 'immutable': False}):
            with self.subTest(release=release), patch.object(updater, 'api', return_value=release) as api:
                self.assertIsNone(updater.release_selection(TAG, discover=True))
                api.assert_called_once_with(f'releases/tags/{TAG}', missing=True)


class ReleaseLine(unittest.TestCase):
    def test_discovery_ranks_numeric_versions_on_the_line_and_uses_published_tags(self):
        tags = [{'ref': f'refs/tags/{tag}'} for tag in ('v0.6.2', 'v0.6.10', 'v0.6.11', 'v0.7.0', 'v0.6.12-rc1')]
        published = {**SELECTION, 'tag': 'v0.6.10'}
        branch = {'ref': f'refs/heads/{LINE}', 'object': {'type': 'commit', 'sha': LINE_HEAD}}
        comparison = {'status': 'ahead', 'base_commit': {'sha': REV}, 'merge_base_commit': {'sha': REV}}
        with (patch.object(updater, 'api', side_effect=[branch, tags, comparison]) as api,
              patch.object(updater, 'release_selection', side_effect=[None, published]) as release):
            self.assertEqual(updater.tracked_release(LINE, METADATA), published)
        self.assertEqual([args.args[0] for args in release.call_args_list], ['v0.6.11', 'v0.6.10'])
        self.assertEqual([args.args[0] for args in api.call_args_list],
                         [f'git/ref/heads/{LINE}', 'git/matching-refs/tags/v0.6.', f'compare/{REV}...{LINE_HEAD}'])

    def test_older_line_does_not_override_a_newer_explicit_selection(self):
        current = {**METADATA, 'version': '0.7.0', 'releaseTag': 'v0.7.0'}
        with (patch.object(updater, 'branch_revision', return_value=LINE_HEAD),
              patch.object(updater, 'api', return_value=[{'ref': 'refs/tags/v0.6.11'}]),
              patch.object(updater, 'release_selection') as release):
            self.assertIsNone(updater.tracked_release(LINE, current))
        release.assert_not_called()

    def test_highest_published_tag_outside_the_line_fails_closed(self):
        with (patch.object(updater, 'branch_revision', return_value=LINE_HEAD),
              patch.object(updater, 'api', side_effect=[[{'ref': 'refs/tags/v0.6.0'}], {'status': 'diverged'}]),
              patch.object(updater, 'release_selection', return_value=SELECTION),
              self.assertRaisesRegex(ValueError, 'release is not on release-0.6')):
            updater.tracked_release(LINE, METADATA)


class Transaction(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'sources').mkdir()
        (self.root / '.tack').mkdir()
        (self.root / updater.PINS).write_text(f'# Select through the updater.\n[inputs.foundation]\nurl = "{updater.MAIN}"\n')
        (self.root / 'flake.nix').write_text('{ inputs = {}; }\n')
        (self.root / 'flake.lock').write_text('{"version": 7}\n')
        self.lock = {'$declared': {'foundation': updater.MAIN, 'other': 'github:example/other'},
                     'foundation': {**LOCKED, 'rev': OLD}, 'other': {'rev': 'c' * 40}}
        (self.root / updater.LOCK).write_text(json.dumps(self.lock))
        (self.root / updater.RECEIPT).write_text(json.dumps({**METADATA, 'rev': OLD}))
        (self.root / updater.TRACK).write_text('main\n')
        self.before = {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.evidence = {'workflow': updater.WORKFLOW, 'runId': 42, 'runAttempt': 2, 'url': 'https://github.com/closure-labs/foundation/actions/runs/42'}

    def track_line(self):
        path = self.root / updater.TRACK
        path.write_text(LINE + '\n')
        self.before[path] = path.read_bytes()

    def execute(self, metadata=None, main=REV, evidence=None, comparison=None, pin=None, check=False,
                during_resolution=None):
        comparison = comparison or {'status': 'ahead', 'base_commit': {'sha': OLD},
                                    'merge_base_commit': {'sha': OLD}}

        def capture(command):
            self.assertEqual(command[:-1], ['nix', 'eval', '--extra-experimental-features', 'fetch-tree',
                                            '--json', '--expr'])
            self.assertIn('builtins.fetchTree', command[-1])
            self.assertIn(f'rev = "{REV}"', command[-1])
            self.assertNotIn('getFlake', command[-1])
            if during_resolution:
                during_resolution()
            return json.dumps({'metadata': METADATA if metadata is None else metadata,
                               'pin': {key: LOCKED[key] for key in ('rev', 'narHash', 'lastModified')}
                               if pin is None else pin})

        with patch.object(updater, 'api', return_value=comparison), \
                patch.object(updater, 'capture', side_effect=capture), \
                patch.object(updater, 'main_revision', return_value=main), \
                patch.object(updater, 'qualification', return_value=evidence or self.evidence):
            return updater.update(self.root, REV, self.evidence, check=check)

    def assert_unchanged(self):
        for path, before in self.before.items():
            self.assertEqual(path.read_bytes(), before, str(path))

    def release_proposal(self, *, selection=SELECTION, source=None, evidence=None, comparison=None, check=False,
                         track=None, branch_rev=REV):
        evidence = evidence or {**self.evidence, 'workflow': updater.RELEASE_WORKFLOW}
        comparison = comparison or {'status': 'ahead', 'base_commit': {'sha': OLD}, 'merge_base_commit': {'sha': OLD}}
        with patch.object(updater, 'exact_source', return_value=(LOCKED, source or {**METADATA, 'version': TAG[1:]})), \
                patch.object(updater, 'api', return_value=comparison), \
                patch.object(updater, 'release_selection', return_value=selection), \
                patch.object(updater, 'branch_revision', return_value=branch_rev), \
                patch.object(updater, 'qualification', return_value=evidence), \
                patch.object(updater, 'main_revision') as main:
            result = updater.update(self.root, REV, evidence, check=check, release=SELECTION, track=track)
            main.assert_not_called()
            return result

    def test_same_version_new_revision_with_provenance(self):
        self.execute()
        lock = json.loads((self.root / updater.LOCK).read_text())
        self.assertEqual(lock, {**self.lock, 'foundation': LOCKED})
        metadata = json.loads((self.root / updater.RECEIPT).read_text())
        self.assertEqual(metadata['version'], '0.5.1')
        self.assertEqual(metadata['rev'], REV)
        self.assertEqual(metadata['narHash'], HASH)
        self.assertEqual(metadata['upstreamCI'], self.evidence)
        for path in ('flake.nix', 'flake.lock', updater.PINS):
            self.assertEqual((self.root / path).read_bytes(), self.before[self.root / path])

    def test_source_metadata_identity_can_only_come_from_the_exact_tree(self):
        result = self.execute(metadata={**METADATA, 'rev': OLD, 'narHash': 'claimed'})
        self.assertEqual((result['rev'], result['narHash']), (REV, HASH))

    def test_check_reports_candidate_without_changing_files(self):
        self.assertEqual(self.execute(check=True)['rev'], REV)
        self.assert_unchanged()

    def test_malformed_or_mismatched_exact_source_never_mutates(self):
        pin = {key: LOCKED[key] for key in ('rev', 'narHash', 'lastModified')}
        for delta in [{'rev': OLD}, {'narHash': None}, {'narHash': 'wrong'}, {'lastModified': True},
                      {'lastModified': 0}, {'repo': 'other'}, {'unexpected': True}]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                self.execute(pin={**pin, **delta})
            self.assert_unchanged()

    def test_mismatched_lock_or_manifest_requires_review(self):
        lock = {**self.lock, '$declared': {'foundation': updater.MAIN.replace('/main', '/other')}}
        (self.root / updater.LOCK).write_text(json.dumps(lock))
        with self.assertRaisesRegex(ValueError, 'lock differs'):
            self.execute()
        self.assertEqual(json.loads((self.root / updater.LOCK).read_text()), lock)
        (self.root / updater.PINS).write_text(f'[inputs.foundation]\nurl = "{updater.MAIN}"\nflake = false\n')
        with self.assertRaisesRegex(ValueError, 'Foundation flake pin'):
            self.execute()

    def test_unsupported_or_inconsistent_metadata_no_mutation(self):
        for delta in [{'schema': 2}, {'version': '0.5.0'}, {'compatibility': True},
                      {'version': 'injected\nchanged=true'}]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                self.execute(metadata={**METADATA, **delta})
            self.assert_unchanged()

    def test_main_advancement_or_rerun_no_mutation(self):
        for kwargs in [{'main': OLD}, {'evidence': {**self.evidence, 'runAttempt': 3}}]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.execute(**kwargs)
            self.assert_unchanged()

    def test_nonforward_history_is_rejected(self):
        for comparison in [{'status': 'behind'}, {'status': 'diverged'},
                           {'status': 'ahead', 'base_commit': {'sha': OLD}, 'merge_base_commit': {'sha': REV}}]:
            with self.subTest(comparison=comparison), self.assertRaises(ValueError):
                self.execute(comparison=comparison)
            self.assert_unchanged()

    def test_user_edit_during_source_resolution_is_preserved(self):
        changed = self.root / updater.PINS
        content = self.before[changed] + b'\n# local change\n'
        with self.assertRaisesRegex(ValueError, 'changed while preparing'):
            self.execute(during_resolution=lambda: changed.write_bytes(content))
        self.before[changed] = content
        self.assert_unchanged()

    def test_failed_ci_receipt_write_restores_the_lock(self):
        replace = updater.replace

        def fail_receipt(path, content):
            if path == self.root / updater.RECEIPT:
                raise OSError('receipt write failed')
            replace(path, content)

        with patch.object(updater, 'replace', side_effect=fail_receipt), self.assertRaises(OSError):
            self.execute()
        self.assert_unchanged()
        self.assertEqual({p for p in self.root.rglob('*') if p.is_file()}, set(self.before))

    def test_cli_check_and_github_output_contract(self):
        github_output = self.root / 'github-output'
        with patch.dict(os.environ, {'FINITE_SOURCE_ROOT': str(self.root)}), \
                patch.object(updater, 'main_revision', return_value=REV), \
                patch.object(updater, 'qualification', return_value=self.evidence), \
                patch.object(updater, 'update', return_value=METADATA) as update:
            with redirect_stdout(StringIO()) as displayed:
                updater.main(['--check'])
            self.assertIn('changed=false\n', displayed.getvalue())
            self.assertIn('status=update-available\n', displayed.getvalue())
            update.assert_called_once_with(self.root, REV, self.evidence, check=True)

            updater.main([str(github_output)])
            self.assertEqual(github_output.read_text(),
                             f'changed=true\nrelease=0.5.1\nrevision={REV}\nstatus=qualified-main\n')
            update.assert_called_with(self.root, REV, self.evidence, check=False)

    def test_release_proposal_keeps_exact_tack_declaration_pin_and_evidence(self):
        self.assertEqual(self.release_proposal(check=True)['releaseTag'], TAG)
        self.assert_unchanged()
        metadata = self.release_proposal()
        url = updater.REFERENCE + TAG
        self.assertEqual((self.root / updater.PINS).read_bytes(),
                         self.before[self.root / updater.PINS].replace(updater.MAIN.encode(), url.encode()))
        _, lock, receipt = updater.snapshot(self.root)
        self.assertEqual(lock, {**self.lock, '$declared': {**self.lock['$declared'], 'foundation': url}, 'foundation': LOCKED})
        self.assertEqual(receipt, {**metadata, 'upstreamCI': {**self.evidence, 'workflow': updater.RELEASE_WORKFLOW}})
        self.assertEqual(receipt['upstreamRelease'], {'id': RELEASE['id'], 'url': RELEASE['html_url']})
        self.assertEqual((self.root / 'flake.lock').read_bytes(), self.before[self.root / 'flake.lock'])

    def test_release_version_ancestry_and_live_revalidation_guards(self):
        for options in [{'source': METADATA}, {'source': {**METADATA, 'version': '0.5.0'}},
                        {'comparison': {'status': 'behind'}}, {'comparison': {'status': 'diverged'}},
                        {'selection': {**SELECTION, 'rev': OLD}}, {'selection': {**SELECTION, 'id': 82}}]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.release_proposal(**options)
            self.assert_unchanged()

    def test_tracked_release_rechecks_branch_and_policy_before_any_write(self):
        self.track_line()
        with self.assertRaisesRegex(ValueError, 'release is not on release-0.6'):
            self.release_proposal(track=LINE, branch_rev=None)
        self.assert_unchanged()
        with self.assertRaisesRegex(ValueError, 'policy changed'):
            self.release_proposal(track='release-0.7')
        self.assert_unchanged()
        self.assertEqual(self.release_proposal(track=LINE, check=True)['releaseTag'], TAG)
        self.assert_unchanged()

    def test_release_receipt_write_failure_restores_manifest_and_lock(self):
        replace = updater.replace

        def fail_receipt(path, content):
            if path == self.root / updater.RECEIPT:
                raise OSError('receipt write failed')
            replace(path, content)

        with patch.object(updater, 'replace', side_effect=fail_receipt), self.assertRaises(OSError):
            self.release_proposal()
        self.assert_unchanged()

    def test_release_selection_stays_selected_without_explicit_version(self):
        self.release_proposal()
        with (patch.dict(os.environ, {'FINITE_SOURCE_ROOT': str(self.root)}),
              patch.object(updater, 'release_selection') as release,
              patch.object(updater, 'main_revision') as main,
              redirect_stdout(StringIO()) as output):
            updater.main([])
        self.assertEqual(output.getvalue(), f'changed=false\nrelease=0.6.0\nrevision={REV}\nstatus=current\n')
        release.assert_not_called()
        main.assert_not_called()

    def test_missing_tracked_branch_retains_legacy_pin_without_trying_main(self):
        self.track_line()
        with (patch.dict(os.environ, {'FINITE_SOURCE_ROOT': str(self.root)}),
              patch.object(updater, 'api', return_value=None) as api,
              redirect_stdout(StringIO()) as output):
            updater.main([])
        api.assert_called_once_with(f'git/ref/heads/{LINE}', missing=True)
        self.assertIn('status=waiting-for-release\n', output.getvalue())
        self.assert_unchanged()

    def test_tracked_release_distinguishes_pending_ci_from_qualified_proposal(self):
        self.track_line()
        evidence = {**self.evidence, 'workflow': updater.RELEASE_WORKFLOW}
        with (patch.dict(os.environ, {'FINITE_SOURCE_ROOT': str(self.root)}),
              patch.object(updater, 'tracked_release', return_value=SELECTION),
              patch.object(updater, 'qualification', side_effect=[None, evidence]),
              patch.object(updater, 'update', return_value={**METADATA, 'version': TAG[1:]}) as update):
            with redirect_stdout(StringIO()) as output:
                updater.main([])
            self.assertIn('status=waiting-for-release-ci\n', output.getvalue())
            update.assert_not_called()
            with redirect_stdout(StringIO()) as output:
                updater.main([])
            self.assertIn('status=qualified-release-line\n', output.getvalue())
            update.assert_called_once_with(self.root, REV, evidence, check=False, release=SELECTION, track=LINE)

    def test_cli_release_uses_qualified_exact_version_and_rejects_malformed_tag(self):
        (self.root / updater.TRACK).write_text('release-0.7\n')
        evidence = {**self.evidence, 'workflow': updater.RELEASE_WORKFLOW}
        with (patch.dict(os.environ, {'FINITE_SOURCE_ROOT': str(self.root)}),
              patch.object(updater, 'release_selection', return_value=SELECTION) as selection,
              patch.object(updater, 'tracked_release') as tracked,
              patch.object(updater, 'qualification', return_value=evidence) as qualify,
              patch.object(updater, 'update', return_value={**METADATA, 'version': TAG[1:]}) as update):
            for bad in ['main', 'latest', 'v0.6.0-rc1', '0.6.0', 'v00.6.0', '../v0.6.0']:
                with self.subTest(tag=bad), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    updater.main(['--version', bad])
            selection.assert_not_called()
            with redirect_stdout(StringIO()) as output:
                updater.main(['--version', TAG])
            selection.assert_called_once_with(TAG)
            tracked.assert_not_called()
            qualify.assert_called_once_with(REV, tag=TAG)
            update.assert_called_once_with(self.root, REV, evidence, check=False, release=SELECTION, track=None)
            self.assertIn('status=qualified-release\n', output.getvalue())


if __name__ == '__main__':
    unittest.main()
