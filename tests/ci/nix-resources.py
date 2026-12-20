#!/usr/bin/env python3
"""Resource sizing, applied configuration and workflow setup coverage."""
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('resources', ROOT / 'scripts/ci/nix-resources.py')
resources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resources)


class Resources(unittest.TestCase):
    def test_runner_sizes_use_cpu_without_multiplying_threads(self):
        for cpus, gib, expected in [(4, 16, (4, 1, 4)), (2, 8, (2, 1, 2)),
                                    (16, 64, (16, 1, 16)), (16, 16, (5, 3, 7)),
                                    (2, 4, (1, 2, 1)), (1, 1, (1, 1, 1))]:
            with self.subTest(cpus=cpus, gib=gib):
                value = resources.budget(cpus, gib * resources.GIB)
                self.assertEqual(tuple(value.values()), expected)
                self.assertLessEqual(value['max-jobs'] * value['cores'], cpus)

    def test_nested_cgroup_and_ancestor_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc, group = root / 'proc', root / 'cgroup'
            (proc / 'self').mkdir(parents=True)
            (group / 'job').mkdir(parents=True)
            (proc / 'meminfo').write_text('MemTotal: 67108864 kB\n')
            (proc / 'self/cgroup').write_text('0::/job\n')
            (group / 'cpu.max').write_text('400000 100000\n')
            (group / 'memory.max').write_text(str(8 * resources.GIB))
            (group / 'job/cpu.max').write_text('200000 100000\n')
            (group / 'job/memory.max').write_text('max\n')
            with patch.object(resources.os, 'sched_getaffinity', return_value=set(range(16))):
                self.assertEqual(resources.detect(proc, group), (2, 8 * resources.GIB))

    def test_native_qualification_caps_setup_on_a_larger_runner(self):
        for cpus, cores in ((4, 2), (1, 1)):
            self.assertEqual(resources.budget(cpus, 16 * resources.GIB, 'native-qualification'),
                             {'max-jobs': 1, 'cores': cores, 'eval-cores': cores})
        with self.assertRaisesRegex(ValueError, 'Unknown Nix resource mode'):
            resources.budget(4, 16 * resources.GIB, 'typo')
        workflow = yaml.safe_load((ROOT / '.github/workflows/native-iso-validation.yml').read_text())
        steps = workflow['jobs']['media']['steps']
        setup = next(step for step in steps if step.get('uses') == '$/.github/actions/setup-nix')
        self.assertEqual(setup['with']['resource-mode'], 'native-qualification')
        self.assertTrue(any('watch-memory.py python3 scripts/ci/vm_tools.py' in step.get('run', '') for step in steps))

    def test_native_qualification_parallelism_keeps_per_runner_limits(self):
        workflows = ROOT / '.github/workflows'
        lifecycle_jobs = yaml.safe_load((workflows / 'native-lifecycle-validation.yml').read_text())['jobs']
        migration_jobs = yaml.safe_load((workflows / 'native-migration-rehearsal.yml').read_text())['jobs']
        producers = yaml.safe_load((workflows / 'native-qualification-inputs.yml').read_text())['jobs']
        lifecycle = lifecycle_jobs['lifecycle']
        self.assertEqual(lifecycle['strategy']['max-parallel'], 2)
        self.assertEqual(lifecycle['strategy']['matrix']['profile'], ['finite-native', 'finite-native-dev'])
        for jobs, consumer in ((lifecycle_jobs, 'lifecycle'), (migration_jobs, 'rehearsal')):
            self.assertEqual(jobs['inputs']['uses'], '$/.github/workflows/native-qualification-inputs.yml')
            self.assertEqual(jobs[consumer]['needs'], 'inputs')
            self.assertTrue(any(step.get('uses') == '$/.github/actions/stage-native-qualification'
                                for step in jobs[consumer]['steps']))
        for job in (producers['payload'], lifecycle, migration_jobs['rehearsal']):
            steps = job['steps']
            setup = next(step for step in steps if step.get('uses') == '$/.github/actions/setup-nix')
            self.assertEqual(setup['with']['resource-mode'], 'native-qualification')
            if job is producers['payload']:
                shared = next(step for step in steps if step.get('uses') == '$/.github/actions/materialize-image-payload')
                self.assertEqual(shared['with']['native'], 'true')
                steps = yaml.safe_load((ROOT / '.github/actions/materialize-image-payload/action.yml').read_text())['runs']['steps']
            self.assertTrue(any('watch-memory.py' in step.get('run', '') for step in steps))
        self.assertNotIn('needs', producers['payload'])
        self.assertNotIn('needs', producers['runtime'])
        runtime_steps = producers['runtime']['steps']
        self.assertTrue(any('watch-memory.py python3 scripts/bluebuild/stage-bootc-runtime.py' in step.get('run', '')
                            for step in runtime_steps))

    def test_verify_rejects_ignored_settings_and_wrong_client(self):
        value = resources.budget(4, 16 * resources.GIB)
        config = {name: {'value': setting} for name, setting in value.items()}
        config['experimental-features'] = {'value': ['parallel-eval']}
        with patch.object(resources.subprocess, 'check_output', side_effect=['nix (Determinate Nix 3.22.2)', json.dumps(config)]):
            resources.verify(value, 'nix')
        config['cores']['value'] = 0
        with patch.object(resources.subprocess, 'check_output', side_effect=['nix (Determinate Nix 3.22.2)', json.dumps(config)]):
            with self.assertRaisesRegex(ValueError, 'cores'):
                resources.verify(value, 'nix')
        with patch.object(resources.subprocess, 'check_output', return_value='nix 2.35'):
            with self.assertRaisesRegex(ValueError, 'Determinate'):
                resources.verify(value, 'nix')

    def test_all_host_nix_jobs_install_before_use(self):
        for path in (ROOT / '.github/workflows').glob('*.yml'):
            document = yaml.safe_load(path.read_text())
            for name, job in document.get('jobs', {}).items():
                installed = False
                for step in job.get('steps', []):
                    uses = step.get('uses', '')
                    if uses == '$/.github/actions/setup-nix' or uses.startswith('DeterminateSystems/determinate-nix-action@'):
                        installed = True
                    command = step.get('run', '')
                    if re.search(r'\bnix\s+(shell|develop|build|eval|run)\b', command) or 'scripts/ci/nix-checks.py' in command:
                        with self.subTest(workflow=path.name, job=name):
                            self.assertTrue(installed)
                # The setup condition must cover the conditional reconcile step.
                if path.name == 'build.yml' and name == 'impact':
                    setup = next(s for s in job['steps'] if s.get('uses') == '$/.github/actions/setup-nix')
                    self.assertIn('inputs.reconcile', setup['if'])
                    self.assertIn("github.event_name == 'workflow_dispatch'", setup['if'])

    def test_shared_setup_budget_order(self):
        action = yaml.safe_load((ROOT / '.github/actions/setup-nix/action.yml').read_text())['runs']['steps']
        for steps in (action,):
            detect = next(i for i, step in enumerate(steps) if step.get('run') == 'python3 scripts/ci/nix-resources.py')
            install = next(i for i, step in enumerate(steps) if step.get('uses', '').startswith('DeterminateSystems/determinate-nix-action@'))
            verify = next(i for i, step in enumerate(steps) if step.get('run') == 'python3 scripts/ci/nix-resources.py --verify')
            self.assertLess(detect, install)
            self.assertLess(install, verify)
            for setting in ('max-jobs', 'cores', 'eval-cores'):
                self.assertIn('${{ steps.resources.outputs.' + setting + ' }}', steps[install]['with']['extra-conf'])


if __name__ == '__main__':
    unittest.main()
