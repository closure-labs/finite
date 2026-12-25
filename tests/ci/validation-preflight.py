#!/usr/bin/env python3
"""Early validation and App authority share exact changed-tree semantics."""
from base64 import b64encode
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_preflight as qualification
import dakota_ready as drafts
import dakota_release_candidate as candidate
import governed_tree as tree
spec = importlib.util.spec_from_file_location('preflight', ROOT / 'scripts/ci/validation-preflight.py')
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)
HEAD, TARGET = 'a' * 40, 'b' * 40
REPO = 'closure-labs/finite'


class Preflight(unittest.TestCase):
    def setUp(self):
        self.pull = {'number': 7, 'state': 'open', 'head': {'sha': HEAD, 'ref': 'maintenance'},
                     'base': {'ref': 'main', 'repo': {'full_name': REPO}, 'sha': 'e' * 40}, 'changed_files': 1}
        self.files = [{'filename': 'scripts/ci/example.py', 'status': 'modified'}]
        self.reviewed = [{'path': self.files[0]['filename'], 'type': 'blob', 'mode': '100644', 'sha': 'c' * 40}]
        self.target = deepcopy(self.reviewed)
        self.env = {'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_REPOSITORY': REPO, 'GITHUB_SHA': TARGET}
        self.env['FINITE_REVIEW_BOT_LOGIN'] = 'cl-decider[bot]'
        self.event = {'number': 7, 'pull_request': {'head': {'sha': HEAD}}}
        self.reads, self.move = 0, False
        self.tree_reads = 0

    def api(self, endpoint):
        if endpoint.endswith('/pulls/7'):
            self.reads += 1
            value = deepcopy(self.pull)
            if self.move and self.reads > 1:
                value['head']['sha'] = 'd' * 40
            return value
        if '/files?' in endpoint:
            return self.files
        if '/git/ref/' in endpoint:
            return {'object': {'sha': TARGET}}
        if '/git/trees/' in endpoint:
            self.tree_reads += 1
            return {'truncated': False, 'tree': self.reviewed if HEAD in endpoint else self.target}
        raise AssertionError(endpoint)

    def check(self):
        return preflight.inspect(self.event, self.env, self.api)

    def test_equal_tree_passes_without_granting_authority(self):
        self.assertFalse(self.check()['authorizesPublication'])

    def test_pr_file_inventory_reads_exact_pages_up_to_github_limit(self):
        for count in (1, 99, 100, 101, 1000, 3000):
            calls = []

            def page(endpoint):
                calls.append(endpoint)
                self.assertEqual(endpoint, f'pr/files?per_page=100&page={len(calls)}')
                start = 100 * (len(calls) - 1)
                return [dict(filename=f'docs/{i}', status='added') for i in range(start, min(start + 100, count))]

            with self.subTest(count=count):
                files, paths = tree.file_inventory(page, 'pr', count)
                self.assertEqual(len(calls), (count + 99) // 100)
                self.assertEqual(len(files), count)
                self.assertEqual(len(paths), count)

    def test_incomplete_pages_and_unprovable_counts_stop_before_comparison(self):
        for count in (0, 3001, True, None):
            with self.subTest(count=count), self.assertRaises(ValueError):
                tree.file_inventory(lambda _: self.fail('unexpected API request'), 'pr', count)
        for page in (None, [], {}, self.files, self.files * 101):
            with self.subTest(page=type(page)), self.assertRaisesRegex(ValueError, 'Incomplete PR'):
                tree.file_inventory(lambda _: page, 'pr', 101)

    def test_duplicate_filename_across_pages_cannot_fill_an_inventory_gap(self):
        page = [{'filename': f'docs/{i}.md', 'status': 'modified'} for i in range(100)]
        self.pull['changed_files'] = 101

        def api(endpoint):
            if '/files?' in endpoint:
                return page if endpoint.endswith('page=1') else [page[0]]
            return self.api(endpoint)

        with self.assertRaises(ValueError):
            preflight.inspect(self.event, self.env, api)
        self.assertEqual(self.tree_reads, 0)

    def test_changed_paths_rejects_invalid_entries_and_rename_sources(self):
        moved = {'filename': 'docs/moved.md', 'status': 'renamed'}
        for path in ('', '/file', 'a//b', 'a/', '../file', 'a/./b', 'a/../b', 'a\0b', None, 1):
            for row in ({'filename': path, 'status': 'added'}, {**moved, 'previous_filename': path}):
                with self.subTest(row=row), self.assertRaises(ValueError):
                    tree.changed_paths([row], 1)
        for row in (None, {}, moved, {**moved, 'previous_filename': moved['filename']},
                    {**moved, 'status': 'unknown'}, {**moved, 'status': []}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                tree.changed_paths([row], 1)

    def test_rename_swap_keeps_both_sides_of_each_move(self):
        a, b = 'scripts/dakota/qualify.sh', 'docs/moved.md'
        files = [{'filename': new, 'status': 'renamed', 'previous_filename': old}
                 for old, new in ((a, b), (b, a))]
        self.assertEqual(tree.changed_paths(files, 2), {a, b})
        duplicate = dict(files[0], filename='docs/another.md')
        with self.assertRaises(ValueError):
            tree.changed_paths([*files, duplicate], 3)
        duplicate['status'] = 'copied'
        self.assertEqual(tree.changed_paths([*files, duplicate], 3), {a, b, 'docs/another.md'})

    def test_changed_file_count_is_rechecked_after_comparison(self):
        for count in (None, True, 2):
            self.reads = 0

            def api(endpoint):
                result = self.api(endpoint)
                if endpoint.endswith('/pulls/7') and self.reads > 1:
                    result['changed_files'] = count
                return result

            with self.subTest(count=count), self.assertRaisesRegex(ValueError, 'changed during'):
                preflight.inspect(self.event, self.env, api)

    def test_unsupported_bot_governed_update_stops_before_tree_or_image_work(self):
        for author in ('dependabot[bot]', 'other[bot]'):
            self.pull['user'] = {'type': 'Bot', 'login': author}
            with self.subTest(author=author), self.assertRaisesRegex(ValueError, 'unsupported bot.*Adopt'):
                self.check()
        self.assertEqual(self.tree_reads, 0)
        self.env['GITHUB_EVENT_NAME'] = 'merge_group'
        self.event = {'merge_group': {'head_sha': TARGET, 'base_ref': 'refs/heads/main',
                      'head_ref': 'refs/heads/gh-readonly-queue/main/pr-7-abcdef0'}}
        with self.assertRaisesRegex(ValueError, 'unsupported bot'):
            self.check()

    def test_non_governed_bot_changes_and_configured_app_grant_no_authority(self):
        self.pull['user'] = {'type': 'Bot', 'login': 'cl-decider[bot]'}
        self.assertFalse(self.check()['authorizesPublication'])
        self.pull['user']['login'] = 'dependabot[bot]'
        self.files = [{'filename': 'docs/example.md', 'status': 'modified'}]
        self.assertFalse(self.check()['authorizesPublication'])

    def test_gnome_guest_rename_checks_the_old_path_in_the_queue(self):
        path = 'files/dakota/apparmor/foundation-dakota-apparmor-verify'
        self.files = [{'filename': 'docs/moved.md', 'previous_filename': path, 'status': 'renamed'}]
        self.reviewed = []
        self.target[0]['path'] = path
        self.env['GITHUB_EVENT_NAME'] = 'merge_group'
        self.event = {'merge_group': {'head_sha': TARGET, 'base_ref': 'refs/heads/main',
                      'head_ref': 'refs/heads/gh-readonly-queue/main/pr-7-abcdef0'}}
        with self.assertRaisesRegex(ValueError, 'differs from approved'):
            self.check()
        self.target = []
        self.assertFalse(self.check()['authorizesPublication'])

    def test_missing_public_bot_setting_defers_to_authoritative_app_check(self):
        self.pull['user'] = {'type': 'Bot', 'login': 'dependabot[bot]'}
        for value in ('', 'malformed', 'app[bot]\ninjected'):
            self.env['FINITE_REVIEW_BOT_LOGIN'] = value
            self.assertFalse(self.check()['authorizesPublication'])

    def test_renaming_governed_content_into_docs_still_rejects_unsupported_bot(self):
        self.pull['user'] = {'type': 'Bot', 'login': 'dependabot[bot]'}
        self.files = [{'filename': 'docs/moved.md', 'previous_filename': 'scripts/ci/example.py',
                       'status': 'renamed'}]
        with self.assertRaisesRegex(ValueError, 'unsupported bot'):
            self.check()

    def test_content_mode_addition_deletion_and_rename_mismatches(self):
        for kind in ('content', 'mode', 'added', 'deleted', 'renamed'):
            self.setUp()
            if kind == 'content': self.target[0]['sha'] = 'd' * 40
            if kind == 'mode': self.target[0]['mode'] = '100755'
            if kind == 'added': self.reviewed = []
            if kind == 'deleted': self.target = []
            if kind == 'renamed':
                self.files[0].update(filename='docs/moved.md', previous_filename='scripts/ci/example.py')
                self.reviewed = []
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'scripts/ci/example.py.*Rebase'):
                self.check()

    def test_moved_heads_rejected_before_and_during_read(self):
        self.pull['head']['sha'] = 'd' * 40
        with self.assertRaisesRegex(ValueError, 'head moved'): self.check()
        self.pull['head']['sha'] = HEAD
        self.move, self.reads = True, 0
        with self.assertRaisesRegex(ValueError, 'changed during'): self.check()

    def test_queue_identity_and_tree_are_checked(self):
        self.env['GITHUB_EVENT_NAME'] = 'merge_group'
        self.event = {'merge_group': {'head_sha': TARGET, 'base_ref': 'refs/heads/main',
                      'head_ref': 'refs/heads/gh-readonly-queue/main/pr-7-abcdef0'}}
        self.assertEqual(self.check()['head'], HEAD)
        self.event['merge_group']['head_sha'] = HEAD
        with self.assertRaisesRegex(ValueError, 'exact single-PR'): self.check()

    def test_foundation_pin_receipt_and_update_policy_require_a_governed_tree(self):
        for path in ('.tack/pins.toml', '.tack/pins.lock.json', 'sources/foundation.json', 'sources/foundation-release-line'):
            self.files[0]['filename'] = self.reviewed[0]['path'] = self.target[0]['path'] = path
            self.target[0]['sha'] = 'd' * 40
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'governed content differs'):
                self.check()

    def test_truncated_duplicate_malformed_trees_rejected(self):
        for response in ({'tree': [], 'truncated': True},
                         {'tree': self.reviewed * 2, 'truncated': False},
                         {'tree': [dict(self.reviewed[0], sha='not-a-sha')], 'truncated': False}):
            with self.assertRaises(ValueError):
                tree.tree(lambda _: response, REPO, HEAD)

    def test_diagnostics_list_all_paths(self):
        self.files.append({'filename': '.github/workflows/example.yml', 'status': 'added'})
        self.pull['changed_files'] = 2
        self.reviewed.append({'path': self.files[1]['filename'], 'sha': 'e' * 40, 'type': 'blob', 'mode': '100644'})
        self.target = []
        with self.assertRaisesRegex(ValueError, '.github/workflows/example.yml, scripts/ci/example.py'):
            self.check()

    def test_release_pin_renames_and_direct_edits_require_qualification(self):
        for pin in ('sources/dakota.json', 'sources/foundation.json', 'sources/dakota-security.json'):
            for row in ({'filename': pin, 'status': 'modified'},
                        {'filename': 'docs/moved.json', 'previous_filename': pin, 'status': 'renamed'}):
                self.files = [row]
                with self.subTest(row=row), self.assertRaisesRegex(ValueError, 'qualification/ branch'):
                    self.check()

    def test_candidate_queue_rejects_base_only_input_drift_using_existing_tree_reads(self):
        repo = {'full_name': REPO, 'id': candidate.REPOSITORY_ID}
        self.pull.update(draft=False, merged=False)
        self.pull['base']['repo'] = repo
        self.pull['head'].update(ref='fix/dakota-qualification/test', repo=repo)
        base = self.pull['base']['sha']
        env = dict(self.env, GITHUB_EVENT_NAME='merge_group')
        event = {'merge_group': {'head_sha': TARGET, 'base_ref': 'refs/heads/main', 'base_sha': base,
                 'head_ref': 'refs/heads/gh-readonly-queue/main/pr-7-' + base}}
        # The PR touches only scripts/ci/example.py. The speculative queue
        # includes a different producer input from a preceding PR.
        original = self.reviewed[0]
        locked = dict(original, path='flake.lock')
        guest = dict(original, path='files/dakota/common/test')
        for before, after in [
                ([], [guest]), ([locked], []), ([locked], [dict(locked, sha='f' * 40)]),
                ([guest], [dict(guest, mode='100755')]), ([guest], [dict(guest, path='docs/test')])]:
            self.reviewed, self.target = [original, *before], [original, *after]
            self.tree_reads = 0
            with self.subTest(before=before, after=after), self.assertRaisesRegex(ValueError, 'Qualification inputs changed'):
                preflight.inspect(event, env, self.api, route_only=True)
            self.assertEqual(self.tree_reads, 2)

        # A normal maintenance queue entry and concurrent PR checks stay independent.
        self.assertIsNone(preflight.inspect(self.event, self.env, self.api, route_only=True)['qualification'])
        self.pull['head']['ref'] = 'maintenance'
        self.assertIsNone(preflight.inspect(event, env, self.api, route_only=True)['qualification'])
        self.pull['head']['ref'] = 'fix/dakota-qualification/test'
        self.reviewed = [original, guest]
        self.target = [original, guest, dict(original, path='docs/test'),
                       dict(original, path='lib/bluebuild-checks.nix'),
                       dict(original, path='lib/check-sources.nix'),
                       dict(original, path='lib/ci-applications', type='tree', mode='040000')]
        self.tree_reads = 0
        result = preflight.inspect(event, env, self.api, route_only=True)
        self.assertTrue(result['qualification']['required'])
        self.assertFalse(result['authorizesPublication'])
        self.assertEqual(self.tree_reads, 2)

    def test_ordinary_pr_checks_do_not_wait_and_candidate_queue_cannot_skip_verification(self):
        repo = {'full_name': REPO, 'id': candidate.REPOSITORY_ID}
        self.pull.update(draft=False, merged=False)
        self.pull['base']['repo'] = repo
        self.pull['head'].update(ref='fix/dakota-qualification/test', repo=repo)
        base = self.pull['base']['sha']
        with patch.object(qualification, 'verify', side_effect=ValueError('Pending qualification')) as verify:
            self.assertIsNone(self.check()['qualification'])
            verify.assert_not_called()
            self.env['GITHUB_EVENT_NAME'] = 'merge_group'
            self.event = {'merge_group': {'head_sha': TARGET, 'base_ref': 'refs/heads/main', 'base_sha': base,
                          'head_ref': 'refs/heads/gh-readonly-queue/main/pr-7-' + base}}
            selection = preflight.inspect(self.event, self.env, self.api, route_only=True)
            self.assertEqual(selection['qualification'], dict(required=True, head=HEAD, branch=self.pull['head']['ref']))
            verify.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'Pending qualification'):
                self.check()
            verify.assert_called_once()
            self.pull['head']['repo'] = dict(repo, id=777)
            with self.assertRaisesRegex(ValueError, 'same-repository'):
                self.check()


class Qualification(unittest.TestCase):
    def setUp(self):
        self.repo = {'full_name': REPO, 'id': candidate.REPOSITORY_ID}
        self.bot = 'cl-decider[bot]'
        self.branch = 'fix/dakota-qualification/stable-example'
        self.base = 'e' * 40
        # The PR was opened before an unrelated merge landed on main.
        # GitHub can keep reporting the creation base even after replacing
        # refs/pull/7/merge with a merge on the new protected main.
        self.creation = 'f' * 40
        self.env = dict(APP_SLUG='cl-decider', GITHUB_SHA=self.base, FINITE_REVIEW_APP_ID='5384448',
                        GITHUB_WORKFLOW_REF=REPO + '/.github/workflows/dakota-ready.yml@refs/heads/main')
        self.enterContext(patch.object(drafts.subprocess, 'check_output', return_value=self.base + '\n'))
        self.graph_merge = dict(baseRef={'name': 'main', 'target': {'oid': self.base}}, potentialMergeCommit={'oid': TARGET})
        self.pull = dict(number=7, state='open', merged=False, draft=True, mergeable=True, node_id='PR_7',
                         merge_commit_sha=TARGET, user={'type': 'Bot', 'login': self.bot},
                         head=dict(sha=HEAD, repo=self.repo, ref=self.branch),
                         base=dict(sha=self.creation, repo=self.repo, ref='main'))
        self.run = dict(id=123, run_attempt=2, workflow_id=447967996, path=candidate.WORKFLOW,
                        status='completed', conclusion='success', event='push', head_sha=HEAD,
                        head_branch=self.branch, head_repository=self.repo, repository=self.repo)
        self.merged = dict(sha=TARGET, tree={'sha': '2' * 40}, parents=[{'sha': self.base}, {'sha': HEAD}])
        self.api = {
            'actions/runs/123/attempts/2': self.run,
            'git/commits/' + HEAD: dict(sha=HEAD, tree={'sha': '1' * 40}),
            'git/commits/' + TARGET: self.merged,
            'git/ref/pull/7/merge': dict(ref='refs/pull/7/merge', object=dict(type='commit', sha=TARGET)),
            'branches/main': dict(name='main', protected=True, commit=dict(sha=self.base)),
            'pulls/7': self.pull,
        }
        entries = []
        for path in qualification.PINS:
            raw = (ROOT / path).read_bytes()
            sha = hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest()
            self.api['git/blobs/' + sha] = dict(sha=sha, encoding='base64', content=b64encode(raw).decode(),
                                                size=len(raw))
            entries.append(dict(type='blob', path=path, sha=sha, mode='100644'))
        for sha in ('1' * 40, '2' * 40):
            self.api[f'git/trees/{sha}?recursive=1'] = dict(sha=sha, tree=deepcopy(entries), truncated=False)
        self.assembled = self.api[f'git/trees/{"2" * 40}?recursive=1']['tree']
        self.listing = dict(total_count=1, workflow_runs=[self.run])
        self.client = Mock()
        self.client.api.side_effect = self.read

    def read(self, path):
        if path.startswith('actions/workflows/'):
            self.assertEqual(path, 'actions/workflows/447967996/runs?event=push&head_sha=' + HEAD +
                             '&branch=fix%2Fdakota-qualification%2F' + self.branch.split('/')[-1] + '&per_page=100')
            return self.listing
        if path.startswith('pulls?'):
            return [self.pull]
        return self.api[path]

    def verify(self):
        return qualification.verify(self.client, self.pull, TARGET, self.base)

    def test_early_queue_check_reads_only_exact_push_metadata(self):
        source = dict(required=True, head=HEAD, branch=self.branch)
        env = dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME='merge_group', QUALIFICATION_SOURCE=json.dumps(source))
        api = Mock(return_value=self.listing)
        self.assertEqual(preflight.check_producer(env, api), (123, 2))
        api.assert_called_once_with(f'repos/{REPO}/actions/workflows/447967996/runs?event=push&head_sha={HEAD}'
                                    '&branch=fix%2Fdakota-qualification%2Fstable-example&per_page=100')
        for changes in (dict(status='in_progress', conclusion=None), dict(conclusion='cancelled'),
                        dict(head_sha=TARGET), dict(event='workflow_dispatch'), dict(run_attempt=0)):
            with self.subTest(changes=changes), patch.dict(self.run, changes), self.assertRaises(ValueError):
                preflight.check_producer(env, api)
        for runs in ([], [self.run, self.run]):
            api.return_value = dict(total_count=len(runs), workflow_runs=runs)
            with self.assertRaisesRegex(ValueError, 'one qualification push'):
                preflight.check_producer(env, api)
        api.reset_mock()
        for changes in (dict(GITHUB_EVENT_NAME='pull_request'), dict(GITHUB_REPOSITORY='other/finite'),
                        dict(QUALIFICATION_SOURCE='null'), dict(QUALIFICATION_SOURCE=json.dumps(dict(source, head=''))),
                        dict(QUALIFICATION_SOURCE=json.dumps(dict(source, branch='main')))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                preflight.check_producer({**env, **changes}, api)
        api.assert_not_called()

    def test_only_current_exact_successful_push_and_attempt_qualify(self):
        for changed in (dict(event='workflow_dispatch'), dict(path='.github/workflows/build.yml'),
                        dict(id=0), dict(workflow_id=1), dict(head_repository=dict(self.repo, id=1)),
                        dict(head_sha=TARGET), dict(head_branch='main'), dict(conclusion='failure'),
                        dict(status='in_progress'), dict(run_attempt=0)):
            with self.subTest(changed=changed), patch.dict(self.run, changed), self.assertRaises(ValueError):
                self.verify()
        for count, rows in ((0, []), (2, [self.run] * 2), (3, [self.run])):
            with patch.dict(self.listing, total_count=count, workflow_runs=rows), self.assertRaises(ValueError):
                self.verify()
        with patch.dict(self.api, {'actions/runs/123/attempts/2': dict(self.run, run_attempt=1)}), \
                self.assertRaisesRegex(ValueError, 'same-repository'):
            self.verify()

    def test_stale_parent_unrelated_input_change_and_replaced_pin_block(self):
        with patch.dict(self.merged, parents=[{'sha': self.base}, {'sha': '9' * 40}]), \
                self.assertRaisesRegex(ValueError, 'second parent'):
            self.verify()
        self.assembled.append(dict(type='blob', path='scripts/dakota/new-input', mode='100644', sha=HEAD))
        with self.assertRaisesRegex(ValueError, 'inputs changed'):
            self.verify()
        self.assembled.pop()
        sha = self.assembled[0]['sha']
        self.api['git/blobs/' + sha]['content'] = b64encode(b'{}').decode()
        with self.assertRaisesRegex(ValueError, 'Git blob'):
            self.verify()

    def test_queue_reuses_publication_verifiers_and_rechecks_attempt_after_reads(self):
        self.assembled.append(dict(type='blob', path='README.md', mode='100644', sha=HEAD))
        with patch.object(candidate, 'verify_package', return_value=('context', 'kit', 'receipt', 'iso')) as package, \
                patch.object(candidate, 'verify_evidence') as evidence:
            self.assertEqual(self.verify(), dict(run=123, attempt=2, head=HEAD))
            package.assert_called_once()
            evidence.assert_called_once()
            self.assertEqual(evidence.call_args.args[2:5], ('context', 'receipt', 'iso'))
            self.assertEqual(evidence.call_args.args[-1], json.loads((ROOT / 'sources/foundation.json').read_text())['rev'])
            evidence.side_effect = lambda *args, **kwargs: self.run.update(run_attempt=3)
            with self.assertRaisesRegex(ValueError, 'changed during'):
                self.verify()

    def test_canonical_security_policy_comes_from_the_exact_candidate_tree(self):
        policy = {'schema': 1, 'dispositions': []}
        for path, data in (('sources/dakota.json', {'nativeImage': qualification.security.IMAGE}),
                           (qualification.security.POLICY, policy)):
            raw = json.dumps(data).encode()
            sha = hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest()
            self.api['git/blobs/' + sha] = dict(sha=sha, encoding='base64', content=b64encode(raw).decode(),
                                                size=len(raw))
            for tree in ('1' * 40, '2' * 40):
                rows = self.api[f'git/trees/{tree}?recursive=1']['tree']
                rows[:] = [row for row in rows if row['path'] != path]
                rows.append(dict(type='blob', path=path, sha=sha, mode='100644'))
        with patch.object(candidate, 'verify_package', return_value=('context', 'kit', 'receipt', 'iso')), \
                patch.object(candidate, 'verify_evidence') as evidence:
            self.verify()
            self.assertEqual(evidence.call_args.kwargs, {'policy': policy})
            self.api['git/blobs/' + sha]['content'] = b64encode(b'{}').decode()
            with self.assertRaisesRegex(ValueError, 'Git blob'):
                self.verify()

    def test_trusted_callback_matches_exact_repository_and_workflow(self):
        env = dict(GITHUB_EVENT_NAME='workflow_run', GITHUB_REF='refs/heads/main', GITHUB_REF_PROTECTED='true',
                   GITHUB_REPOSITORY=REPO)
        event = dict(action='completed', repository=self.repo, workflow_run=self.run)
        self.assertEqual(drafts.callback(event, env), self.run)
        for fields in (dict(head_repository=dict(self.repo, id=11)), dict(event='workflow_dispatch'),
                       dict(path='another.yml'), dict(head_branch='main'), dict(conclusion='failure')):
            with patch.dict(self.run, fields), self.assertRaises(ValueError):
                drafts.callback(event, env)
        for fields in (dict(GITHUB_REF='refs/heads/dev'), dict(GITHUB_REF_PROTECTED='false'),
                       dict(GITHUB_EVENT_NAME='pull_request')):
            with self.assertRaises(ValueError):
                drafts.callback(event, {**env, **fields})

    def test_stale_creation_base_allows_only_an_unchanged_qualification_tree_on_callback_main(self):
        self.assertNotEqual(self.pull['base']['sha'], self.env['GITHUB_SHA'])
        self.assembled.append(dict(type='blob', path='README.md', mode='100644', sha=HEAD))
        with patch.object(candidate, 'verify_package', return_value=('context', 'kit', 'receipt', 'iso')), \
                patch.object(candidate, 'verify_evidence') as evidence:
            self.assertEqual(drafts.inspect(self.client, self.run, self.bot, self.env), (7, TARGET, False))
            evidence.assert_called_once()
            self.assembled.append(dict(type='blob', path='scripts/dakota/changed', mode='100644', sha=HEAD))
            with self.assertRaisesRegex(ValueError, 'inputs changed'):
                drafts.inspect(self.client, self.run, self.bot, self.env)

    def test_no_writer_accepts_a_stale_test_merge_or_untrusted_callback(self):
        self.setup_inputs()
        ref = self.api['git/ref/pull/7/merge']
        main = self.api['branches/main']
        changes = [(self.env, dict(GITHUB_SHA=self.creation)), (main, dict(protected=False)),
                   (main, dict(commit={'sha': self.creation})), (main, dict(name='elsewhere')),
                   (ref, dict(ref='refs/pull/9/merge')), (ref['object'], dict(type='tag')),
                   (ref['object'], dict(sha=self.creation)), (self.merged, dict(sha=HEAD)),
                   (self.merged, dict(parents=[{'sha': self.creation}, {'sha': HEAD}])),
                   (self.merged, dict(parents=[{'sha': HEAD}, {'sha': self.base}])),
                   (self.merged, dict(parents=[{'sha': self.base}, {'sha': TARGET}])),
                   (self.merged, dict(parents=self.merged['parents'] + [{'sha': self.creation}]))]
        with patch.object(drafts.subprocess, 'run') as write, patch.object(qualification, 'verify'):
            for record, change in changes:
                with self.subTest(change=change), patch.dict(record, change):
                    with self.assertRaises(ValueError):
                        drafts.inspect(self.client, self.run, self.bot, self.env)
                    with self.assertRaises(ValueError):
                        drafts.ready(self.client, self.run, self.bot, 7, TARGET, self.env)
                    with patch.dict(self.pull, draft=False), self.assertRaises(ValueError):
                        self.opt_in()
            write.assert_not_called()

    def test_only_the_current_bot_draft_can_be_marked_ready(self):
        with patch.object(qualification, 'verify') as verify:
            self.assertEqual(drafts.inspect(self.client, self.run, self.bot, self.env), (7, TARGET, False))
            verify.assert_called_once_with(self.client, self.pull, TARGET, self.base, (123, 2))
        with patch.object(drafts.subprocess, 'run') as write:
            for change in (dict(draft=False), dict(state='closed'), dict(head=dict(self.pull['head'], sha=TARGET)),
                           dict(user=dict(type='User', login=self.bot)), dict(user=dict(type='Bot', login='other[bot]'))):
                with patch.dict(self.pull, change):
                    self.assertIsNone(drafts.inspect(self.client, self.run, self.bot, self.env))
                    drafts.ready(self.client, self.run, self.bot, 7, TARGET, self.env)
            for change in (dict(merge_commit_sha=HEAD), dict(mergeable=False), dict(auto_merge={'enabled': True})):
                with patch.dict(self.pull, change), self.assertRaises(ValueError):
                    drafts.ready(self.client, self.run, self.bot, 7, TARGET, self.env)
            with self.assertRaises(ValueError):
                drafts.ready(self.client, dict(self.run, run_attempt=1), self.bot, 7, TARGET, self.env)
            write.assert_not_called()
            result = dict(id='PR_7', number=7, headRefOid=HEAD, state='OPEN', isDraft=False, **self.graph_merge)
            write.return_value.returncode = 0
            write.return_value.stdout = json.dumps({'data': {'markPullRequestReadyForReview': {'pullRequest': result}}})
            drafts.ready(self.client, self.run, self.bot, 7, TARGET, self.env)
            write.assert_called_once()
            self.assertIn('markPullRequestReadyForReview', write.call_args.args[0][4])
            self.assertIn(drafts.MERGE_STATE, write.call_args.args[0][4])
            self.assertEqual(write.call_args.args[0][-1], 'id=PR_7')
            for before, after in ((HEAD, TARGET), (self.base, self.creation), (TARGET, HEAD)):
                write.return_value.stdout = json.dumps(
                    {'data': {'markPullRequestReadyForReview': {'pullRequest': result}}}).replace(before, after)
                with self.assertRaisesRegex(ValueError, 'PR state changed'):
                    drafts.ready(self.client, self.run, self.bot, 7, TARGET, self.env)

    def setup_inputs(self):
        entries = self.api['git/trees/' + '1' * 40 + '?recursive=1']['tree']
        entries.clear()
        inventory = []
        for path in sorted(drafts.proposal.ALLOWED):
            raw = json.dumps({'nativeImage': candidate.FINITE_IMAGE, 'name': path}).encode()
            sha = hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest()
            self.api['git/blobs/' + sha] = dict(sha=sha, encoding='base64', content=b64encode(raw).decode(), size=len(raw))
            entries.append(dict(path=path, sha=sha, mode='100644', type='blob'))
            inventory.append(f'100644 {sha} 0\t{path}')
        key = hashlib.sha256('\n'.join(inventory).encode()).hexdigest()
        self.branch = 'fix/dakota-qualification/inputs-' + key
        self.pull['head']['ref'] = self.branch
        self.pull['user']['id'] = 90
        self.pull.update(changed_files=1, commits=1)
        self.run.update(head_branch=self.branch, actor=self.pull['user'])
        self.commit = dict(sha=HEAD, parents=[{'sha': self.creation}], author=self.pull['user'], committer=self.pull['user'],
                           commit=dict(tree=dict(sha='1' * 40), message='inputs: qualify Finite ' + key[:12]),
                           files=[dict(status='modified', filename='flake.lock',
                                       sha=next(e['sha'] for e in entries if e['path'] == 'flake.lock'))])
        self.api['commits/' + HEAD] = self.commit
        rule = json.loads((ROOT / 'automation/github/policies/main-merge-queue.json').read_text())
        self.api['rulesets/10'] = {**rule, 'id': 10}
        self.api['rules/branches/main'] = [{**r, 'ruleset_id': 10} for r in rule['rules']]
        self.graph = dict(id='PR_7', number=7, state='OPEN', isDraft=False, headRefOid=HEAD,
                          **self.graph_merge, isMergeQueueEnabled=True, isInMergeQueue=False,
                          viewerCanEnableAutoMerge=True, viewerCanMergeAsAdmin=False, autoMergeRequest=None,
                          repository={'autoMergeAllowed': True})

    def opt_in(self):
        drafts.opt_in(self.client, self.run, self.bot, 7, TARGET, self.env)

    def test_auto_merge_uses_only_the_exact_qualified_bot_inventory(self):
        self.setup_inputs()
        with patch.object(qualification, 'verify') as verify:
            self.assertEqual(drafts.inspect(self.client, self.run, self.bot, self.env), (7, TARGET, True))
            verify.assert_called_once_with(self.client, self.pull, TARGET, self.base, (123, 2))
            verify.side_effect = ValueError('stale evidence')
            with self.assertRaisesRegex(ValueError, 'stale evidence'):
                drafts.inspect(self.client, self.run, self.bot, self.env)
        self.pull['draft'] = False
        # The installation token cannot inspect the privileged bypass inventory.
        del self.api['rulesets/10']['bypass_actors']
        accepted = dict(self.graph, autoMergeRequest=dict(enabledBy=dict(login=self.bot)))
        with patch.object(drafts.subprocess, 'run') as gh:
            gh.side_effect = [Mock(returncode=0, stdout=json.dumps({'data': {'node': self.graph}})),
                              Mock(returncode=0, stdout=json.dumps({'data': {'enablePullRequestAutoMerge':
                                                                          {'pullRequest': accepted}}}))]
            self.opt_in()
            self.assertEqual(gh.call_count, 2)
            read, write = [call.args[0] for call in gh.call_args_list]
            self.assertIn('query=query(', read[4])
            self.assertIn('enablePullRequestAutoMerge', write[4])
            self.assertIn('expectedHeadOid:$head', write[4])
            for query in (read[4], write[4]):
                self.assertNotIn('baseRefOid', query)
                self.assertIn('baseRef { name target { oid } }', query)
                self.assertIn('potentialMergeCommit { oid }', query)
            self.assertEqual(write[5:], ['-f', 'id=PR_7', '-f', 'head=' + HEAD])
            self.assertNotRegex(write[4], r'enqueuePullRequest|\bmergePullRequest|addPullRequestReview|bypass')

    def test_auto_merge_rejects_forged_actor_files_inventory_or_callback(self):
        self.setup_inputs()
        self.pull['draft'] = False
        entries = self.api['git/trees/' + '1' * 40 + '?recursive=1']['tree']
        with patch.object(drafts, 'graphql') as graphql:
            for record, fields in [(self.pull, dict(commits=2)), (self.pull, dict(changed_files=2)),
                                   (self.pull, dict(merge_commit_sha=HEAD)), (self.pull, dict(draft=True)),
                                   (self.run, dict(actor=dict(self.pull['user'], id=11))),
                                   (self.commit, dict(committer=dict(type='User', login='human', id=11))),
                                   (self.commit['commit'], dict(message='manually edited')),
                                   (self.commit['files'][0], dict(filename='scripts/ci/dakota_ready.py')),
                                   (self.commit['files'][0], dict(status='renamed', previous_filename='other')),
                                   (entries[0], dict(sha='b' * 40)), (entries[0], dict(mode='100755')),
                                   (self.env, dict(APP_SLUG='other')), (self.env, dict(GITHUB_WORKFLOW_REF='another'))]:
                with self.subTest(fields=fields), patch.dict(record, fields), self.assertRaises(ValueError):
                    self.opt_in()
            with patch.object(qualification, 'push', return_value=(123, 3)), self.assertRaisesRegex(ValueError, 'changed'):
                self.opt_in()
            graphql.assert_not_called()

    def test_effective_queue_and_both_integration_checks_must_remain_bound(self):
        self.setup_inputs()
        self.pull['draft'] = False
        rules = {r['type']: r for r in self.api['rules/branches/main']}
        queue = rules['merge_queue']['parameters']
        checks = rules['required_status_checks']['parameters']['required_status_checks']
        with patch.object(drafts, 'graphql') as graphql:
            for record, fields in [(self.api['branches/main'], dict(protected=False)),
                                   (self.api['branches/main'], dict(commit={'sha': HEAD})),
                                   (self.api['rulesets/10'], dict(bypass_actors=[{}])),
                                   (self.api['rulesets/10'], dict(enforcement='evaluate')),
                                   (queue, dict(grouping_strategy='HEADGREEN')), (queue, dict(max_entries_to_merge=2)),
                                   (queue, dict(merge_method='SQUASH')), (queue, dict(max_entries_to_build=4)),
                                   (rules['required_status_checks'], dict(ruleset_id=12)),
                                   (self.env, dict(FINITE_REVIEW_APP_ID='43')),
                                   *[(c, dict(integration_id=12)) for c in checks]]:
                with self.subTest(fields=fields), patch.dict(record, fields), self.assertRaises(ValueError):
                    self.opt_in()
            graphql.assert_not_called()

    def test_reviewer_and_disabled_auto_merge_never_trigger_unconditional_writes(self):
        self.setup_inputs()
        self.pull['draft'] = False
        for change in (dict(isInMergeQueue=True), dict(autoMergeRequest={'enabledBy': {}}),
                       dict(viewerCanEnableAutoMerge=False), dict(repository=dict(autoMergeAllowed=False))):
            with patch.object(drafts, 'graphql', return_value={'node': {**self.graph, **change}}) as graphql:
                self.opt_in()
                graphql.assert_called_once_with(drafts.READ, 'PR_7')
        with patch.object(drafts, 'graphql') as graphql, patch.dict(self.pull, merged=True, state='closed'):
            self.opt_in()
            graphql.assert_not_called()
        for rights in (True, None):
            with patch.object(drafts, 'graphql', return_value={'node': dict(self.graph, viewerCanMergeAsAdmin=rights)}) as graphql:
                with self.assertRaisesRegex(ValueError, 'admin'):
                    self.opt_in()
                graphql.assert_called_once_with(drafts.READ, 'PR_7')
        for field, value in (('headRefOid', TARGET), ('id', 'other'), ('baseRef', None),
                             ('baseRef', {'name': 'main', 'target': {'oid': self.creation}}),
                             ('baseRef', {'name': 'other', 'target': {'oid': self.base}}),
                             ('potentialMergeCommit', {'oid': HEAD}), ('potentialMergeCommit', None)):
            with patch.object(drafts, 'graphql', return_value={'node': {**self.graph, field: value}}) as graphql:
                with self.subTest(field=field), self.assertRaises(ValueError):
                    self.opt_in()
                graphql.assert_called_once_with(drafts.READ, 'PR_7')

    def test_uncertain_mutation_only_reconciles_and_never_retries_or_approves(self):
        self.setup_inputs()
        self.pull['draft'] = False
        for queued in (True, False):
            replies = [{'node': self.graph}, None, {'node': dict(self.graph, isInMergeQueue=queued)}]
            with patch.object(drafts, 'graphql', side_effect=replies) as graphql:
                self.opt_in()
                self.assertEqual([call.args[0] for call in graphql.call_args_list],
                                 [drafts.READ, drafts.ENABLE, drafts.READ])
        replies = [{'node': self.graph}, {'enablePullRequestAutoMerge': {'pullRequest': dict(self.graph, headRefOid=TARGET)}}]
        with patch.object(drafts, 'graphql', side_effect=replies) as graphql:
            with self.assertRaisesRegex(ValueError, 'changed'):
                self.opt_in()
            self.assertEqual(graphql.call_count, 2)

    def test_queue_requires_positive_routing_and_completed_runtime_contracts(self):
        needs = {'impact': {'outputs': {'qualification': 'true'}}, 'checks': {'result': 'success'}}
        verified = {'qualification': {'run': 123, 'attempt': 1, 'head': HEAD}}
        preflight.require_qualification(verified, needs)
        for early in (None, {'required': True}):
            with self.assertRaises(ValueError):
                preflight.require_qualification({'qualification': early}, needs)
        with patch.dict(needs['checks'], result='skipped'), self.assertRaises(ValueError):
            preflight.require_qualification(verified, needs)
        with patch.dict(needs['impact']['outputs'], clear=True), self.assertRaises(ValueError):
            preflight.require_qualification(verified, needs)

    def test_workflow_permissions_and_trusted_checkout(self):
        folder = ROOT / '.github/workflows'
        build = yaml.safe_load((folder / 'build.yml').read_text())['jobs']
        self.assertNotIn('actions', build['impact']['permissions'])
        self.assertEqual(build['impact']['outputs']['qualification'], '${{ steps.preflight.outputs.qualification }}')
        self.assertEqual(build['impact']['outputs']['qualification-source'], '${{ steps.preflight.outputs.source }}')
        select = next(s for s in build['impact']['steps'] if s.get('id') == 'preflight')
        self.assertEqual(select['run'], 'python3 scripts/ci/validation-preflight.py --route-only')
        self.assertEqual(build['gate']['permissions']['actions'], 'read')
        self.assertIn('impact', build['gate']['needs'])
        gate = build['gate']['steps'][-1]
        self.assertEqual(gate['if'], "github.event_name == 'merge_group' && needs.impact.outputs.qualification != 'false'")
        self.assertEqual(gate['run'], 'python3 scripts/ci/validation-preflight.py --verify-qualification')
        policy = yaml.safe_load((folder / 'dakota-ready.yml').read_text())
        producer = yaml.safe_load((ROOT / candidate.WORKFLOW).read_text())
        self.assertEqual(policy[True], {'workflow_run': dict(workflows=[producer['name']],
                                                           branches=['fix/dakota-qualification/**'], types=['completed'])})
        self.assertEqual(policy['permissions'], {})
        self.assertEqual(set(policy['jobs']), {'verify', 'ready', 'queue'})
        for key in ('verify', 'ready'):
            job = policy['jobs'][key]
            self.assertNotIn('secrets.', json.dumps(job))
            self.assertEqual(job['permissions'], {'actions': 'read', 'contents': 'read',
                                                 'pull-requests': 'write' if key == 'ready' else 'read'})
            checkout, operation = job['steps']
            self.assertEqual(checkout['with'], {'ref': '${{ github.sha }}', 'persist-credentials': False})
            self.assertEqual(operation['run'], 'python3 scripts/ci/dakota_ready.py ' + key)
        queue = policy['jobs']['queue']
        self.assertEqual(queue['needs'], ['verify', 'ready'])
        self.assertIn("needs.verify.outputs.eligible == 'true'", queue['if'])
        self.assertIn("needs.ready.outputs.requested == 'true'", queue['if'])
        self.assertIn("github.ref == 'refs/heads/main' && github.ref_protected", queue['if'])
        self.assertEqual(queue['permissions'], {'contents': 'read'})
        _, checkout, setup, token, operation = queue['steps']
        self.assertEqual(checkout['with'], {'ref': '${{ github.sha }}', 'persist-credentials': False})
        self.assertEqual(setup['with'], {'cache-mode': 'none'})
        self.assertEqual(token['uses'], '$/.github/actions/review-app-token')
        self.assertEqual(yaml.safe_load(token['with']['permissions']),
                         {'actions': 'read', 'contents': 'write', 'pull-requests': 'write'})
        self.assertEqual(operation['run'], 'python3 scripts/ci/dakota_ready.py queue')
        self.assertEqual(operation['env']['GH_TOKEN'], '${{ steps.queue-token.outputs.token }}')
        self.assertEqual(operation['env']['VERIFIED_TARGET'], '${{ needs.verify.outputs.target }}')
        self.assertNotIn('download-artifact', str(queue))


class DependabotQueue(unittest.TestCase):
    def test_only_current_successful_bot_head_reaches_protected_queue(self):
        import queue_dependabot as updater
        repo = dict(id=candidate.REPOSITORY_ID, full_name=REPO)
        branch = 'dependabot/github_actions/test'
        run = dict(id=12, workflow_id=309269603, path='.github/workflows/build.yml', event='pull_request',
                   status='completed', conclusion='success', head_repository=repo, head_sha=HEAD,
                   head_branch=branch, run_attempt=1)
        pull = dict(number=7, node_id='PR_test', state='open', draft=False, mergeable=True,
                    user=dict(type='Bot', login='dependabot[bot]'), head=dict(sha=HEAD, ref=branch, repo=repo),
                    base=dict(ref='main', repo=repo), merge_commit_sha=TARGET)
        env = dict(GITHUB_SHA='c' * 40, FINITE_REVIEW_APP_ID='5384448')
        with patch.object(drafts, 'protected_queue') as policy, patch.object(drafts, 'live_merge') as live, \
                patch.object(drafts, 'request_auto_merge') as request:
            client = Mock()
            for change in ({'draft': True}, {'head': {'sha': TARGET}}, {'user': {'login': 'another'}}):
                client.api.side_effect = [[pull], {**pull, **change}]
                updater.enqueue(client, run, env)
            for change in ({'conclusion': 'failure'}, {'run_attempt': 2}):
                client.api.side_effect = [[pull], pull, {**run, **change}]
                with self.assertRaises(ValueError):
                    updater.enqueue(client, run, env)
            request.assert_not_called()
            client.api.side_effect = [[pull], pull, run]
            updater.enqueue(client, run, env)
            policy.assert_called_with(client, env['FINITE_REVIEW_APP_ID'])
            live.assert_called_with(client, pull, TARGET, env['GITHUB_SHA'])
            request.assert_called_once_with('PR_test', 7, HEAD, env['GITHUB_SHA'], TARGET)


if __name__ == '__main__':
    unittest.main()
