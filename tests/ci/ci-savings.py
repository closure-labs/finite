#!/usr/bin/env python3
"""CI cost controls retain full checks and publication authority boundaries."""
import importlib.util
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
        docs = workflow('build')['jobs']['docs']['steps']
        self.assertTrue(docs[0]['uses'].startswith('actions/checkout@'))
        self.assertEqual([step.get('run') for step in docs[1:]], [command])
        for name in ('update-flake-lock', 'update-foundation'):
            steps = next(iter(workflow(name)['jobs'].values()))['steps']
            validate = next(step for step in steps if step.get('name') == 'Validate generated text')
            self.assertEqual(validate['run'], command + ' --text-only')
            self.assertIn(".outputs.changed == 'true'", validate['if'])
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
        token = next(s for s in steps if s.get('id') == 'health-token')['with']
        self.assertTrue(all(line.endswith(': read') for line in token['permissions'].splitlines()))
        health = next(s for s in steps if s.get('id') == 'health')
        self.assertEqual(health['env']['GH_TOKEN'], '${{ steps.health-token.outputs.token }}')
        self.assertTrue(health['continue-on-error'])
        self.assertNotIn('preparation', {step.get('id') for step in steps})
        audit = next(s for s in steps if s.get('id') == 'decision-health')
        self.assertIn('always()', audit['if'])
        self.assertTrue(audit['continue-on-error'])
        self.assertEqual(steps[-1]['if'], 'always()')

    def test_signer_never_receives_full_products_and_keeps_environment_gate(self):
        jobs = workflow('build')['jobs']
        data = {role: jobs['release-' + role] for role in ('prepare', 'sign', 'publish')}
        self.assertEqual(data['sign']['environment'], 'release')
        request = [s for s in data['prepare']['steps'] if s.get('uses', '').startswith('actions/upload-artifact@')]
        self.assertEqual(len(request), 3, 'Preparation retains identity, signing evidence and failure diagnostics')
        self.assertEqual(request[1]['with']['path'], '.bluebuild/release-signing-request/')
        self.assertEqual(request[2]['if'], 'failure()')
        self.assertNotIn('/signed/', request[2]['with']['path'])
        self.assertNotIn('/transport/', request[2]['with']['path'])
        for phase in ('sign', 'publish'):
            download = next(s for s in data[phase]['steps'] if ' download ' in s.get('run', ''))
            self.assertIn('--metadata-only', download['run'])
            self.assertEqual(download['env']['ARTIFACT_READ_TOKEN'], '${{ github.token }}')
        signing = next(s for s in data['sign']['steps'] if 'release-signing --' in s.get('run', ''))
        self.assertIn('--metadata-only', signing['run'])
        self.assertTrue(any(' check --metadata-only ' in s.get('run', '') for s in data['sign']['steps']))

    def test_bounded_cache_does_not_repack_per_source_revision_or_allow_pr_writes(self):
        action = yaml.safe_load((ROOT / '.github/actions/setup-nix/action.yml').read_text())
        cache = next(s for s in action['runs']['steps'] if s.get('id') == 'store-cache')['with']
        self.assertIn('nix-checks-v3-', cache['primary-key'])
        self.assertIn("inputs.cache-mode == 'baseline'", cache['primary-key'])
        self.assertNotIn('github.sha', cache['primary-key'].split("|| format('nix-checks-v3-")[1])
        self.assertEqual(cache['gc-max-store-size-linux'], "${{ inputs.cache-mode != 'baseline' && '1G' || '' }}")
        self.assertIn("github.ref == 'refs/heads/main'", cache['save'])
        self.assertNotIn("github.event_name == 'pull_request'", cache['save'])
        self.assertIn('nix-store-v2-', cache['restore-prefixes-first-match'])

    def test_main_pushes_leave_actions_cache_cleanup_to_the_schedule(self):
        data = workflow('cache-maintenance')
        triggers = data.get('on', data.get(True))
        self.assertEqual(set(triggers), {'schedule', 'workflow_dispatch', 'workflow_run'})
        self.assertEqual(triggers['schedule'], [{'cron': '19 */6 * * *'}])
        prune = data['jobs']['prune']
        self.assertEqual(' '.join(prune['if'].split()), (
            "github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main' && "
            "(github.event_name == 'schedule' || github.event_name == 'workflow_dispatch' || "
            "(github.event_name == 'workflow_run' && "
            "github.event.workflow_run.path == '.github/workflows/build.yml' && "
            "github.event.workflow_run.head_repository.full_name == github.repository && "
            "github.event.workflow_run.head_branch == 'main' && "
            "(github.event.workflow_run.event == 'schedule' || github.event.workflow_run.event == 'workflow_dispatch')))"))
        self.assertEqual(prune['permissions'], {'contents': 'read', 'actions': 'write'})
        self.assertEqual(prune['steps'][-1]['run'], 'python3 scripts/ci/prune-ci-caches.py --apply')
        self.assertIn("github.event_name == 'workflow_run' &&", data['jobs']['publish']['if'])

    def test_only_eligible_jobs_compete_for_their_own_maintenance_lock(self):
        data = workflow('cache-maintenance')
        self.assertNotIn('concurrency', data)
        groups = {'prune': 'finite-cache-maintenance', 'publish': 'finite-cache-publish',
                  'iso-prune': 'finite-qualified-iso-retention'}
        self.assertEqual(set(data['jobs']), set(groups))
        for job, group in groups.items():
            with self.subTest(job=job):
                self.assertEqual(data['jobs'][job]['concurrency'], {'group': group, 'cancel-in-progress': False})

    def test_iso_cleanup_only_follows_successful_build_dispatches_or_manual_maintenance(self):
        data = workflow('cache-maintenance')
        triggers = data.get('on', data.get(True))
        self.assertIn('workflow_dispatch', triggers)
        self.assertEqual(triggers['workflow_run'], {
            'workflows': ['Build Finite'], 'branches': ['main'], 'types': ['completed']})
        cleanup = data['jobs']['iso-prune']
        self.assertEqual(' '.join(cleanup['if'].split()), (
            "github.repository == 'closure-labs/finite' && github.ref == 'refs/heads/main' && "
            "vars.FINITE_QUALIFIED_ISO_PRESERVATION == 'true' && "
            "(github.event_name == 'workflow_dispatch' || "
            "(github.event_name == 'workflow_run' && "
            "github.event.workflow_run.path == '.github/workflows/build.yml' && "
            "github.event.workflow_run.head_repository.full_name == github.repository && "
            "github.event.workflow_run.head_branch == 'main' && "
            "github.event.workflow_run.event == 'workflow_dispatch' && "
            "github.event.workflow_run.conclusion == 'success' && "
            "github.event.workflow_run.display_title != 'Build Finite [target:finite-native]' && "
            "github.event.workflow_run.display_title != 'Build Finite [target:finite-native-dev]' && "
            "github.event.workflow_run.display_title != 'Build Finite [target:checks-only]'))"))
        self.assertIn("format(' [target:{0}]', inputs.target)", workflow('build')['run-name'])
        self.assertEqual(cleanup['steps'][-1]['run'], 'python3 scripts/bluebuild/prune-qualified-isos.py --apply')

    def test_v2_fallback_is_retired_only_after_two_bounded_dependency_generations(self):
        spec = importlib.util.spec_from_file_location('cache_retention_fixture', ROOT / 'tests/ci/prune-ci-caches.py')
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        old = [fixture.cache(i) for i in (1, 2)]
        def bounded(i, ref='refs/heads/main'):
            return dict(fixture.cache(i, ref=ref), key='nix-checks-v3-Linux-X64-' + f'{i:064x}')
        self.assertEqual(fixture.prune.deletions(old + [bounded(3)]), [])
        self.assertEqual(fixture.prune.deletions(old + [bounded(3), bounded(4, 'refs/pull/1/merge')]), [])
        self.assertEqual([x['id'] for x in fixture.prune.deletions(old + [bounded(3), bounded(4), bounded(5)])], [1, 2, 3])


if __name__ == '__main__':
    unittest.main()
