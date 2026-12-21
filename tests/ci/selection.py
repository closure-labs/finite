#!/usr/bin/env python3
"""Exercise change selection and failure propagation at CI boundaries."""
import contextlib
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import impact
import gate
import payloads
import image_identity


class Selection(unittest.TestCase):
    def test_reviewed_host_inputs_skip_images_but_unknown_inputs_remain_conservative(self):
        for path in image_identity.QUALIFICATION_ONLY:
            with self.subTest(path=path):
                self.assertEqual(impact.classify([path]), {'checks': True, 'nix': False, 'profiles': []})
        for path in ('scripts/bluebuild/new-host-helper.py', 'files/installer/new-hook',
                     '.github/actions/new-action/action.yml'):
            self.assertEqual(impact.classify([path])['profiles'], sorted(impact.PROFILES))
        mixed = impact.classify(['scripts/bluebuild/unlock-vm.py', 'files/system/shipped-file'])
        self.assertEqual(mixed['profiles'], sorted(impact.PROFILES))
        self.assertTrue(mixed['checks'])

    def test_bluebuild_pins_and_overlay_select_all_image_profiles(self):
        for path in ('scripts/bluebuild/build-inputs.py', 'sources/bluebuild-modules.json',
                     'sources/bluebuild-modules.pub', 'sources/bluebuild-nushell.pub'):
            with self.subTest(path=path):
                self.assertEqual(impact.product_plan([path]), {
                    'checks': True, 'nix': False, 'profiles': sorted(image_identity.PRODUCTS),
                })

    def test_host_scanners_keep_source_checks_without_os_assembly(self):
        for path in impact.HOST_SCANNER_ONLY:
            with self.subTest(path=path):
                self.assertEqual(impact.classify([path]), {'checks': True, 'nix': False, 'profiles': []})
        for path in ('.github/actions/setup-gitleaks/new-helper.sh',
                     'scripts/ci/new-scanner.py', '.github/security/new-policy.json',
                     'files/system/etc/changed.conf'):
            self.assertEqual(impact.classify([*impact.HOST_SCANNER_ONLY, path])['profiles'], sorted(impact.PROFILES))
        self.assertEqual(impact.classify([*impact.HOST_SCANNER_ONLY, '.github/workflows/image.yml'])['profiles'],
                         sorted(impact.PROFILES))
        self.assertEqual(impact.classify([*impact.HOST_SCANNER_ONLY, 'recipes/finite-dev.yml'])['profiles'], ['finite-dev'])
        self.assertEqual(impact.classify([*impact.HOST_SCANNER_ONLY, 'flake.lock']),
                         {'checks': True, 'nix': True, 'profiles': []})

    def test_native_console_harness_keeps_source_checks_without_default_image_builds(self):
        harness = [
            'scripts/native-installer/qualify-iso.py',
            'scripts/native-installer/qualify-production.py',
        ]
        self.assertEqual(impact.classify(harness), {'checks': True, 'nix': False, 'profiles': []})
        self.assertEqual(impact.classify([*harness, 'recipes/finite-dev.yml'])['profiles'], ['finite-dev'])

    def test_dakota_pilot_keeps_source_checks_and_shared_image_selection(self):
        pilot = 'scripts/dakota/provisioning-payload.nix'
        for path in impact.DAKOTA_PILOT_ONLY:
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file())
                self.assertEqual(impact.product_plan([path]), {'checks': True, 'nix': True, 'profiles': []})
        webcam = 'scripts/dakota/xps9350-webcam/install.sh'
        self.assertEqual(impact.product_plan([webcam]), {'checks': True, 'nix': True, 'profiles': []})
        for path in ('scripts/dakota/unknown-helper.sh', 'files/system/usr/lib/finite/nix',
                     'scripts/bluebuild/seal-native.py', 'lib/image-payload.nix',
                     'sources/determinate-nix.json', 'recipes/finite-dev.yml'):
            with self.subTest(path=path):
                ordinary = impact.product_plan([path])
                self.assertEqual(impact.product_plan([path, pilot]), {**ordinary, 'nix': True})

    def test_dakota_layer_and_uki_do_not_force_legacy_builds(self):
        layers = [
            'experiments/dakota-foundation/native/' + name for name in (
                'build-hook.conf', 'finite-nix-prepare-executables', 'finite-nix-prepare.service',
                'finite-user-manager', 'nix-client', 'nix.mount', 'require-nix-prepare.conf',
            )
        ] + [
            'experiments/dakota-foundation/uki/10-dakota-uki.toml',
            'experiments/dakota-foundation/uki/Containerfile.xps9350',
            'experiments/dakota-foundation/uki/apparmor.nix',
            'files/dakota/apparmor/10-snap-confine.conf',
            'files/dakota/apparmor/20-foundation-apparmor.toml',
            'files/dakota/apparmor/foundation-dakota-apparmor-verify',
        ]
        docs = ['experiments/dakota-foundation/procfs.md', 'files/dakota/branding/README.md',
                'files/dakota/apparmor/LICENSE', 'files/dakota/apparmor/NOTICE']
        self.assertEqual(impact.product_plan(docs), {'checks': True, 'nix': False, 'profiles': []})
        for path in layers:
            with self.subTest(path=path):
                self.assertEqual(impact.product_plan([path]), {'checks': True, 'nix': True, 'profiles': []})
        mixed = [*layers, *docs, 'recipes/finite-dev.yml']
        self.assertEqual(impact.product_plan(mixed), {'checks': True, 'nix': True, 'profiles': ['finite-dev']})
        for path in ('experiments/dakota-foundation/native/new-input', 'files/system/etc/shared'):
            self.assertEqual(impact.product_plan([*mixed, path])['profiles'], sorted(image_identity.PRODUCTS))
        shared = impact.product_plan([*layers, 'scripts/bluebuild/dakota_uki.py'])
        self.assertEqual(shared['profiles'], sorted(image_identity.NATIVE_PRODUCTS))

    def test_scanner_dependencies_remain_host_only(self):
        allowed = {('incoming-secret-scan.yml', 'scan'),
                   ('finding-id-fixtures.yml', 'fixtures'),
                   ('repository-secret-history.yml', 'history')}
        needle = '.github/actions/setup-gitleaks'
        for path in (ROOT/'.github/workflows').glob('*.yml'):
            value = yaml.safe_load(path.read_text())
            for name, job in value.get('jobs', {}).items():
                if 'incoming-secret-scan.yml' in job.get('uses', ''):
                    self.assertEqual((path.name, name), ('build.yml', 'repository-secrets'))
                    self.assertNotIn('secrets', job)
                if needle in str(job):
                    self.assertIn((path.name, name), allowed)
                    permissions = job.get('permissions', value.get('permissions', {}))
                    self.assertTrue(all(v == 'read' for v in permissions.values()))
        for path in (ROOT/'.github/actions').rglob('*'):
            if path.is_file() and path.parent.name != 'setup-gitleaks':
                self.assertNotIn(needle.encode(), path.read_bytes(), str(path))
        markers = [Path(p).stem.encode() for p in impact.HOST_SCANNER_ONLY if p.endswith('.py')]
        for base in ('files', 'recipes'):
            for path in (ROOT/base).rglob('*'):
                if path.is_file() and not path.is_symlink():
                    data = path.read_bytes()
                    self.assertFalse(any(marker in data for marker in markers), str(path))
        payload = (ROOT/'lib/image-payload.nix').read_bytes()
        self.assertFalse(any(marker in payload for marker in markers))

    def test_shared_and_family_specific_product_selection(self):
        common = set(image_identity.PRODUCTS)
        native = set(image_identity.NATIVE_PRODUCTS)
        cases = {
            'recipes/shared/base.yml': common,
            'files/system/usr/libexec/finite/example': common,
            'recipes/finite-dev.yml': {'finite-dev'},
            'recipes/finite-native-dev.yml': {'finite-native-dev'},
            '.github/workflows/build.yml': native,
            '.github/workflows/image.yml': common,
            '.github/workflows/native-production-validation.yml': set(),
            'scripts/native-installer/validation-guest.py': native,
            'scripts/native-installer/qualify-production.py': native,
            'scripts/ci/new-unclassified-helper.py': common,
        }
        for path in image_identity.NATIVE_ONLY:
            cases[path] = native
        for path, expected in cases.items():
            with self.subTest(path=path):
                plan = impact.product_plan([path])
                self.assertEqual(set(plan['profiles']), expected)
                self.assertTrue(plan['checks'])
        mixed = ['scripts/native-installer/validation-guest.py', 'recipes/finite-dev.yml']
        self.assertEqual(set(impact.product_plan(mixed)['profiles']), native | {'finite-dev'})
        for pin in ('.github/workflows/image.yml', '.github/workflows/native-production-validation.yml'):
            self.assertEqual(impact.product_plan([pin], {pin})['profiles'], [])
        shipped = 'files/system/etc/example'
        self.assertEqual(set(impact.product_plan([shipped], {shipped})['profiles']), common)

    def test_checkout_workflow_selects_native_only_if_producers_change(self):
        workflow = ('env: {BOOT: one}\njobs:\n  native-root: {uses: image.yml}\n'
                    '  native-seal: {steps: [{run: seal}]}\n  publish: {steps: [{run: upload}]}\n')
        base, head = 'a' * 40, 'b' * 40
        event = {'before': base, 'after': head}
        path = image_identity.NATIVE_BUILD
        for edited, selected in ((workflow.replace('run: upload', 'run: release'), False),
                                 (workflow + '# formatting\n', False),
                                 (workflow.replace('BOOT: one', 'BOOT: two'), True),
                                 (workflow.replace('run: seal', 'run: other'), True),
                                 (workflow.replace('image.yml', 'other.yml'), True),
                                 ('jobs: {}', True)):
            with self.subTest(edited=edited), unittest.mock.patch.dict(os.environ, GITHUB_SHA=head), \
                    unittest.mock.patch.object(impact.subprocess, 'check_output', side_effect=[workflow, edited]) as git:
                changed = impact.native_workflow_changed('push', event, [path])
                plan = impact.product_plan([path, 'scripts/ci/release_scans.py'], native_jobs_changed=changed)
                self.assertEqual(set(plan['profiles']), image_identity.NATIVE_PRODUCTS if selected else set())
                self.assertEqual([call.args[0][-1] for call in git.call_args_list], [base + ':' + path, head + ':' + path])
        with unittest.mock.patch.object(impact.subprocess, 'check_output') as git:
            self.assertFalse(impact.native_workflow_changed('push', event, ['docs/example.md']))
            self.assertTrue(impact.native_workflow_changed('schedule', {}, [path]))
            git.assert_not_called()

    def test_release_evidence_and_native_helpers_take_their_own_routes(self):
        scanner = 'scripts/ci/release_scans.py'
        self.assertEqual(impact.product_plan([scanner]), {'checks': True, 'nix': False, 'profiles': []})
        for helper in ('artifact-attempt.py', 'predecessor-integrity.py', 'shared-importer.sh'):
            plan = impact.product_plan([scanner, 'scripts/native-installer/' + helper])
            self.assertEqual(set(plan['profiles']), image_identity.NATIVE_PRODUCTS)
            self.assertTrue(plan['checks'])
        self.assertEqual(impact.product_plan([scanner, 'recipes/finite-dev.yml'])['profiles'], ['finite-dev'])
        for path in ('.github/actions/materialize-image-payload/action.yml', 'scripts/ci/new-scan-helper.py'):
            self.assertEqual(set(impact.product_plan([scanner, path])['profiles']), set(image_identity.PRODUCTS))

    def test_pin_only_comparison_reads_the_assembled_checkout(self):
        old, new = 'a' * 40, 'b' * 40
        text = ('jobs:\n  build:\n    steps:\n      - uses: actions/checkout@%s # v7.0.1\n'
                '      - name: Monitor\n        uses: step-security/harden-runner@%s # v2.22.0\n        with:\n          egress-policy: audit\n')
        before = text % (old, old)
        self.assertTrue(impact.pin_only(before, text % (old, new)))
        self.assertTrue(impact.pin_only(before, (text % (new, new)).replace('v2.22.0', 'v2.23.0')))
        self.assertFalse(impact.pin_only(before, before))
        for changed in (before.replace('audit', 'block'), before.replace('actions/checkout', 'other/checkout'),
                        before + '      - run: id\n', before.replace(old + ' # v7.0.1', 'main'),
                        before.replace('# v7.0.1', '# v7.0.1\n        run: id'),
                        before.replace('uses: actions/checkout@' + old, 'uses: actions/checkout@' + new + '\n      - run: id #')):
            with self.subTest(changed=changed):
                self.assertFalse(impact.pin_only(before, changed))
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            def git(*args):
                return subprocess.check_output(['git', *args], cwd=directory, stderr=subprocess.DEVNULL, text=True).strip()
            git('init')
            git('config', 'user.name', 'CI fixture')
            git('config', 'user.email', 'ci@example.invalid')
            paths = ['.github/workflows/image.yml', '.github/actions/setup-cosign/action.yml']
            def commit(values):
                for path, value in zip(paths, values):
                    (directory / path).parent.mkdir(parents=True, exist_ok=True)
                    (directory / path).write_text(value)
                git('add', '.github')
                git('commit', '-m', 'fixture')
                return git('rev-parse', 'HEAD')
            base = commit([before, before])
            head = commit([text % (new, new), before.replace('audit', 'block')])
            current = os.getcwd()
            os.chdir(directory)
            try:
                self.assertEqual(impact.pin_only_paths([*paths, 'missing.yml', '.github/workflows/added.yml'], base, head),
                                 frozenset({'.github/workflows/image.yml'}))
                event = {'merge_group': {'base_sha': base, 'head_sha': head}}
                with unittest.mock.patch.dict(os.environ, {'GITHUB_SHA': head}):
                    self.assertEqual(impact.event_pins('merge_group', event, paths), frozenset({paths[0]}))
                with unittest.mock.patch.dict(os.environ, {'GITHUB_SHA': 'unknown'}):
                    self.assertEqual(impact.event_pins('merge_group', event, paths), frozenset())
                self.assertEqual(impact.event_pins('schedule', {}, paths), frozenset())
            finally:
                os.chdir(current)
            output = directory / 'output'
            (directory / 'event').write_text(json.dumps(event))
            for script, expected in (('impact.py', 'profiles=[]'), ('vm-selection.py', 'vm=true')):
                output.write_text('')
                subprocess.run([sys.executable, str(ROOT / 'scripts/ci' / script)], cwd=directory, check=True, capture_output=True,
                               env={**os.environ, 'GITHUB_EVENT_NAME': 'merge_group', 'GITHUB_SHA': head,
                                    'GITHUB_EVENT_PATH': str(directory / 'event'), 'GITHUB_OUTPUT': str(output),
                                    'GITHUB_STEP_SUMMARY': str(directory / 'summary')})
                self.assertIn(expected, output.read_text().splitlines())
            pinned = commit([text % (new, new), text % (new, new)])
            (directory / 'event').write_text(json.dumps({'merge_group': {'base_sha': base, 'head_sha': pinned}}))
            for script, expected in (('impact.py', 'profiles=[]'), ('vm-selection.py', 'vm=false')):
                output.write_text('')
                subprocess.run([sys.executable, str(ROOT / 'scripts/ci' / script)], cwd=directory, check=True, capture_output=True,
                               env={**os.environ, 'GITHUB_EVENT_NAME': 'merge_group', 'GITHUB_SHA': pinned,
                                    'GITHUB_EVENT_PATH': str(directory / 'event'), 'GITHUB_OUTPUT': str(output),
                                    'GITHUB_STEP_SUMMARY': str(directory / 'summary')})
                self.assertIn(expected, output.read_text().splitlines())

    def test_documentation_and_mixed_changes(self):
        self.assertEqual(impact.classify(['README.md', 'docs/installation.md']), {'checks': False, 'nix': False, 'profiles': []})
        for path in ['files/system/usr/share/finite/finite-logo.png',
                     'files/scripts/kernel-module-prune.py', 'new-image-input', 'docs-like/file',
                     'automation/security/vulnerability-policy.json', 'sources/bluefin.pub', 'sources/bluefin-trust.json']:
            with self.subTest(path=path):
                self.assertEqual(impact.classify(['README.md', path]), {'checks': True, 'nix': False, 'profiles': sorted(impact.PROFILES)})

    def test_decision_controls_keep_contracts_without_rebuilding_os_images(self):
        paths = ['.github/workflows/codeql.yml', '.github/workflows/decision-proposals.yml', 'scripts/ci/decision-controller.py',
                 'scripts/ci/decision-check.py', 'scripts/ci/decision-health.py',
                 '.github/workflows/decision-authority.yml', 'scripts/ci/source_proof.py',
                 'scripts/ci/decision_controller.py', 'scripts/ci/security_admission.py',
                 'scripts/ci/release_artifact.py', 'scripts/ci/decision_packets.py',
                 'scripts/ci/archive_read.py', 'scripts/ci/publisher_health.py',
                 'scripts/ci/devenv_cache.py', 'scripts/ci/native_iso_reconciliation.py',
                 'scripts/ci/native_iso_recovery.py', 'scripts/ci/native_iso_transport.py', 'lib/native-iso-age.nix',
                 '.github/workflows/native-iso-reconciliation.yml',
                 'automation/decisions/native-iso/' + 'a' * 64 + '.json']
        self.assertEqual(impact.classify(paths), {'checks': True, 'nix': False, 'profiles': []})
        self.assertEqual(impact.product_plan(paths)['profiles'], [])
        for payload in ('files/system/shipped-file', 'recipes/finite.yml', 'scripts/ci/new-controller.py'):
            with self.subTest(payload=payload):
                expected = ['finite'] if payload.startswith('recipes/') else sorted(impact.PROFILES)
                self.assertEqual(impact.classify([*paths, payload])['profiles'], expected)

    def test_unrecognized_experiment_inputs_select_all_products(self):
        for path in ('experiments/containerfile/Containerfile', 'experiments/native-nix/backport.Containerfile',
                     'experiments/new/image.sh'):
            with self.subTest(path=path):
                self.assertEqual(impact.product_plan([path]), {
                    'checks': True, 'nix': False, 'profiles': sorted(image_identity.PRODUCTS),
                })

    def test_nix_inputs_use_dependency_comparison(self):
        for path in ['VERSION', 'flake.lock', '.github/actions/setup-nix/action.yml',
                     '.tack/pins.toml', '.tack/pins.lock.json', '.tack/default.nix',
                     'modules/outputs.nix', 'lib/image-payload.nix',
                     'templates/home-manager/customize.nix', 'lib/domain-catalog.nix']:
            self.assertEqual(impact.classify([path]), {'checks': True, 'nix': True, 'profiles': []})

    def test_read_only_cost_observation_keeps_checks_without_selecting_images(self):
        paths = ['scripts/ci/workflow-costs.py', 'scripts/ci/workflow_costs.py',
                 'scripts/ci/nix_observation.py',
                 'scripts/ci/cost_receipts.py', '.github/workflows/workflow-costs.yml']
        for changed in ([path] for path in paths):
            self.assertEqual(impact.classify(changed), {'checks': True, 'nix': False, 'profiles': []})
        self.assertEqual(impact.classify([*paths, 'tests/ci/workflow-costs.py', 'docs/reports.md']),
                         {'checks': True, 'nix': False, 'profiles': []})
        for path, profiles in [('files/system/usr/libexec/finite/guest-check.py', sorted(impact.PROFILES)),
                               ('scripts/ci/new-cost-helper.py', sorted(impact.PROFILES)),
                               ('.github/workflows/new-cost-report.yml', []),
                               ('.github/workflows/image.yml', sorted(impact.PROFILES)),
                               ('recipes/finite-dev.yml', ['finite-dev'])]:
            with self.subTest(path=path):
                self.assertEqual(impact.classify([*paths, path]),
                                 {'checks': True, 'nix': False, 'profiles': profiles})
        self.assertEqual(impact.classify([*paths, 'flake.lock']),
                         {'checks': True, 'nix': True, 'profiles': []})

    def test_ci_execution_admission_is_host_only_but_mixed_guest_changes_keep_images(self):
        paths = ['.github/workflows/ci-run-admission.yml', 'scripts/ci/ci-run-admission.py',
                 'automation/github/ci-execution.json', 'tests/ci/ci-run-admission.py']
        self.assertEqual(impact.classify(paths), {'checks': True, 'nix': False, 'profiles': []})
        self.assertEqual(impact.classify(paths + ['files/system/etc/changed.conf'])['profiles'], sorted(impact.PROFILES))

    def test_bluefin_pr_identity_is_source_only(self):
        helper = 'scripts/ci/bluefin-pr-identity.py'
        self.assertEqual(impact.product_plan([helper]), {'checks': True, 'nix': False, 'profiles': []})
        self.assertEqual(impact.product_plan([helper, 'recipes/finite-native.yml'])['profiles'], ['finite-native'])
        for path in ('scripts/ci/bluefin-proposal-sibling.py', 'sources/bluefin-trust.json'):
            with self.subTest(path=path):
                self.assertEqual(impact.product_plan([helper, path])['profiles'], sorted(impact.PRODUCTS))

    def test_only_active_recipes_are_selected(self):
        for profile in impact.PROFILES:
            self.assertEqual(impact.classify(['recipes/' + profile + '.yml'])['profiles'], [profile])
        self.assertEqual(set(impact.PROFILES), {'finite', 'finite-dev'})
        self.assertEqual(impact.classify(['files/scripts/upstream-kernel.py'])['profiles'], sorted(impact.PROFILES))

    def test_check_only_inputs_and_full_rebuild_fallback(self):
        for path in impact.QUALIFICATION_ONLY:
            with self.subTest(path=path):
                self.assertEqual(impact.classify([path]), {'checks': True, 'nix': False, 'profiles': []})
        for path in ['tests/home/contracts.sh', 'automation/github/repository-security.json', 'devenv.lock', 'scripts/ci/http-get.py',
                     '.github/workflows/update-bluefin.yml',
                     '.github/workflows/upstream-health.yml', '.github/workflows/repository-security.yml',
                     'scripts/ci/repository-security-report.py']:
            self.assertEqual(impact.classify([path]), {'checks': True, 'nix': False, 'profiles': []})
        for path in ['.github/workflows/desktop-security-evidence.yml',
                     'scripts/ci/go-binary-evidence.go', 'scripts/ci/go-binary-evidence_test.go',
                     'scripts/ci/go-desktop-evidence.py']:
            self.assertEqual(impact.classify([path]), {'checks': True, 'nix': False, 'profiles': []})
        self.assertEqual(impact.classify(['scripts/ci/local-candidate-evidence.py']),
                         {'checks': True, 'nix': False, 'profiles': []})
        self.assertEqual(impact.classify([])['profiles'], sorted(impact.PROFILES))
        for path in ['.github/workflows/iso.yml', '.github/workflows/vm-acceptance.yml']:
            self.assertEqual(impact.classify([path]), {'checks': True, 'nix': False, 'profiles': []})
        for event in ['schedule', 'workflow_dispatch', 'unknown']:
            self.assertIsNone(impact.changed_paths(event, {}))
        self.assertIsNone(impact.changed_paths('push', {'before': '0' * 40, 'after': 'a' * 40}))

    def test_complete_git_diff_for_pr_queue_push_and_renames(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            def git(*args):
                return subprocess.check_output(['git', *args], stderr=subprocess.DEVNULL).decode().strip()
            git('init')
            git('config', 'user.email', 'test@example.invalid')
            git('config', 'user.name', 'CI Test')
            Path('README.md').write_text('Finite\n')
            Path('image-input').write_text('runtime\n')
            git('add', '.')
            git('commit', '-m', 'base')
            base = git('rev-parse', 'HEAD')
            Path('docs').mkdir()
            for index in range(350):
                Path(f'docs/{index}.md').write_text('Guide\n')
            git('mv', 'image-input', 'docs/renamed.md')
            git('add', '.')
            git('commit', '-m', 'change')
            head = git('rev-parse', 'HEAD')
            events = {
                'pull_request': {'pull_request': {'base': {'sha': base}, 'head': {'sha': head}}},
                'merge_group': {'merge_group': {'base_sha': base, 'head_sha': head}},
                'push': {'before': base, 'after': head},
            }
            for name, event in events.items():
                paths = impact.changed_paths(name, event)
                self.assertEqual(len(paths), 352)
                self.assertIn('image-input', paths)
                self.assertEqual(set(impact.classify(paths)['profiles']), set(impact.PROFILES))

    def test_detection_error_runs_full_checks(self):
        output = run_script('impact.py', {}, GITHUB_EVENT_NAME='push')
        self.assertEqual(output['checks'], 'true')
        self.assertEqual(json.loads(output['profiles']), sorted(impact.PROFILES))


def run_script(script, event, **environment):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / 'event').write_text(json.dumps(event))
        env = dict(os.environ, GITHUB_EVENT_PATH=str(root / 'event'),
                   GITHUB_OUTPUT=str(root / 'output'), GITHUB_STEP_SUMMARY=str(root / 'summary'), **environment)
        subprocess.run([sys.executable, str(ROOT / 'scripts/ci' / script)], env=env, check=True, stdout=subprocess.DEVNULL)
        return dict(line.split('=', 1) for line in (root / 'output').read_text().splitlines())


class HostControllerSelection(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('vm_selection_controller', ROOT / 'scripts/ci/vm-selection.py')
        self.vm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.vm)
        self.paths = {'scripts/bluebuild/prune-qualified-isos.py',
                      'scripts/bluebuild/audit-published.sh',
                      'scripts/bluebuild/publication-current.py'}

    def selected(self, paths):
        plan = impact.classify(paths)
        output = run_script('payloads.py', {}, GITHUB_EVENT_NAME='merge_group', GITHUB_SHA='a' * 40,
                            IMPACT=json.dumps({key: json.dumps(plan[key]) for key in ('nix', 'profiles')}),
                            VM_VALIDATION=str(self.vm.required(paths)).lower())
        return plan, output

    def test_exact_exclusions_keep_contracts_and_empty_image_matrix(self):
        self.assertEqual(self.vm.HOST_CONTROLLER_ONLY, self.paths)
        for path in self.paths:
            self.assertTrue((ROOT / path).is_file())
            self.assertIn(path, image_identity.QUALIFICATION_ONLY)
        for paths in ([path] for path in sorted(self.paths)):
            plan, output = self.selected(paths)
            self.assertEqual(plan, {'checks': True, 'nix': False, 'profiles': []})
            self.assertEqual(output['images'], 'false')
            self.assertEqual(json.loads(output['matrix']), {'include': []})
        plan, output = self.selected(sorted(self.paths) + ['docs/example.md', 'tests/ci/selection.py'])
        self.assertTrue(plan['checks'])
        self.assertEqual(output['images'], 'false')

    def test_rename_diff_retains_both_old_and_new_paths(self):
        from unittest.mock import patch
        old = 'scripts/bluebuild/audit-published.sh'
        new = 'scripts/bluebuild/renamed-audit.sh'
        event = {'merge_group': {'base_sha': 'a' * 40, 'head_sha': 'b' * 40}}
        with patch.object(impact.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, (old + '\0' + new + '\0').encode())) as command:
            paths = impact.changed_paths('merge_group', event)
        self.assertIn('--no-renames', command.call_args.args[0])
        self.assertEqual(paths, [old, new])
        self.assertTrue(self.vm.required(paths))
        self.assertTrue(self.vm.required([new]))

    def test_controller_gate_requires_successful_source_and_docs(self):
        needs = Gate().needs(True, [])
        needs['impact']['outputs']['vm'] = 'false'
        self.assertEqual(gate.failures(needs, False, 'merge_group'), [])
        for job in ('impact', 'docs', 'checks'):
            for status in ('failure', 'cancelled', 'skipped'):
                bad = copy.deepcopy(needs)
                bad[job]['result'] = status
                self.assertTrue(gate.failures(bad, False, 'merge_group'))
        for job in ('images', 'publish'):
            bad = copy.deepcopy(needs)
            bad[job]['result'] = 'success'
            self.assertTrue(gate.failures(bad, False, 'merge_group'))
        bad = copy.deepcopy(needs)
        bad['impact']['outputs']['checks'] = 'invalid'
        self.assertTrue(gate.failures(bad, False, 'merge_group'))


class Payloads(unittest.TestCase):

    def test_shared_payload_selects_both_active_variants(self):
        before = {'generic': 'generic-a'}
        self.assertEqual(payloads.select([], before, before), [])
        self.assertEqual(payloads.select([], before, {'generic': 'generic-b'}), sorted(image_identity.PRODUCTS))
        self.assertEqual(payloads.select(['finite'], before, before), ['finite'])
        for retired in ('bluefin-next', 'bluefin-dx-next'):
            with self.assertRaises(ValueError):
                payloads.select([retired], before, before)

    def test_uses_actual_merge_checkout_and_keeps_explicit_profiles(self):
        base, branch, merge = 'a' * 40, 'b' * 40, 'c' * 40
        seen = []
        def evaluate(revision):
            seen.append(revision)
            return {'generic': 'same'}
        event = {'pull_request': {'base': {'sha': base}, 'head': {'sha': branch}}}
        selected, evidence = payloads.refine({'nix': True, 'profiles': ['finite']}, 'pull_request', event, merge, evaluate)
        self.assertEqual(seen, [base, merge])
        self.assertEqual(selected, ['finite'])
        self.assertEqual(evidence['head'], merge)

    def test_no_evaluation_for_explicit_full_builds(self):
        def unexpected(_):
            self.fail('Explicit full build must not evaluate payloads')
        all_profiles = sorted(image_identity.PRODUCTS)
        self.assertEqual(payloads.refine({'nix': True, 'profiles': all_profiles}, 'push', {}, '', unexpected)[0], all_profiles)

    def test_missing_comparison_selects_all_images(self):
        output = run_script('payloads.py', {}, GITHUB_EVENT_NAME='push', GITHUB_SHA='a' * 40,
                            IMPACT=json.dumps({'nix': 'true', 'profiles': '[]'}))
        self.assertEqual(output['images'], 'true')
        self.assertEqual({row['profile'] for row in json.loads(output['matrix'])['include']}, set(impact.PROFILES))

    def test_manual_native_stable_does_not_add_vintage_jobs_or_emit_a_channel(self):
        output = run_script('payloads.py', {}, GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_SHA='a' * 40,
                            IMPACT=json.dumps({'nix': 'false', 'profiles': '[]',
                                               'native_profiles': '["finite-native"]'}))
        self.assertEqual(set(output), {'images', 'matrix'})
        self.assertEqual(output['images'], 'false')
        self.assertEqual(json.loads(output['matrix']), {'include': []})

    def test_native_dev_payloads_are_rejected_even_with_a_valid_dispatch_event(self):
        with self.assertRaises(subprocess.CalledProcessError):
            run_script('payloads.py', {}, GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_SHA='a' * 40,
                       IMPACT=json.dumps({'nix': 'false', 'profiles': '[]', 'native_profiles': '["finite-native-dev"]'}))

    def test_check_only_outputs_an_empty_matrix(self):
        for event in ('push', 'workflow_dispatch'):
            output = run_script('payloads.py', {}, GITHUB_EVENT_NAME=event, GITHUB_SHA='a' * 40,
                                IMPACT=json.dumps({'nix': 'false', 'profiles': '[]'}))
            self.assertEqual(output['images'], 'false')
            self.assertEqual(json.loads(output['matrix']), {'include': []})

    def test_malformed_manual_plan_never_expands_to_all_images(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'output'
            for impact in ('{}', '{"profiles":"invalid","nix":"false"}',
                           '{"profiles":"[]","native_profiles":"[","nix":"false"}',
                           '{"profiles":"[]","nix":"false"}'):
                env = dict(os.environ, GITHUB_EVENT_NAME='workflow_dispatch', IMPACT=impact,
                           GITHUB_EVENT_PATH=str(Path(directory) / 'missing'), GITHUB_OUTPUT=str(output),
                           GITHUB_STEP_SUMMARY=str(Path(directory) / 'summary'), GITHUB_SHA='a' * 40)
                result = subprocess.run([sys.executable, str(ROOT / 'scripts/ci/payloads.py')],
                                        env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Refusing to expand', result.stderr)
                self.assertFalse(output.exists())


class Gate(unittest.TestCase):
    def needs(self, checks, selected, publish=False):
        matrix = {'include': [{'profile': profile, 'channel': impact.PROFILES[profile]} for profile in selected]}
        return {
            'impact': {'result': 'success', 'outputs': {'checks': str(checks).lower(), 'nix': 'false', 'profiles': json.dumps(selected)}},
            'docs': {'result': 'success'},
            'repository-secrets': {'result': 'skipped' if publish else 'success'},
            'checks': {'result': 'success' if checks else 'skipped', 'outputs': {'images': str(bool(selected)).lower(), 'matrix': json.dumps(matrix)} if checks and publish else {}},
            'payload': {'result': 'success' if selected and publish else 'skipped'},
            'images': {'result': 'skipped'},
            'publish': {'result': 'success' if selected and publish else 'skipped'},
        }

    def test_all_valid_routes(self):
        for checks, selected in [(False, []), (True, []), (True, ['finite']), (True, sorted(impact.PROFILES))]:
            for publish in (False, True):
                self.assertEqual(gate.failures(self.needs(checks, selected, publish), publish, 'workflow_dispatch' if publish else 'merge_group'), [])

    def test_failed_cancelled_or_unexpectedly_skipped_jobs_block(self):
        for publish in (False, True):
            good = self.needs(True, sorted(impact.PROFILES), publish)
            for job in ('impact', 'docs', 'checks', *(('payload', 'publish') if publish else ())):
                for result in ('failure', 'cancelled', 'skipped'):
                    needs = copy.deepcopy(good)
                    needs[job]['result'] = result
                    self.assertTrue(gate.failures(needs, publish, 'workflow_dispatch' if publish else 'merge_group'), (job, result))
        needs = self.needs(False, [])
        needs['impact']['outputs'] = {}
        self.assertTrue(gate.failures(needs, False, 'merge_group'))
        needs = self.needs(False, [])
        needs['publish']['result'] = 'success'
        self.assertTrue(gate.failures(needs, False, 'merge_group'))

    def test_prerequisite_failure_has_no_cascading_selection_errors(self):
        needs = self.needs(True, ['finite'])
        needs['docs']['result'] = 'failure'
        needs['checks'] = {'result': 'skipped', 'outputs': {}}
        self.assertEqual(gate.failures(needs, False, 'merge_group'), ['docs: expected success, got failure'])
        needs['docs']['result'] = 'success'
        needs['checks']['result'] = 'failure'
        self.assertEqual(gate.failures(needs, False, 'merge_group'), ['checks: expected success, got failure'])

    def test_automatic_source_validation_forbids_image_selection_and_execution(self):
        for event in ('pull_request', 'merge_group', 'push'):
            for selected in ([], ['finite'], sorted(impact.PROFILES)):
                needs = self.needs(True, selected)
                needs['impact']['outputs'].update(nix='true', native_profiles='["finite-native-dev"]')
                if event == 'push':
                    needs['repository-secrets']['result'] = 'skipped'
                needs['checks']['outputs'] = {'images': '', 'matrix': '', 'native_channel': ''}
                self.assertEqual(gate.failures(needs, False, event), [])
                self.assertTrue(gate.failures(needs, True, event))
                for key, value in (('images', 'true'), ('matrix', '{"include":[]}'), ('native_channel', 'finite-native-dev')):
                    bad = copy.deepcopy(needs)
                    bad['checks']['outputs'][key] = value
                    self.assertTrue(gate.failures(bad, False, event))
                for job, result in (('checks', 'skipped'), ('payload', 'success'), ('images', 'success'), ('publish', 'success')):
                    bad = copy.deepcopy(needs)
                    bad[job]['result'] = result
                    self.assertTrue(gate.failures(bad, False, event))

    def test_native_only_main_still_requires_shared_payload(self):
        needs = self.needs(True, [], publish=True)
        needs['checks']['outputs']['native_channel'] = 'finite-native'
        self.assertTrue(gate.failures(needs, True, 'workflow_dispatch'))
        needs['payload']['result'] = 'success'
        self.assertEqual(gate.failures(needs, True, 'workflow_dispatch'), [])
        for unsupported in ('finite-native-dev', 'invalid'):
            needs['checks']['outputs']['native_channel'] = unsupported
            self.assertTrue(gate.failures(needs, True, 'workflow_dispatch'))

    def test_unknown_events_and_premerge_publication_fail_closed(self):
        for event in ('', 'pull_request_target', 'workflow_run', 'schedule', 'unknown'):
            self.assertTrue(gate.failures(self.needs(False, []), False, event))
        for event in ('pull_request', 'merge_group'):
            self.assertTrue(gate.failures(self.needs(True, sorted(impact.PROFILES), True), True, event))

    def test_missing_payload_or_unselected_extra_payload_blocks(self):
        for selected in ([], ['finite'], sorted(impact.PROFILES)):
            needs = self.needs(True, selected)
            needs.pop('payload')
            self.assertTrue(gate.failures(needs, False, 'merge_group'))
        needs = self.needs(True, [])
        for result in ('success', 'failure', 'cancelled'):
            needs['payload']['result'] = result
            self.assertTrue(gate.failures(needs, False, 'merge_group'))

    def test_resume_skips_only_payload_and_still_requires_successful_publication(self):
        needs = self.needs(True, ['finite'], True)
        needs['payload']['result'] = 'skipped'
        self.assertEqual(gate.failures(needs, True, 'workflow_dispatch', True), [])
        for job in ('impact', 'docs', 'checks', 'publish'):
            for result in ('failure', 'cancelled', 'skipped'):
                bad = copy.deepcopy(needs); bad[job]['result'] = result
                self.assertTrue(gate.failures(bad, True, 'workflow_dispatch', True))
        for result in ('success', 'failure', 'cancelled'):
            bad = copy.deepcopy(needs); bad['payload']['result'] = result
            self.assertTrue(gate.failures(bad, True, 'workflow_dispatch', True))
        for event in ('push', 'schedule', 'pull_request', 'merge_group'):
            self.assertTrue(gate.failures(needs, True, event, True))
        self.assertTrue(gate.failures(needs, False, 'workflow_dispatch', True))
        self.assertTrue(gate.failures(self.needs(False, [], True), True, 'workflow_dispatch', True))
        for malformed in ('true', 1, None):
            self.assertTrue(gate.failures(needs, True, 'workflow_dispatch', malformed))

    def test_updater_authentication_and_preflight(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-determinate-nix.yml').read_text())
        steps = workflow['jobs']['update']['steps']
        resolve = next(step for step in steps if step.get('id') == 'resolve')
        self.assertEqual(resolve['env']['GH_TOKEN'], '${{ github.token }}')
        for name in ['update-determinate-nix', 'update-flake-lock', 'update-foundation']:
            workflow = yaml.safe_load((ROOT / f'.github/workflows/{name}.yml').read_text())
            self.assertEqual(workflow['permissions'], {'contents': 'read'})
            steps = workflow['jobs']['update']['steps']
            names = [step.get('name') for step in steps]
            self.assertLess(names.index('Validate generated text'), names.index('Open or update pull request'))
            self.assertGreaterEqual(workflow['jobs']['update']['timeout-minutes'], 210)

    def lock_identity(self, user, *, slug='cl-decider', expected='cl-decider[bot]', fail=False, workflow='update-flake-lock'):
        import yaml
        steps = yaml.safe_load((ROOT / f'.github/workflows/{workflow}.yml').read_text())['jobs']['update']['steps']
        step = next(step for step in steps if step.get('id') == 'pr-identity')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gh = root / 'gh'
            gh.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >"$FIXTURE_ARGS"\nprintf "%s" "$FIXTURE_USER"\nexit "$FIXTURE_STATUS"\n')
            gh.chmod(0o755)
            output, args = root / 'output', root / 'args'
            result = subprocess.run(['bash', '-e', '-c', step['run']], capture_output=True, text=True,
                                    env={**os.environ, 'PATH': str(root) + os.pathsep + os.environ['PATH'],
                                         'APP_SLUG': slug, 'EXPECTED_BOT': expected,
                                         'GH_TOKEN': 'fixture-app-token', 'GITHUB_OUTPUT': str(output),
                                         'FIXTURE_ARGS': str(args), 'FIXTURE_USER': json.dumps(user),
                                         'FIXTURE_STATUS': '1' if fail else '0'})
            return result, output.read_text() if output.exists() else '', args.read_text() if args.exists() else ''

    def test_lock_refresh_uses_scoped_app_for_creation_and_preserves_queue_auth(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-flake-lock.yml').read_text())
        steps = workflow['jobs']['update']['steps']
        token = next(step for step in steps if step.get('id') == 'lock-pr-token')
        self.assertEqual(token['if'], "steps.source.outputs.changed == 'true'")
        self.assertEqual(token['uses'], '$/.github/actions/review-app-token')
        self.assertEqual(token['with']['permissions'].split(), ['contents:', 'write', 'pull-requests:', 'write'])
        create = next(step for step in steps if step.get('id') == 'update')
        self.assertEqual(create['with']['token'], '${{ steps.lock-pr-token.outputs.token }}')
        self.assertEqual(create['with']['branch'], 'automation/decider-weekly-flake-input-refresh')
        self.assertEqual(create['with']['author'], '${{ steps.pr-identity.outputs.name }} <${{ steps.pr-identity.outputs.email }}>')
        self.assertEqual(create['with']['committer'], create['with']['author'])
        self.assertEqual(create['with']['add-paths'].splitlines(), ['flake.lock', 'devenv.lock'])
        validate = next(step for step in steps if step.get('name') == 'Validate and enable auto-merge')
        self.assertEqual(validate['env']['EXPECTED_AUTHOR'], '${{ steps.pr-identity.outputs.pr-author }}')
        self.assertEqual(validate['env']['EXPECTED_BRANCH'], create['with']['branch'])
        self.assertEqual(validate['env']['GH_TOKEN'], '${{ env.MERGE_QUEUE_TOKEN }}')
        names = [step.get('name') for step in steps]
        self.assertLess(names.index('Validate generated text'), names.index('Create short-lived Decider PR token'))
        self.assertLess(names.index('Create short-lived Decider PR token'), names.index('Open or update pull request'))

    def test_live_decider_identity_produces_bot_commit_and_app_pr_author(self):
        result, output, args = self.lock_identity({'id': 344936881, 'login': 'cl-decider[bot]', 'type': 'Bot'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output, 'name=cl-decider[bot]\nemail=344936881+cl-decider[bot]@users.noreply.github.com\npr-author=app/cl-decider\n')
        self.assertEqual(args.splitlines(), ['api', 'users/cl-decider[bot]'])

    def test_foundation_update_uses_fresh_scoped_bot_auth_after_validation(self):
        import yaml
        workflow = yaml.safe_load((ROOT / '.github/workflows/update-foundation.yml').read_text())
        job = workflow['jobs']['update']
        self.assertIn("github.ref == 'refs/heads/main'", job['if'])
        self.assertIn("github.repository == 'closure-labs/finite'", job['if'])
        steps = job['steps']
        token = next(step for step in steps if step.get('id') == 'foundation-pr-token')
        self.assertEqual(token['if'], "steps.release.outputs.changed == 'true'")
        self.assertEqual(token['uses'], '$/.github/actions/review-app-token')
        self.assertEqual(token['with']['permissions'].split(), ['contents:', 'write', 'pull-requests:', 'write'])
        create = next(step for step in steps if step.get('id') == 'update')
        self.assertEqual(create['with']['token'], '${{ steps.foundation-pr-token.outputs.token }}')
        self.assertEqual(create['with']['author'], '${{ steps.pr-identity.outputs.name }} <${{ steps.pr-identity.outputs.email }}>')
        self.assertEqual(create['with']['committer'], create['with']['author'])
        self.assertEqual(create['with']['add-paths'].splitlines(), ['.tack/pins.toml', '.tack/pins.lock.json', 'sources/foundation.json'])
        self.assertIn("'qualified-release-branch' && 'automation/foundation-release-line'", create['with']['branch'])
        self.assertIn("steps.release.outputs.status == 'qualified-release' && format", create['with']['title'])
        self.assertIn("'automation/foundation-version' || 'automation/foundation-release'", create['with']['branch'])
        resolve = next(step for step in steps if step.get('id') == 'release')
        self.assertEqual(resolve['env']['FOUNDATION_VERSION'], '${{ inputs.version }}')
        self.assertIn('args+=("--version=$FOUNDATION_VERSION")', resolve['run'])
        self.assertNotIn('MERGE_QUEUE', json.dumps(workflow))
        names = [step.get('name') for step in steps]
        self.assertLess(names.index('Validate generated text'), names.index('Create short-lived Decider PR token'))
        self.assertLess(names.index('Create short-lived Decider PR token'), names.index('Open or update pull request'))

    def test_foundation_identity_rejects_personal_auth_and_wrong_app(self):
        bot = {'id': 344936881, 'login': 'cl-decider[bot]', 'type': 'Bot'}
        result, output, _ = self.lock_identity(bot, workflow='update-foundation')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('name=cl-decider[bot]\n', output)
        for user, options in (({'id': 1, 'login': 'declarative-dale', 'type': 'User'}, {}),
                              ({**bot, 'id': True}, {}), (bot, {'slug': 'other-app'}), (bot, {'fail': True})):
            with self.subTest(user=user, options=options):
                result, output, _ = self.lock_identity(user, workflow='update-foundation', **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, '')

    def test_personal_or_malformed_bot_metadata_cannot_create_pr_identity(self):
        for user in ({'id': 1, 'login': 'declarative-dale', 'type': 'User'},
                     {'id': 1, 'login': 'cl-decider[bot]', 'type': 'User'},
                     {'id': True, 'login': 'cl-decider[bot]', 'type': 'Bot'},
                     {'id': 0, 'login': 'cl-decider[bot]', 'type': 'Bot'}):
            with self.subTest(user=user):
                result, output, _ = self.lock_identity(user)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, '')

    def test_wrong_app_or_lookup_failure_never_falls_back_to_personal_auth(self):
        for options in ({'slug': 'other-app'}, {'slug': 'invalid/slug'}, {'expected': ''}):
            with self.subTest(options=options):
                result, output, args = self.lock_identity({}, **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((output, args), ('', ''))
        result, output, _ = self.lock_identity({}, fail=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output, '')

    def test_missing_matrix_and_omitted_explicit_image_block(self):
        needs = self.needs(True, ['finite'], publish=True)
        needs['checks']['outputs'] = {}
        self.assertTrue(gate.failures(needs, True, 'workflow_dispatch'))
        needs = self.needs(True, ['finite'], publish=True)
        needs['checks']['outputs'] = {'images': 'false', 'matrix': '{"include":[]}'}
        self.assertTrue(gate.failures(needs, True, 'workflow_dispatch'))


if __name__ == '__main__':
    unittest.main()
