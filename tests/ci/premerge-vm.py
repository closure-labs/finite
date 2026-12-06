#!/usr/bin/env python3
"""Premerge VM selection and local receipts cannot replace production evidence."""
import importlib.util
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
from local_vm import validate_context
import gate
spec = importlib.util.spec_from_file_location('vm_selection', ROOT / 'scripts/ci/vm-selection.py')
selection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selection)


def workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / (name + '.yml')).read_text())


class Premerge(unittest.TestCase):
    def test_native_backport_changes_always_require_guest_validation(self):
        for path in ('patches/nix/completed-resume-416.patch', 'lib/native-nix-backport.nix'):
            with self.subTest(path=path):
                self.assertTrue(selection.required([path]))

    def test_foundation_tack_files_require_guest_validation(self):
        for path in ('.tack/pins.toml', '.tack/pins.lock.json', '.tack/default.nix'):
            with self.subTest(path=path):
                self.assertTrue(selection.required([path], lock_metadata_only=True))

    def lock(self):
        return {'version': 7, 'root': 'root', 'nodes': {
            'root': {'inputs': {'nixpkgs': 'nixpkgs'}},
            'nixpkgs': {'original': {'type': 'github', 'owner': 'NixOS', 'repo': 'nixpkgs', 'ref': 'stable'},
                        'locked': {'type': 'github', 'owner': 'NixOS', 'repo': 'nixpkgs',
                                   'rev': 'a' * 40, 'narHash': 'sha256-fixture'},
                        'inputs': {'self': ['nixpkgs']}}}}

    def test_only_original_reference_metadata_is_ignored(self):
        before = self.lock()
        after = copy.deepcopy(before)
        del after['nodes']['nixpkgs']['original']['ref']
        self.assertEqual(selection.resolved_lock(before), selection.resolved_lock(after))
        self.assertFalse(selection.required(['flake.lock'], lock_metadata_only=True))
        self.assertTrue(selection.required(['flake.lock', 'files/installer/install_finite_fstab'], lock_metadata_only=True))
        for field, value in [('rev', 'b' * 40), ('narHash', 'sha256-changed'), ('repo', 'other')]:
            changed = copy.deepcopy(after)
            changed['nodes']['nixpkgs']['locked'][field] = value
            self.assertNotEqual(selection.resolved_lock(before), selection.resolved_lock(changed))
        self.assertNotEqual(selection.resolved_lock(before),
                            selection.resolved_lock({**after, 'extra': 'future-significant-field'}))
        renamed = copy.deepcopy(after)
        renamed['nodes']['new-root'] = renamed['nodes'].pop('root')
        renamed['root'] = 'new-root'
        self.assertNotEqual(selection.resolved_lock(before), selection.resolved_lock(renamed))
        changed = copy.deepcopy(after)
        changed['nodes']['nixpkgs']['inputs']['self'] = ['root']
        self.assertNotEqual(selection.resolved_lock(before), selection.resolved_lock(changed))
        for broken in ({}, {**before, 'version': 8}, {**before, 'version': True},
                       {**before, 'nodes': {'root': {}, 'unresolved': {}}}):
            with self.assertRaises(ValueError):
                selection.resolved_lock(broken)

    def test_lock_comparison_uses_actual_checkout_and_fails_conservatively(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            def git(*args):
                return subprocess.check_output(['git', *args], cwd=directory, stderr=subprocess.DEVNULL, text=True).strip()
            git('init')
            git('config', 'user.name', 'CI fixture')
            git('config', 'user.email', 'ci@example.invalid')
            def commit(value):
                (directory / 'flake.lock').write_text(value if isinstance(value, str) else json.dumps(value))
                git('add', 'flake.lock')
                git('commit', '-m', 'fixture')
                return git('rev-parse', 'HEAD')
            before = self.lock()
            base = commit(before)
            after = copy.deepcopy(before)
            del after['nodes']['nixpkgs']['original']['ref']
            proposal = commit(after)
            event = {'pull_request': {'base': {'sha': base}, 'head': {'sha': proposal}}}
            (directory / 'event').write_text(json.dumps(event))
            def run(head, event_name='pull_request', metadata=event):
                (directory / 'event').write_text(json.dumps(metadata))
                output = directory / 'output'
                output.write_text('')
                env = {**os.environ, 'GITHUB_EVENT_NAME': event_name, 'GITHUB_SHA': head,
                       'GITHUB_EVENT_PATH': str(directory / 'event'), 'GITHUB_OUTPUT': str(output),
                       'GITHUB_STEP_SUMMARY': str(directory / 'summary')}
                subprocess.run([sys.executable, str(ROOT / 'scripts/ci/vm-selection.py')],
                               cwd=directory, env=env, check=True, capture_output=True)
                return output.read_text().strip()
            self.assertEqual(run(proposal), 'vm=false')
            self.assertEqual(run(proposal, 'merge_group', {'merge_group': {'base_sha': base, 'head_sha': proposal}}), 'vm=false')
            # The assembled checkout can contain a newer resolved input than
            # the proposal head. Never compare only the proposal metadata.
            after['nodes']['nixpkgs']['locked']['rev'] = 'b' * 40
            assembled = commit(after)
            self.assertEqual(run(assembled), 'vm=true')
            for broken in ('broken', '{"version":7,"version":7}', '{}'):
                self.assertEqual(run(commit(broken)), 'vm=true')
            self.assertEqual(run('0' * 40), 'vm=true')

    def test_boot_installer_selinux_and_harness_changes_require_vm(self):
        for path in ('files/system/usr/lib/systemd/system/example.service', 'files/installer/install_finite_fstab',
                     'files/system/usr/lib/tmpfiles.d/finite-gdm.conf', 'scripts/bluebuild/check-vm-gdm-labels.sh',
                     'scripts/bluebuild/vm-acceptance.sh', 'tests/nix/nix-systemd.sh',
                     'lib/vm-tools.nix', 'scripts/ci/vm_tools.py', '.github/actions/setup-vm-tools/action.yml',
                     'sources/bluefin.json', 'files/system/usr/share/selinux/finite.te', 'flake.lock'):
            self.assertTrue(selection.required([path]), path)
        self.assertTrue(selection.required(None))
        self.assertFalse(selection.required(['docs/installation.md', 'README.md']))
        self.assertFalse(selection.required(['scripts/ci/decision-health.py']))
        # Workflow files need no guest: build/image take one premerge image
        # build, and qualification.yml runs only on main.
        self.assertFalse(selection.required(['.github/workflows/build.yml', '.github/workflows/image.yml',
                                             '.github/workflows/qualification.yml']))
        self.assertTrue(selection.required(['.github/workflows/image.yml', 'scripts/bluebuild/vm-functional.sh']))

    def test_local_receipts_require_premerge_context_and_exact_checkout(self):
        env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
               'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_REF': 'refs/pull/5/merge',
               'GITHUB_SHA': 'a' * 40, 'FINITE_LOCAL_VM_VALIDATION': 'true'}
        receipt = {'localValidation': True, 'sourceRevision': 'a' * 40, 'profile': 'finite',
                   'image': 'local-image@sha256:' + 'b' * 64, 'installationTag': 'localhost/finite-validation:v1-1'}
        self.assertEqual(validate_context(receipt, env), receipt)
        for changes in ({'GITHUB_REF': 'refs/heads/main'}, {'GITHUB_EVENT_NAME': 'push'},
                        {'FINITE_LOCAL_VM_VALIDATION': 'false'}, {'GITHUB_REPOSITORY': 'fork/finite'}):
            with self.assertRaises(ValueError): validate_context(receipt, {**env, **changes})
        for changes in ({'sourceRevision': 'c' * 40}, {'localValidation': False},
                        {'image': 'ghcr.io/closure-labs/finite@sha256:' + 'b' * 64}):
            with self.assertRaises(ValueError): validate_context({**receipt, **changes}, env)

    def test_diagnostic_image_is_manual_and_has_read_only_permissions(self):
        build = workflow('build')
        images = build['jobs']['images']
        self.assertIn("github.event_name == 'workflow_dispatch'", images['if'])
        self.assertIn("github.ref != 'refs/heads/main'", images['if'])
        self.assertNotIn('vm_validation', images['with'])
        self.assertFalse(images['with']['publish'])
        self.assertNotIn('secrets', images)
        self.assertEqual(images['permissions'], {'contents': 'read', 'pull-requests': 'read', 'packages': 'read', 'actions': 'read'})
        steps = workflow('image')['jobs']['build']['steps']
        vm = next(step for step in steps if step.get('name', '').startswith('Boot the exact local'))
        self.assertEqual(vm['if'], 'inputs.vm_validation && !inputs.publish')
        self.assertNotIn('env', vm)
        self.assertLess(steps.index(vm), next(i for i, step in enumerate(steps) if step.get('name') == 'Save build evidence'))

    def test_bluebuild_canary_is_read_only_and_binds_the_local_receipt(self):
        canary = workflow('bluebuild-cli-canary')
        branch = 'qualification/bluebuild-cli-canary'
        ref = 'refs/heads/' + branch
        self.assertEqual(canary[True], {'push': {'branches': [branch]}})
        self.assertEqual(canary['permissions'], {'contents': 'read', 'actions': 'read', 'packages': 'read'})
        job = canary['jobs']['image-and-iso']
        self.assertEqual(job['uses'], '$/.github/workflows/image.yml')
        self.assertNotIn('secrets', job)
        self.assertTrue(job['with']['vm_validation'])
        self.assertFalse(job['with']['publish'])
        env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'closure-labs/finite',
               'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': ref, 'GITHUB_SHA': 'a' * 40,
               'GITHUB_WORKFLOW_REF': 'closure-labs/finite/.github/workflows/bluebuild-cli-canary.yml@' + ref,
               'FINITE_LOCAL_VM_VALIDATION': 'true'}
        receipt = {'localValidation': True, 'sourceRevision': 'a' * 40, 'profile': 'finite',
                   'image': 'local-image@sha256:' + 'b' * 64, 'installationTag': 'localhost/finite-validation:v1-1'}
        self.assertEqual(validate_context(receipt, env), receipt)
        for changes in ({'GITHUB_REF': 'refs/heads/main'}, {'GITHUB_WORKFLOW_REF': 'other'},
                        {'GITHUB_REPOSITORY': 'fork/finite'}, {'GITHUB_EVENT_NAME': 'workflow_dispatch'}):
            with self.assertRaises(ValueError):
                validate_context(receipt, {**env, **changes})
        with self.assertRaises(ValueError):
            validate_context({**receipt, 'profile': 'finite-dev'}, env)

    def test_release_and_health_keep_human_boundaries(self):
        prep = workflow('build')['jobs']['prepare-release']['steps']
        readiness = next(i for i, step in enumerate(prep) if step.get('id') == 'readiness')
        self.assertTrue(all('steps.readiness.outputs.ready' in step.get('if', '') for step in prep[readiness + 1:]))
        self.assertEqual(workflow('build')['jobs']['release-sign']['environment'], 'release')
        jobs = workflow('delivery-health')['jobs']
        health = jobs['reconcile']['steps']
        self.assertNotIn('health', jobs)
        def permissions(step_id):
            step = next(step for step in health if step.get('id') == step_id)
            self.assertEqual(step['uses'], '$/.github/actions/review-app-token')
            return dict(line.strip().split(': ') for line in step['with']['permissions'].splitlines() if line.strip())
        observer = permissions('health-token')
        self.assertEqual(observer['actions'], 'read')
        self.assertNotIn('issues', observer)
        self.assertFalse(any('reconcile-delivery.py' in step.get('run', '') for step in health))
        monitor = next(step for step in health if step.get('name', '').startswith('Report audit'))
        self.assertIn('always()', monitor['if'])
        issue_token = permissions('review-token')
        self.assertEqual(issue_token['actions'], 'read')
        self.assertEqual(issue_token['issues'], 'write')
        self.assertNotIn('workflow_run', workflow('delivery-health')[True])
        followup = workflow('build')['jobs']['release-next-development']
        self.assertEqual(followup['needs'], 'release-publish')
        self.assertTrue(followup['with']['after_publication'])
        self.assertIn('!inputs.after_publication', jobs['reconcile']['if'])
        self.assertIn('inputs.after_publication', jobs['next-development']['continue-on-error'])
        self.assertEqual(issue_token['contents'], 'read')
        self.assertNotIn('packages', issue_token)


if __name__ == '__main__':
    unittest.main()
