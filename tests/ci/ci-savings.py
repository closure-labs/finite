#!/usr/bin/env python3
"""CI cost controls retain full checks and publication authority boundaries."""
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / 'scripts/ci/repository-check.py'


def workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text())


class Savings(unittest.TestCase):
    def test_repository_checks_require_no_package_or_image_setup(self):
        command = 'python3 -I scripts/ci/repository-check.py'
        docs = workflow('build')['jobs']['impact']['steps']
        self.assertEqual([s['uses'].split('@')[0] for s in docs if 'uses' in s], ['actions/checkout'])
        check = next(s for s in docs if s.get('run') == command)
        self.assertNotIn('if', check)
        self.assertFalse(check.get('continue-on-error'))
        steps = workflow('update-bluefin')['jobs']['dakota-proposal']['steps']
        validate = next(step for step in steps if step.get('name') == 'Validate generated text')
        self.assertEqual(validate['run'], command + ' --text-only')
        self.assertEqual(validate['if'], "steps.plan.outputs.create == 'true'")
        self.assertNotIn('image-tools', str(steps))

    def test_repository_checks_cover_git_paths_text_and_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def check(*options):
                return subprocess.run([sys.executable, '-I', CHECKER, *options],
                                      cwd=root, capture_output=True, text=True)

            self.assertNotEqual(check().returncode, 0)
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            self.assertNotEqual(check().returncode, 0)
            (root / 'existing.md').write_text('# Title\n')
            subprocess.run(['git', 'add', 'existing.md'], cwd=root, check=True)
            (root / '.gitignore').write_text('ignored\nexisting.md\n')
            (root / 'ignored').write_bytes(b'ignored \r')
            (root / 'binary').write_bytes(b'\x00 \r')
            (root / 'symlink').symlink_to('ignored')
            path = root / 'folder' / '-name with\na newline.md'
            path.parent.mkdir()
            path.write_text('[ok](../existing.md#title) [section](#title) [url](https://example.org)\n')
            self.assertEqual(check().returncode, 0)
            path.write_text('[bad](missing.md#section)\n')
            self.assertEqual(check('--text-only').returncode, 0)
            self.assertIn('missing local link target', check().stderr)
            path.write_text('[outside](../../)\n')
            self.assertIn('outside checkout', check().stderr)
            path.write_text('valid\n')
            (root / 'existing.md').unlink()
            self.assertEqual(check().returncode, 0)
            for ending, message in ((b' \n', 'trailing whitespace'), (b'\t\n', 'trailing whitespace'),
                                    (b'\r\n', 'carriage return'), (b'', 'missing final newline')):
                with self.subTest(ending=ending):
                    (root / 'existing.md').write_bytes(b'private fixture' + ending)
                    result = check('--text-only')
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(message, result.stderr)
                    self.assertNotIn('private fixture', result.stderr)

    def test_health_monitor_runs_only_on_schedule_or_request(self):
        data = workflow('delivery-health')
        triggers = data.get('on', data.get(True))
        self.assertEqual(triggers, {'schedule': [{'cron': '47 */6 * * *'}], 'workflow_dispatch': None})
        self.assertEqual(set(data['jobs']), {'reconcile'})
        guard = data['jobs']['reconcile']['if']
        self.assertIn("github.repository == 'closure-labs/finite'", guard)
        self.assertIn("github.ref == 'refs/heads/main'", guard)
        self.assertIn("vars.FINITE_REVIEW_APP_ID != ''", guard)
        self.assertNotIn('github.event_name', guard)
        steps = data['jobs']['reconcile']['steps']
        self.assertEqual(sum(s.get('uses') == '$/.github/actions/setup-nix' for s in steps), 1)
        token, = [s for s in steps if s.get('uses') == '$/.github/actions/review-app-token']
        self.assertEqual(yaml.safe_load(token['with']['permissions']),
                         {'contents': 'read', 'pull-requests': 'read', 'actions': 'read', 'issues': 'write'})
        audit = next(s for s in steps if s.get('run') == 'python3 scripts/ci/decision-health.py')
        self.assertEqual(audit['env']['GH_TOKEN'], '${{ steps.review-token.outputs.token }}')
        self.assertFalse(audit.get('continue-on-error'))
        self.assertNotIn('scripts/ci/delivery-health.py', str(steps))

    def test_bounded_cache_does_not_repack_per_source_revision_or_allow_pr_writes(self):
        action = yaml.safe_load((ROOT / '.github/actions/setup-nix/action.yml').read_text())
        cache = next(s for s in action['runs']['steps'] if s.get('id') == 'store-cache')['with']
        self.assertIn('nix-checks-v3-', cache['primary-key'])
        self.assertNotIn('github.sha', cache['primary-key'])
        self.assertEqual(cache['gc-max-store-size-linux'], '1G')
        self.assertIn("github.ref == 'refs/heads/main'", cache['save'])
        self.assertNotIn("github.event_name == 'pull_request'", cache['save'])
        self.assertTrue(cache['restore-prefixes-first-match'].startswith('nix-checks-v3-'))

    def test_main_pushes_leave_actions_cache_cleanup_to_the_schedule(self):
        data = workflow('cache-maintenance')
        triggers = data.get('on', data.get(True))
        self.assertEqual(set(triggers), {'schedule', 'workflow_dispatch', 'workflow_run'})
        self.assertEqual(triggers['schedule'], [{'cron': '19 */6 * * *'}])
        prune = data['jobs']['prune']
        self.assertIn("github.repository == 'closure-labs/finite'", prune['if'])
        self.assertIn("github.ref == 'refs/heads/main'", prune['if'])
        self.assertIn("github.ref_protected", prune['if'])
        self.assertIn("github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'", prune['if'])
        self.assertNotIn('workflow_run', prune['if'])
        self.assertEqual(prune['permissions'], {'contents': 'read', 'actions': 'write'})
        self.assertEqual(prune['steps'][-1]['run'], 'python3 scripts/ci/prune-ci-caches.py --apply')
        self.assertIn("github.event_name == 'workflow_run' &&", data['jobs']['publish']['if'])

    def test_only_eligible_jobs_compete_for_their_own_maintenance_lock(self):
        data = workflow('cache-maintenance')
        self.assertNotIn('concurrency', data)
        groups = {'prune': 'finite-cache-maintenance', 'publish': 'finite-cache-publish'}
        self.assertEqual(set(data['jobs']), set(groups))
        for job, group in groups.items():
            with self.subTest(job=job):
                self.assertEqual(data['jobs'][job]['concurrency'], {'group': group, 'cancel-in-progress': False})

    def test_cache_publication_requires_registered_source_and_protected_branch(self):
        data = workflow('cache-maintenance')
        self.assertEqual(data[True]['workflow_run'], {
            'workflows': [workflow('build')['name']], 'branches': ['main'], 'types': ['completed']})
        publish = data['jobs']['publish']
        self.assertIn("github.event.workflow_run.path == '.github/workflows/build.yml'", publish['if'])
        self.assertIn('github.ref_protected', publish['if'])
        self.assertEqual(publish['steps'][0]['with']['ref'], '${{ github.event.workflow_run.head_sha }}')
        writers = ('runtime-cache', 'bootc-cache', 'libcamera-cache')
        credential_users = {path.stem for path in (ROOT / '.github/workflows').iterdir()
                            if path.suffix in ('.yml', '.yaml') and 'CACHIX_AUTH_TOKEN' in path.read_text()}
        self.assertEqual(credential_users, {'cache-maintenance', *writers})
        for name in writers:
            with self.subTest(workflow=name):
                data = workflow(name)
                cache = data['jobs']['cache']
                self.assertIn('github.ref_protected', cache['if'])
                self.assertIn('scripts/ci/prepare-cache-uploader.sh', data[True]['push']['paths'])
                prepare, upload = cache['steps'][-2:]
                self.assertEqual(prepare['run'], 'bash scripts/ci/prepare-cache-uploader.sh')
                self.assertEqual(prepare['if'], upload['if'])
                self.assertNotIn('secrets.', str(cache['steps'][:-1]))
                self.assertNotIn('secrets.', str(data['jobs']['verify']))


if __name__ == '__main__':
    unittest.main()
