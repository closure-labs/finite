import hashlib
import importlib.util
import json
import re
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts/ci'))
spec = importlib.util.spec_from_file_location('native_selector', ROOT/'scripts/ci/native-nix-selection.py')
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)


class Selection(unittest.TestCase):
    def test_missing_comparison_requires_vm(self):
        self.assertTrue(module.required(None))

    def test_native_input_groups_require_vm(self):
        for path in ('flake.lock', 'flake.nix', 'lib/native-nix-backport.nix',
            'patches/nix/completed-resume-416.patch', 'patches/nix/determinate-required-userns.patch',
            'patches/nix/rejected-import-lock.patch', 'patches/nix/determinate-rejected-import-lock.patch',
            'sources/determinate-nix.json',
            'files/scripts/lib/install-determinate-nix.sh',
            'files/system/usr/libexec/finite/install-native-nix-runtime',
            'files/system/usr/lib/systemd/system/nix-daemon.service',
            'scripts/bluebuild/vm-acceptance.sh', 'lib/image-payload.nix'):
            with self.subTest(path=path): self.assertTrue(module.required([path]))

    def test_unrelated_documentation(self):
        self.assertFalse(module.required(['docs/README.md']))

    def test_mixed_paths_remain_required(self):
        self.assertTrue(module.required(['docs/README.md', 'flake.lock']))


class Switch(unittest.TestCase):
    """sources/determinate-nix.json nativeBackport: object keeps the backport, null retires it."""

    def test_payload_references_the_backport_only_behind_the_switch(self):
        text = (ROOT/'lib/image-payload.nix').read_text()
        start = text.index("nativeRuntime = lib.optionalString (determinate.nativeBackport != null) ''\n")
        end = text.index("\n  '';\n", start)
        outside = text[:start]+text[end:]
        # `native` is bound once (lazily) and used nowhere outside the guarded
        # text, so a retired payload never evaluates the native-nix input.
        self.assertEqual(re.findall(r'\bnative\.|\$\{native\b', outside), [])
        self.assertGreater(len(re.findall(r'\bnative\.', text[start:end])), 0)
        self.assertIn('native = import ./native-nix-backport.nix {', outside)
        self.assertNotIn('nix-runtime', outside)
        self.assertEqual(outside.count('${nativeRuntime}'), 1)
        self.assertNotIn('native-nix-backport', (ROOT/'lib/ci-payload.nix').read_text())
        self.assertNotIn('native-nix-backport', (ROOT/'modules/outputs.nix').read_text())

    def test_pin_matches_the_locked_input_and_patch(self):
        backport = json.loads((ROOT/'sources/determinate-nix.json').read_text())['nativeBackport']
        if backport is None:
            return
        self.assertEqual(set(backport), {'patchSha256', 'revision'})
        if (ROOT/'flake.nix').is_file():
            self.assertIn('native-nix.url = "github:DeterminateSystems/nix-src/'+backport['revision']+'";',
                          (ROOT/'flake.nix').read_text())
        patch = ROOT/'patches/nix/completed-resume-416.patch'
        if patch.is_file():  # Not part of every hermetic check source.
            self.assertEqual(hashlib.sha256(patch.read_bytes()).hexdigest(), backport['patchSha256'])
        nix = (ROOT/'lib/native-nix-backport.nix').read_text()
        self.assertIn('assert upstream.rev == backport.revision;', nix)
        self.assertIn('== backport.patchSha256;', nix)

    def test_uki_sandbox_patch_is_pinned(self):
        patch = ROOT/'patches/nix/determinate-required-userns.patch'
        digest = hashlib.sha256(patch.read_bytes()).hexdigest()
        nix = (ROOT/'lib/native-nix-backport.nix').read_text()
        self.assertIn(f'assert builtins.hashFile "sha256" ../{patch.relative_to(ROOT)} == "{digest}";', nix)
        self.assertIn('patch -p3 --fuzz=0 < ${userNamespacePatch}', nix)

    def test_rejected_import_patches_are_pinned_in_both_runtimes(self):
        for provider, expression in (('community', 'community'), ('determinate', 'native')):
            nix = (ROOT / 'lib' / f'{expression}-nix-backport.nix').read_text()
            for prefix, name in (('', 'importLockPatch'), (provider+'-', 'importPathPatch')):
                with self.subTest(provider=provider, patch=name):
                    patch = ROOT / 'patches/nix' / f'{prefix}rejected-import-lock.patch'
                    digest = hashlib.sha256(patch.read_bytes()).hexdigest()
                    self.assertIn(f'path = ../{patch.relative_to(ROOT)};', nix)
                    self.assertIn(f'assert builtins.hashFile "sha256" {name} == "{digest}";', nix)
                    self.assertIn(f'patch -p3 --fuzz=0 < ${{{name}}}', nix)

    def test_rejected_import_check_in_isolation_and_on_the_daemon(self):
        for script in ('check-provider-runtime.sh', 'test-provider-switch.sh'):
            with self.subTest(script=script):
                source = (ROOT / 'scripts/dakota' / script).read_text()
                self.assertRegex(source, r'check-native-nix-nars[.]py[^\n]* --check-rejection\b')

    def test_switch_file_selects_the_migration_vm(self):
        self.assertTrue(module.required(['sources/determinate-nix.json']))


if __name__ == '__main__': unittest.main()
