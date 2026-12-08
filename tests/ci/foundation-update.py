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
    def check(self, run=None, gates=None, runs=None, tag=None, branch='main'):
        inventory = [RUN] if runs is None else runs
        workflow = updater.RELEASE_WORKFLOW if tag else updater.WORKFLOW
        responses = [{'id': 7, 'path': workflow, 'state': 'active'},
                     {'total_count': len(inventory), 'workflow_runs': inventory},
                     run or RUN,
                     {'total_count': len(gates if gates is not None else [GATE]),
                      'jobs': gates if gates is not None else [GATE]}, run or RUN]
        with patch.object(updater, 'api', side_effect=responses) as api:
            result = updater.qualification(REV, tag=tag, branch=branch)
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

    def test_maintenance_branch_requires_its_own_exact_push(self):
        run = {**RUN, 'head_branch': LINE}
        result, api = self.check(run=run, branch=LINE)
        self.assertEqual(result['runId'], run['id'])
        self.assertEqual(api.call_args_list[1].args[0],
                         f'actions/workflows/7/runs?branch={LINE}&event=push&head_sha={REV}&per_page=100')
        for invalid in (RUN, {**run, 'head_branch': 'release-0.7'}, {**run, 'event': 'workflow_dispatch'}):
            with self.subTest(run=invalid), self.assertRaisesRegex(ValueError, 'canonical push'):
                self.check(run=invalid, branch=LINE)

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

class ReleaseLine(unittest.TestCase):
    def test_resolves_only_the_named_branch_commit(self):
        branch = {'ref': f'refs/heads/{LINE}', 'object': {'type': 'commit', 'sha': LINE_HEAD}}
        with patch.object(updater, 'api', return_value=branch) as api:
            self.assertEqual(updater.branch_revision(LINE, missing=True), LINE_HEAD)
        api.assert_called_once_with(f'git/ref/heads/{LINE}', missing=True)
        for invalid in ({**branch, 'ref': 'refs/heads/main'},
                        {**branch, 'object': {'type': 'tag', 'sha': LINE_HEAD}},
                        {**branch, 'object': {'type': 'commit', 'sha': LINE_HEAD[:7]}}):
            with self.subTest(branch=invalid), patch.object(updater, 'api', return_value=invalid), \
                    self.assertRaisesRegex(ValueError, 'Unexpected Foundation branch ref'):
                updater.branch_revision(LINE)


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
                during_resolution=None, branch='main', live_refs=None):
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
                patch.object(updater, 'branch_revision', return_value=main, side_effect=live_refs), \
                patch.object(updater, 'qualification', return_value=evidence or self.evidence):
            return updater.update(self.root, REV, self.evidence, check=check, branch=branch)

    def assert_unchanged(self):
        for path, before in self.before.items():
            self.assertEqual(path.read_bytes(), before, str(path))

    def release_proposal(self, *, selection=SELECTION, source=None, evidence=None, comparison=None, check=False):
        evidence = evidence or {**self.evidence, 'workflow': updater.RELEASE_WORKFLOW}
        comparison = comparison or {'status': 'ahead', 'base_commit': {'sha': OLD}, 'merge_base_commit': {'sha': OLD}}
        with patch.object(updater, 'exact_source', return_value=(LOCKED, source or {**METADATA, 'version': TAG[1:]})), \
                patch.object(updater, 'api', return_value=comparison), \
                patch.object(updater, 'release_selection', return_value=selection), \
                patch.object(updater, 'qualification', return_value=evidence), \
                patch.object(updater, 'branch_revision') as branch:
            result = updater.update(self.root, REV, evidence, check=check, release=SELECTION)
            branch.assert_not_called()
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
                patch.object(updater, 'branch_revision', return_value=REV), \
                patch.object(updater, 'qualification', return_value=self.evidence), \
                patch.object(updater, 'update', return_value=METADATA) as update:
            with redirect_stdout(StringIO()) as displayed:
                updater.main(['--check'])
            self.assertIn('changed=false\n', displayed.getvalue())
            self.assertIn('status=update-available\n', displayed.getvalue())
            update.assert_called_once_with(self.root, REV, self.evidence, check=True, branch='main')

            updater.main([str(github_output)])
            self.assertEqual(github_output.read_text(),
                             f'changed=true\nrelease=0.5.1\nrevision={REV}\nstatus=qualified-main\n')
            update.assert_called_with(self.root, REV, self.evidence, check=False, branch='main')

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

    def test_tracked_branch_pin_declares_branch_and_records_push_evidence(self):
        self.track_line()
        source = {**METADATA, 'version': '0.6.0'}
        self.assertEqual(self.execute(metadata=source, branch=LINE, check=True)['upstreamBranch'], LINE)
        self.assert_unchanged()
        metadata = self.execute(metadata=source, branch=LINE)
        url = updater.REFERENCE + LINE
        _, lock, receipt = updater.snapshot(self.root)
        self.assertEqual(lock, {**self.lock, '$declared': {**self.lock['$declared'], 'foundation': url}, 'foundation': LOCKED})
        self.assertEqual(receipt, {**metadata, 'upstreamCI': self.evidence})
        self.assertEqual(receipt['upstreamBranch'], LINE)
        self.assertNotIn('releaseTag', receipt)
        self.assertEqual((self.root / updater.PINS).read_bytes(),
                         self.before[self.root / updater.PINS].replace(updater.MAIN.encode(), url.encode()))

    def test_tracked_branch_rechecks_tip_attempt_version_and_config_before_writing(self):
        self.track_line()
        source = {**METADATA, 'version': '0.6.0'}
        options = (
            ({'branch': 'release-0.7'}, 'policy changed'),
            ({'live_refs': [REV, LINE_HEAD]}, 'qualification changed'),
            ({'main': LINE_HEAD}, 'qualification changed'),
            ({'evidence': {**self.evidence, 'runAttempt': 3}}, 'qualification changed'),
            ({'metadata': {**source, 'version': '0.7.0'}}, 'does not match'),
            ({'metadata': {**source, 'releaseTag': TAG}}, 'updater-owned provenance'),
        )
        for overrides, message in options:
            args = {'metadata': source, 'branch': LINE, **overrides}
            with self.subTest(options=overrides), self.assertRaisesRegex(ValueError, message):
                self.execute(**args)
            self.assert_unchanged()

    def test_branch_receipt_rejects_mixed_tag_wrong_series_or_tag_ci(self):
        self.track_line()
        self.execute(metadata={**METADATA, 'version': '0.6.0'}, branch=LINE)
        receipt_path = self.root / updater.RECEIPT
        receipt = json.loads(receipt_path.read_text())
        for change in ({'releaseTag': TAG}, {'upstreamRelease': {}}, {'upstreamBranch': 'release-0.7'},
                       {'upstreamCI': {**self.evidence, 'workflow': updater.RELEASE_WORKFLOW}}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'Foundation .* receipt'):
                receipt_path.write_text(json.dumps({**receipt, **change}))
                updater.snapshot(self.root)

    def test_branch_ref_update_rolls_back_when_receipt_write_fails(self):
        self.track_line()
        replace = updater.replace

        def fail_receipt(path, content):
            if path == self.root / updater.RECEIPT:
                raise OSError('receipt write failed')
            replace(path, content)

        with patch.object(updater, 'replace', side_effect=fail_receipt), self.assertRaises(OSError):
            self.execute(metadata={**METADATA, 'version': '0.6.0'}, branch=LINE)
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
              patch.object(updater, 'branch_revision') as branch,
              redirect_stdout(StringIO()) as output):
            updater.main([])
        self.assertEqual(output.getvalue(), f'changed=false\nrelease=0.6.0\nrevision={REV}\nstatus=current\n')
        release.assert_not_called()
        branch.assert_not_called()

    def test_missing_tracked_branch_retains_legacy_pin_without_trying_main(self):
        self.track_line()
        with (patch.dict(os.environ, {'FINITE_SOURCE_ROOT': str(self.root)}),
              patch.object(updater, 'api', return_value=None) as api,
              redirect_stdout(StringIO()) as output):
            updater.main([])
        api.assert_called_once_with(f'git/ref/heads/{LINE}', missing=True)
        self.assertIn('status=waiting-for-release-branch\n', output.getvalue())
        self.assert_unchanged()

    def test_tracked_branch_distinguishes_pending_ci_from_qualified_proposal_without_tags(self):
        self.track_line()
        with (patch.dict(os.environ, {'FINITE_SOURCE_ROOT': str(self.root)}),
              patch.object(updater, 'branch_revision', return_value=REV) as branch,
              patch.object(updater, 'release_selection') as release,
              patch.object(updater, 'qualification', side_effect=[None, self.evidence]) as qualification,
              patch.object(updater, 'update', return_value={**METADATA, 'version': TAG[1:]}) as update):
            with redirect_stdout(StringIO()) as output:
                updater.main([])
            self.assertIn('status=waiting-for-release-branch-ci\n', output.getvalue())
            update.assert_not_called()
            with redirect_stdout(StringIO()) as output:
                updater.main([])
            self.assertIn('status=qualified-release-branch\n', output.getvalue())
            update.assert_called_once_with(self.root, REV, self.evidence, check=False, branch=LINE)
        release.assert_not_called()
        self.assertEqual(branch.call_count, 2)
        branch.assert_called_with(LINE, missing=True)
        qualification.assert_called_with(REV, branch=LINE)

    def test_cli_release_uses_qualified_exact_version_and_rejects_malformed_tag(self):
        (self.root / updater.TRACK).write_text('release-0.7\n')
        evidence = {**self.evidence, 'workflow': updater.RELEASE_WORKFLOW}
        with (patch.dict(os.environ, {'FINITE_SOURCE_ROOT': str(self.root)}),
              patch.object(updater, 'release_selection', return_value=SELECTION) as selection,
              patch.object(updater, 'branch_revision') as branch,
              patch.object(updater, 'qualification', return_value=evidence) as qualify,
              patch.object(updater, 'update', return_value={**METADATA, 'version': TAG[1:]}) as update):
            for bad in ['main', 'latest', 'v0.6.0-rc1', '0.6.0', 'v00.6.0', '../v0.6.0']:
                with self.subTest(tag=bad), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    updater.main(['--version', bad])
            selection.assert_not_called()
            with redirect_stdout(StringIO()) as output:
                updater.main(['--version', TAG])
            selection.assert_called_once_with(TAG)
            branch.assert_not_called()
            qualify.assert_called_once_with(REV, tag=TAG)
            update.assert_called_once_with(self.root, REV, evidence, check=False, release=SELECTION)
            self.assertIn('status=qualified-release\n', output.getvalue())


if __name__ == '__main__':
    unittest.main()
