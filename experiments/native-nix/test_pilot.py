"""Local recipe and image configuration contracts for the Fedora Nix pilot."""
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

from prepare import PROFILE, SCRIPT, pilot_recipe, prepare

DIRECTORY = Path(__file__).resolve().parent
ROOT = DIRECTORY.parents[1]
SOURCE = ROOT / 'recipes/finite-native.yml'


class Pilot(unittest.TestCase):
    def test_uses_the_exact_native_pin_and_a_validation_only_identity(self):
        native = yaml.safe_load(SOURCE.read_text())
        pilot = pilot_recipe(SOURCE.read_text())
        for field in ('base-image', 'image-version', 'blue-build-tag', 'cosign-version'):
            self.assertEqual(pilot[field], native[field])
        self.assertEqual(pilot['modules'][:-1], native['modules'])
        self.assertEqual(pilot['modules'][-1], {'type': 'script@v1', 'scripts': [SCRIPT]})
        self.assertEqual(pilot['name'], PROFILE)
        self.assertEqual(pilot['labels']['io.finite.profile'], PROFILE)
        self.assertEqual(pilot['labels']['io.finite.validation-only'], 'true')
        self.assertEqual(pilot['alt-tags'], ['local-validation'])

    def test_rejects_floating_base_and_an_already_staged_context(self):
        native = yaml.safe_load(SOURCE.read_text())
        native['image-version'] = 'latest'
        with self.assertRaisesRegex(ValueError, 'digest-pinned'):
            pilot_recipe(yaml.safe_dump(native))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'recipes').mkdir()
            (root / 'files/scripts').mkdir(parents=True)
            baseline = root / 'recipes/finite-native.yml'
            source = SOURCE.read_text()
            baseline.write_text(source)
            recipe = prepare(root)
            self.assertEqual(yaml.safe_load(recipe.read_text()), pilot_recipe(source))
            self.assertEqual((root / 'files/scripts' / SCRIPT).read_text(), (DIRECTORY / SCRIPT).read_text())
            with self.assertRaisesRegex(ValueError, 'already exists'):
                prepare(root)
            self.assertEqual(baseline.read_text(), source)

    def test_build_module_and_guest_probe_are_valid_bash(self):
        for path in (DIRECTORY / SCRIPT, DIRECTORY / 'probe.sh'):
            with self.subTest(path=path):
                subprocess.run(['bash', '-n', path], check=True)

    def test_daemon_uses_immutable_policy_and_preserves_the_store_mount(self):
        script = (DIRECTORY / SCRIPT).read_text()
        self.assertIn('ExecStart=/usr/bin/nix-daemon\n', script)
        self.assertIn('Requires=nix-daemon.socket finite-nix-runtime.service\n', script)
        self.assertIn('Environment=NIX_CONF_DIR=/usr/lib/finite/fedora-nix-pilot\n', script)
        self.assertIn('UnsetEnvironment=NIX_CONFIG\n', script)
        for setting in ('build-users-group = nixbld', 'trusted-users = root', 'require-sigs = true', 'sandbox = true'):
            self.assertIn(setting+'\n', script)
        self.assertIn('ExecStart=/usr/bin/test -d /nix/store\n', script)
        self.assertIn('"$units/multi-user.target.wants/determinate-nixd.socket"', script)
        self.assertNotIn('provision-determinate-nix', script)


if __name__ == '__main__':
    unittest.main()
