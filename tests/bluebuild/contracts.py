#!/usr/bin/env python3
"""Contracts for independent images and the trusted publication boundary."""
from pathlib import Path
import hashlib
import json
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = {
    'finite': ('bluefin', 'generic-x86_64', ['finite-vintage', 'finite', 'latest']),
    'finite-dev': ('bluefin-dx', 'generic-x86_64', ['finite-vintage-dev', 'finite-dev']),
    'finite-native': ('bluefin', 'generic-x86_64', ['finite-native']),
    'finite-native-dev': ('bluefin-dx', 'generic-x86_64', ['finite-native-dev']),
}

def read(path):
    return yaml.safe_load((ROOT / path).read_text())

def modules(recipe, seen=()):
    for module in recipe['modules']:
        if 'from-file' in module:
            path = module['from-file']
            if path in seen:
                raise ValueError('Cyclic recipe import')
            yield from modules(read('recipes/' + path), (*seen, path))
        else:
            yield module

class BlueBuildContracts(unittest.TestCase):
    def test_source_checks_retain_observations_even_on_failure(self):
        checks = read('.github/workflows/build.yml')['jobs']['checks']['steps']
        retain = checks[-1]
        self.assertEqual(retain['if'], 'always()')
        self.assertIn('source-checks-${{ github.run_id }}-${{ github.run_attempt }}', retain['with']['name'])
        self.assertEqual(retain['with']['retention-days'], 14)

    def test_profiles_are_independent_and_tags_do_not_overlap(self):
        tags = []
        for profile, (foundation, hardware, expected_tags) in EXPECTED.items():
            recipe = read('recipes/' + profile + '.yml')
            self.assertEqual(recipe['version'], 1)
            self.assertEqual(recipe['name'], 'finite')
            self.assertEqual(recipe['labels']['io.finite.profile'], profile)
            self.assertEqual(recipe['blue-build-tag'], json.loads((ROOT / 'sources/bluebuild-cli.json').read_text())['version'])
            self.assertEqual(recipe['base-image'], 'ghcr.io/ublue-os/' + foundation)
            self.assertRegex(recipe['image-version'], r'^(stable|latest)@sha256:[0-9a-f]{64}$')
            self.assertEqual(recipe['alt-tags'], expected_tags)
            self.assertEqual(recipe['labels']['io.finite.hardware'], hardware)
            tags.extend(recipe['alt-tags'])
            expanded = list(modules(recipe))
            self.assertTrue(all('@v' in m['type'] for m in expanded))
            scripts = [s for m in expanded for s in m.get('scripts', [])]
            self.assertNotIn('kernel-next.sh', scripts)
            self.assertEqual(scripts.count('install-kiri-lite.sh'), int(foundation == 'bluefin-dx'))
            for script in scripts:
                self.assertTrue((ROOT / 'files/scripts' / script).is_file())
            kinds = [m['type'].split('@')[0] for m in expanded]
            snapshot_step = next(i for i, m in enumerate(expanded)
                                 if any('check-upstream-kernel snapshot' in snippet for snippet in m.get('snippets', [])))
            verify_step = next(i for i, m in enumerate(expanded)
                               if any('check-upstream-kernel verify' in snippet for snippet in m.get('snippets', [])))
            finalize_step = next(i for i, m in enumerate(expanded)
                                 if 'finalize.sh' in m.get('scripts', []))
            self.assertLess(snapshot_step, kinds.index('dnf'))
            if profile.startswith('finite-native'):
                native_step = next(i for i, m in enumerate(expanded) if 'native-initramfs.sh' in m.get('scripts', []))
                self.assertEqual(kinds.count('initramfs'), 0)
                self.assertEqual(recipe['labels']['io.finite.boot-architecture'], 'native-composefs')
                self.assertLess(native_step, verify_step)
            else:
                self.assertEqual(kinds.count('initramfs'), 1)
                self.assertNotIn('io.finite.boot-architecture', recipe['labels'])
                self.assertNotIn('native-initramfs.sh', scripts)
                self.assertNotIn('install-native-bootc.sh', scripts)
            self.assertLess(verify_step, finalize_step)
            self.assertLess(kinds.index('dnf'), kinds.index('files'))
            self.assertLess(kinds.index('signing'), len(kinds)-1)
        self.assertEqual(len(tags), len(set(tags)))

    def test_kiri_lite_requires_explicit_activation_and_a_private_socket(self):
        scripts = ROOT / 'files/scripts'
        installer = (scripts / 'install-kiri-lite.sh').read_text()
        settings = scripts / 'kiri-lite'
        certificate_sha256 = hashlib.sha256((settings / 'release-key.asc').read_bytes()).hexdigest()
        self.assertIn(f'public_certificate_sha256={certificate_sha256}\n', installer)
        self.assertIn("--define '_pkgverify_level all'", installer)
        self.assertLess(installer.index('--checksig'), installer.index('--install --noscripts --notriggers'))
        self.assertIn('--excludepath /usr/share/polkit-1/actions/dev.kiri.host-access.policy', installer)
        self.assertEqual((settings / 'socket.conf').read_text(), '[Service]\nExecStartPost=\nExecStopPost=\n')
        self.assertEqual((settings / 'disabled.preset').read_text(), 'disable kiri.service\n')
        self.assertEqual((settings / 'group.conf').read_text(), 'g kiri -\n')

    def test_dakota_updater_has_no_legacy_dispatch_or_queue_credentials(self):
        workflow = read('.github/workflows/update-bluefin.yml')
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        self.assertEqual(set(workflow['jobs']), {'dakota', 'dakota-proposal', 'draft'})
        for job in workflow['jobs'].values():
            self.assertIn("github.ref == 'refs/heads/main'", job['if'])
            self.assertIn("github.repository == 'closure-labs/finite'", job['if'])
        self.assertNotIn('actions', workflow['jobs']['dakota'].get('permissions', {}))
        proposal = workflow['jobs']['dakota-proposal']
        self.assertEqual(proposal['permissions']['actions'], 'read')
        self.assertNotIn('secrets.', str(proposal))
        draft = workflow['jobs']['draft']
        token = next(step for step in draft['steps'] if step.get('id') == 'dakota-token')
        self.assertEqual(token['uses'], '$/.github/actions/review-app-token')
        self.assertEqual(yaml.safe_load(token['with']['permissions']), {'contents': 'write', 'pull-requests': 'write'})
        self.assertEqual(draft['steps'][-1]['env']['GH_TOKEN'], '${{ steps.dakota-token.outputs.token }}')
        self.assertNotIn('MERGE_QUEUE', str(workflow))
        health = read('.github/workflows/upstream-health.yml')
        self.assertEqual(health['permissions'], {'contents': 'read', 'actions': 'read'})

    def test_runtime_catalog_has_no_build_graph(self):
        source = (ROOT / 'lib/image-payload.nix').read_text()
        for legacy in ['eval-profile-graph', 'render-profile-artifacts', 'image-matrix', 'Containerfile']:
            self.assertNotIn(legacy, source)
        self.assertNotIn('kernel-next', source)
        self.assertNotIn('image-payload-next', (ROOT / 'modules/outputs.nix').read_text())

if __name__ == '__main__':
    unittest.main()
