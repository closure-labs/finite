"""Exercise Dakota draft creation with a local Git remote and simulated GitHub metadata."""
import base64
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_proposal as worker

CANDIDATE = {'release': 'stable-20261215', 'digest': 'sha256:' + 'e' * 64, 'revision': 'f' * 40}
PATHS = ('sources/dakota.json', 'sources/dakota-uki-verifier.json', 'experiments/dakota-foundation/native/Containerfile')


def git(*args):
    return subprocess.run(['git', *args], check=True, capture_output=True, text=True).stdout.strip()


class DakotaProposal(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(temporary.name)
        self.enterContext(patch.dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull))
        git('init', '--bare', 'remote.git')
        self.remote = str(Path('remote.git').resolve())
        git('init', 'checkout')
        os.chdir('checkout')
        for name in (*worker.ALLOWED, 'unrelated.txt'):
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('before\n')
        Path(PATHS[0]).write_text(json.dumps({'nativeImage': 'ghcr.io/closure-labs/finite'}) + '\n')
        for name in ('scripts/ci/dakota_preflight.py', '.github/workflows/dakota-ready.yml',
                     'scripts/ci/validation-preflight.py'):
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('from dakota_preflight import route\n')
        git('add', '.')
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test', 'commit', '-m', 'base')
        self.base = self.main_head = git('rev-parse', 'HEAD')
        Path(PATHS[0]).write_text(json.dumps({**CANDIDATE, 'nativeImage': 'ghcr.io/closure-labs/finite', 'kernelRelease': '7.2.1', 'update': {'release': 'previous'}}) + '\n')
        for path in PATHS[1:]:
            Path(path).write_text('new pin\n')
        self.pulls, self.posts, self.pushes, self.active = [], [], [], []
        git('add', '--', *PATHS)
        self.branch = worker.staged_proposal(CANDIDATE)[0]
        self.ref = 'refs/heads/' + self.branch
        self.pull = {'number': 8, 'state': 'open', 'user': {'type': 'Bot', 'id': 123, 'login': 'cl-decider[bot]'},
                     'base': {'ref': 'main', 'repo': {'full_name': worker.PROJECT}},
                     'head': {'ref': self.branch, 'repo': {'full_name': worker.PROJECT}}}
        self.enterContext(patch.dict(os.environ, GITHUB_ACTIONS='true', GITHUB_EVENT_NAME='schedule',
                                     GITHUB_REF_PROTECTED='true', EXPECTED_BRANCH=self.branch,
                                     DAKOTA_CHANGED='true', SCOPE='daily',
                                     GITHUB_REPOSITORY=worker.PROJECT, GITHUB_REF='refs/heads/main', GITHUB_SHA=self.base,
                                     DAKOTA_CANDIDATE=json.dumps(CANDIDATE), EXPECTED_BOT='cl-decider[bot]', APP_SLUG='cl-decider'))
        self.enterContext(patch.object(sys, 'argv', ['dakota_proposal.py', 'publish']))
        self.enterContext(patch.object(worker, 'get_json', side_effect=self.read))
        self.enterContext(patch.object(worker.subprocess, 'check_output', side_effect=self.command))

    def read(self, endpoint, **kwargs):
        url = urlsplit(endpoint)
        if endpoint == worker.API + '/pulls?state=open&base=main&per_page=100':
            return self.active
        if url.path == worker.API + '/pulls':
            if parse_qs(url.query).get('head') == ['closure-labs:' + worker.branch_for(CANDIDATE)]:
                return []
            self.assertEqual(parse_qs(url.query), {'state': ['all'], 'base': ['main'], 'per_page': ['2'],
                                                   'head': ['closure-labs:' + self.branch]})
            return self.pulls
        if endpoint == worker.API + '/git/ref/heads/main':
            return {'object': {'sha': self.main_head}}
        if endpoint == worker.API + '/git/ref/heads/' + self.branch:
            self.assertTrue(kwargs['missing'])
            if not git('--git-dir', self.remote, 'for-each-ref', self.ref):
                return None
            return {'ref': self.ref, 'object': {'sha': git('--git-dir', self.remote, 'rev-parse', self.ref)}}
        head = git('--git-dir', self.remote, 'rev-parse', self.ref)
        if endpoint == worker.API + '/compare/' + self.main_head + '...' + head:
            base = git('merge-base', self.main_head, head)
            return {'ahead_by': int(git('rev-list', '--count', base + '..' + head)),
                    'merge_base_commit': {'sha': base},
                    'files': [dict(filename=name, status='modified', sha=git('rev-parse', head + ':' + name))
                              for name in git('diff', '--name-only', base, head).splitlines()]}
        self.assertEqual(endpoint, worker.API + '/git/commits/' + head)
        return {'sha': head, 'tree': {'sha': git('--git-dir', self.remote, 'rev-parse', head + '^{tree}')},
                'parents': [{'sha': value} for value in git('--git-dir', self.remote, 'show', '-s', '--format=%P', head).split()]}

    def command(self, args, **kwargs):
        if args[0] == 'git':
            if args[1] == 'hash-object':
                return subprocess.run(args, input=kwargs['input'], capture_output=True, check=True).stdout
            if 'push' in args:
                self.assertIn('credential.helper=!gh auth git-credential', args)
                self.assertEqual(args[-3:], ['--force-with-lease=' + self.ref + ':',
                                             'https://github.com/' + worker.PROJECT + '.git', 'HEAD:' + self.ref])
                self.pushes.append(self.ref)
                args = [*args[:-2], self.remote, args[-1]]
            return git(*args[1:])
        if args == ['gh', 'api', 'users/cl-decider%5Bbot%5D']:
            return json.dumps(self.pull['user'])
        self.assertEqual(args, ['gh', 'api', worker.API + '/pulls', '--method', 'POST', '--input', '-'])
        self.posts.append(json.loads(kwargs['input']))
        return json.dumps({'html_url': 'https://github.com/' + worker.PROJECT + '/pull/8'})

    def test_pushes_one_scoped_commit_and_opens_a_draft(self):
        worker.main()
        self.assertEqual(self.pushes, [self.ref])
        self.assertEqual(len(self.posts), 1)
        self.assertEqual({key: self.posts[0][key] for key in ('head', 'base', 'draft')},
                         {'head': self.branch, 'base': 'main', 'draft': True})
        self.assertEqual(git('--git-dir', self.remote, 'rev-parse', self.ref + '^'), self.base)
        self.assertEqual(set(git('--git-dir', self.remote, 'diff', '--name-only', self.base, self.ref).splitlines()), set(PATHS))

    def select_branch(self):
        self.branch = worker.staged_proposal(CANDIDATE)[0]
        self.ref = 'refs/heads/' + self.branch
        os.environ['EXPECTED_BRANCH'] = self.branch

    def test_batch_handoff_stages_only_data_and_posts_one_draft_for_all_updates(self):
        Path('sources/foundation.json').write_text(json.dumps({'rev': 'b' * 40}) + '\n')
        for path in ('.tack/pins.lock.json', *worker.LOCKS):
            Path(path).write_text('updated\n')
        with (patch.dict(os.environ, INCLUDE_DAKOTA='true', INCLUDE_FOUNDATION='true', INCLUDE_LOCKS='true'),
              patch.object(worker, 'output') as output):
            worker.batch()
            data = output.call_args.kwargs['bundle']
        git('restore', '--staged', '--worktree', '--source=HEAD', '.')
        with patch.dict(os.environ, FINITE_INPUT_BUNDLE=data):
            worker.stage()
        # Candidate inputs must not overwrite anything the writer executes.
        self.assertEqual(Path('flake.lock').read_text(), 'before\n')
        self.assertEqual(git('show', ':flake.lock'), 'updated')
        previous = self.branch
        self.select_branch()
        self.assertNotEqual(self.branch, previous)
        self.assertRegex(self.branch, r'^fix/dakota-qualification/inputs-[a-f0-9]{64}$')
        worker.main()
        self.assertEqual(len(self.posts), 1)
        self.assertIs(self.posts[0]['draft'], True)
        for text in ('Dakota', 'Foundation', 'devenv'):
            self.assertIn(text, self.posts[0]['body'])

    def test_manual_scope_and_cutover_gate(self):
        with (patch.object(worker, 'output') as output,
              patch.dict(os.environ, GITHUB_EVENT_NAME='workflow_dispatch', DAKOTA_CHANGED='false')):
            for scope, foundation, locks in [('daily', 'true', 'false'), ('all', 'true', 'true'),
                                             ('foundation', 'true', 'false'), ('locks', 'false', 'true')]:
                with self.subTest(scope=scope), patch.dict(os.environ, SCOPE=scope):
                    worker.plan(CANDIDATE, self.base)
                    output.assert_called_once_with(create='true', review_name='', dakota='false',
                                                   foundation=foundation, locks=locks)
                    output.reset_mock()
            for kwargs in [dict(SCOPE='invalid'), dict(SCOPE='locks', FOUNDATION_VERSION='v0.6.0'),
                           dict(REVIEW_REQUESTED='true')]:
                with patch.dict(os.environ, **kwargs), self.assertRaises(ValueError):
                    worker.plan(CANDIDATE, self.base)
            Path('.github/workflows/dakota-ready.yml').unlink()
            worker.plan(CANDIDATE, self.base)
            output.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'cutover'):
                worker.main()

    def test_no_legacy_schedule_or_unprotected_dispatch(self):
        pin = Path(PATHS[0])
        pin.write_text(json.dumps(dict(nativeImage='ghcr.io/closure-labs/finite-gnome')))
        with patch.object(worker, 'output') as output:
            worker.plan(CANDIDATE, self.base)
            output.assert_not_called()
        with patch.dict(os.environ, GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REF_PROTECTED='false'):
            with self.assertRaisesRegex(ValueError, 'protected main'):
                worker.main()

    def test_another_active_candidate_blocks_before_or_after_generation(self):
        self.active = [deepcopy(self.pull)]
        self.active[0]['head']['ref'] = worker.PREFIX + 'other'
        with patch.object(worker, 'output') as output:
            worker.plan(CANDIDATE, self.base)
            output.assert_not_called()
        worker.main()
        self.assertEqual((self.posts, self.pushes), ([], []))
        self.active *= 100
        with self.assertRaisesRegex(ValueError, 'Incomplete open PR'):
            worker.main()

    def test_handoff_rejects_unexpected_partial_and_oversize_inputs(self):
        git('restore', '--staged', '--worktree', '--source=HEAD', '.')
        with patch.object(worker, 'output') as output:
            worker.batch()
            output.assert_not_called()
        for bad in [{}, {'../sibling': 'bad\n'}, {PATHS[0]: 'missing kernel\n'},
                    {'sources/foundation.json': 'no lock\n'}, {'flake.lock': 'missing newline'},
                    {'flake.lock': 'x' * worker.LIMIT + '\n'}]:
            bundle = base64.b64encode(json.dumps(bad).encode()).decode()
            with patch.dict(os.environ, FINITE_INPUT_BUNDLE=bundle), self.assertRaises(ValueError):
                worker.stage()
        Path('devenv.lock').write_text('not selected\n')
        with self.assertRaisesRegex(ValueError, 'selected updates'):
            worker.batch()

    def test_open_or_closed_draft_is_preserved(self):
        for state in ('open', 'closed'):
            with self.subTest(state=state):
                self.pulls = [{**self.pull, 'state': state}]
                worker.main()
        self.assertEqual((self.posts, self.pushes), ([], []))

    def test_trust_review_key_changes_only_with_candidate_or_proposal_inputs(self):
        name = worker.review_name(CANDIDATE)
        self.assertRegex(name, r'^dakota-pin-review-[0-9a-f]{64}$')
        Path('unrelated.txt').write_text('unrelated change\n')
        self.assertEqual(worker.review_name(CANDIDATE), name)
        self.assertNotEqual(worker.review_name(dict(CANDIDATE, digest='sha256:' + 'a' * 64)), name)
        Path(PATHS[1]).write_text('changed trust pin\n')
        self.assertNotEqual(worker.review_name(CANDIDATE), name)

    def test_only_a_live_diagnostic_from_the_protected_update_workflow_defers_work(self):
        name = worker.review_name(CANDIDATE)
        origin = dict(id=91, head_branch='main', head_sha=self.base, repository_id=1293375784,
                      head_repository_id=1293375784)
        entry = dict(name=name, expired=False, size_in_bytes=856, workflow_run=origin)
        run = dict(id=91, head_branch='main', head_sha=self.base, status='completed', conclusion='failure',
                   path='.github/workflows/update-bluefin.yml', event='schedule')
        for item, job in [(entry, run), (entry, dict(run, event='workflow_dispatch')),
                          (dict(entry, name='other'), run), (dict(entry, expired=True), run),
                          (dict(entry, workflow_run=dict(origin, head_repository_id=1)), run),
                          (dict(entry, size_in_bytes=0), run), (entry, dict(run, path='other.yml')),
                          (entry, dict(run, head_sha='e' * 40)), (entry, dict(run, event='pull_request')),
                          (entry, dict(run, conclusion='success'))]:
            with (self.subTest(entry=item, run=job), patch.object(worker, 'get_json', side_effect=[
                    {'artifacts': [item]}, job])):
                expected = 91 if item == entry and job in (run, dict(run, event='workflow_dispatch')) else None
                self.assertEqual(worker.blocked_run(name), expected)

    def test_schedule_deduplicates_a_blocked_digest_and_dispatch_can_remeasure(self):
        output = Path('plan.txt')
        with (patch.object(sys, 'argv', ['dakota_proposal.py', 'plan']),
              patch.dict(os.environ, GITHUB_OUTPUT=str(output)),
              patch.object(worker, 'blocked_run', return_value=94) as prior):
            worker.main()
            self.assertEqual(output.read_text(), 'blocked_run=94\n')
            output.write_text('')
            os.environ['GITHUB_EVENT_NAME'] = 'workflow_dispatch'
            worker.main()
            prior.assert_called_once()
            self.assertIn(f'review_name={worker.review_name(CANDIDATE)}\n', output.read_text())
            self.assertIn('create=true', output.read_text())
        self.assertEqual((self.posts, self.pushes), ([], []))

    def test_ambiguous_or_foreign_history_never_writes(self):
        foreign = deepcopy(self.pull)
        foreign['head']['repo']['full_name'] = 'other/fork'
        for pulls in ([foreign], [self.pull, self.pull]):
            with self.subTest(pulls=pulls), self.assertRaises(ValueError):
                self.pulls = pulls
                worker.main()
        self.assertEqual((self.posts, self.pushes), ([], []))

    def test_stale_main_never_writes(self):
        self.main_head = 'd' * 40
        worker.main()
        self.assertEqual((self.posts, self.pushes), ([], []))

    def test_retry_after_an_unrelated_main_commit_keeps_the_original_head(self):
        worker.main()
        head = git('rev-parse', 'HEAD')
        git('reset', '--mixed', self.base)
        Path('unrelated.txt').write_text('unrelated change\n')
        git('add', 'unrelated.txt')
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test', 'commit', '-m', 'unrelated')
        os.environ['GITHUB_SHA'] = self.main_head = git('rev-parse', 'HEAD')
        git('add', '--', *PATHS)
        self.posts.clear()
        self.pushes.clear()
        worker.main()
        self.assertEqual((len(self.posts), self.pushes), (1, []))
        self.assertEqual(git('--git-dir', self.remote, 'rev-parse', self.ref), head)

    def test_candidate_with_a_different_generated_digest_never_writes(self):
        path = Path(PATHS[0])
        pin = json.loads(path.read_text())
        path.write_text(json.dumps({**pin, 'digest': 'sha256:' + 'd' * 64}))
        git('add', '--', *PATHS)
        with self.assertRaisesRegex(ValueError, 'authenticated observation'):
            worker.main()
        self.assertEqual((self.posts, self.pushes), ([], []))

    def test_explicit_importer_change_is_visible_on_the_draft(self):
        measured = 'c' * 64
        with patch.dict(os.environ, GITHUB_EVENT_NAME='workflow_dispatch', DAKOTA_REVIEWED_BOOTC=measured):
            lock = dict(bootcSha256=measured, bootcVersion='bootc 1.17.6', sourceDigest=CANDIDATE['digest'])
            Path(PATHS[1]).write_text(json.dumps(dict(lock, bootcSha256='b' * 64)))
            git('add', '--', *PATHS)
            with self.assertRaisesRegex(ValueError, 'Generated importer'):
                worker.main()
            self.assertEqual((self.posts, self.pushes), ([], []))
            Path(PATHS[1]).write_text(json.dumps(lock))
            git('add', '--', *PATHS)
            self.select_branch()
            worker.main()
        self.assertIs(self.posts[0]['draft'], True)
        self.assertIn(measured, self.posts[0]['body'])
        self.assertIn('bootc 1.17.6', self.posts[0]['body'])

    def test_unexpected_tracked_diff_is_rejected(self):
        Path('unrelated.txt').write_text('unreviewed change\n')
        git('add', 'unrelated.txt')
        with self.assertRaisesRegex(ValueError, 'proposal diff'):
            worker.main()
        self.assertEqual((self.posts, self.pushes), ([], []))

    def test_only_an_identical_interrupted_push_can_resume(self):
        # Model the remote state left after Git accepts the push and the PR post is lost.
        git('add', '--', *PATHS)
        git('-c', 'user.name=cl-decider[bot]', '-c', 'user.email=123+cl-decider[bot]@users.noreply.github.com',
            'commit', '-m', 'sources: qualify Dakota ' + CANDIDATE['release'] + ' for Finite GNOME')
        candidate = git('rev-parse', 'HEAD')
        git('push', self.remote, 'HEAD:' + self.ref)
        git('reset', '--mixed', self.base)
        git('add', '--', *PATHS)
        worker.main()
        self.assertEqual((len(self.posts), self.pushes), (1, []))
        Path(PATHS[1]).write_text('different bytes\n')
        git('add', '--', *PATHS)
        with self.assertRaisesRegex(ValueError, 'Staged Finite inputs'):
            worker.main()
        git('restore', '--staged', '--worktree', '--source=' + candidate, '--', PATHS[1])
        # Same tree, different parent must also fail.
        wrong = git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
                    'commit-tree', candidate + '^{tree}', '-p', candidate, '-m', 'unexpected extra commit')
        git('push', self.remote, wrong + ':' + self.ref)
        with self.assertRaisesRegex(ValueError, 'different Dakota branch'):
            worker.main()
        self.assertEqual((len(self.posts), self.pushes), (1, []))


if __name__ == '__main__':
    unittest.main()
