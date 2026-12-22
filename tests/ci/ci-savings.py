#!/usr/bin/env python3
"""CI cost controls retain full checks and publication authority boundaries."""
import importlib.util
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which('bash')


def workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text())


class Savings(unittest.TestCase):
    def test_documentation_install_only_requests_missing_tools(self):
        command = next(step['run'] for step in workflow('build')['jobs']['docs']['steps']
                       if step.get('name') == 'Install documentation check tools')
        for present in ((), ('rg',), ('file',), ('rg', 'file')):
            with self.subTest(present=present), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for name in (*present, 'sudo'):
                    path = root / name
                    path.write_text('#!' + BASH + '\nprintf "%s\\n" "$*" >> "$INSTALL_LOG"\n' if name == 'sudo' else '#!' + BASH + '\nexit 0\n')
                    path.chmod(0o755)
                log = root / 'commands'
                subprocess.run([BASH, '-e', '-c', command], check=True,
                               env={**os.environ, 'PATH': directory, 'INSTALL_LOG': str(log)})
                missing = [package for executable, package in (('rg', 'ripgrep'), ('file', 'file')) if executable not in present]
                self.assertEqual(log.read_text().splitlines() if log.exists() else [],
                                 ['apt-get update', 'apt-get install --no-install-recommends -y ' + ' '.join(missing)] if missing else [])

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
