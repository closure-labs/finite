"""Exercise packaged seed writers and the fixed schema-4 pure validation boundary."""
import hashlib
import importlib.util
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CATALOG = Path(os.environ["FINITE_HOME_CATALOG_PATH"])
SOURCE = Path(os.environ["FINITE_TEST_FOUNDATION_SOURCE"])
COMMAND = os.environ["FINITE_TEST_CLOUD_INIT_COMMAND"]


def yaml_json(contents):
    return json.loads(subprocess.run(["yq", "-o=json", "."], input=contents, text=True,
                                     capture_output=True, check=True).stdout)


class SeedFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / "seed"

    def arguments(self, *selections):
        return ["--foundation", "bluefin", "--user", "seed-target", "--output", str(self.output), *selections]

    def invoke(self, *selections):
        return subprocess.run([COMMAND, *self.arguments(*selections)], text=True, capture_output=True)


class SeedGeneration(SeedFixture):
    def test_default_profile_uses_the_catalog_writer_and_target_identity(self):
        result = self.invoke("--hardware", "generic-x86_64", "--roles", "support,developer", "--packages", "uv,jj")
        self.assertEqual(result.returncode, 0, result.stderr)
        profile = yaml_json((self.output / "profile.yaml").read_text())
        self.assertEqual(profile["schema"], 4)
        self.assertEqual(profile["roles"], ["developer", "support"])
        self.assertEqual(profile["packages"], ["jj", "uv"])
        self.assertEqual(profile["identity"], {"username": "seed-target", "homeDirectory": "/var/home/seed-target"})
        self.assertEqual(profile["capabilities"], [])
        self.assertEqual(profile["host"]["formFactor"], "generic")

    def test_invalid_selections_and_identity_leave_output_absent(self):
        for selection in (("--roles", "developer,developer"), ("--roles", "unknown"),
                          ("--packages", "jj,jj"), ("--user", "../escape")):
            with self.subTest(selection=selection):
                result = self.invoke("--hardware", "generic-x86_64", *selection)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.output.exists())

    def test_existing_output_is_preserved(self):
        self.output.mkdir()
        sentinel = self.output / "sentinel"
        sentinel.write_text("preserve")
        result = self.invoke("--hardware", "generic-x86_64")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sentinel.read_text(), "preserve")
        self.assertEqual(list(self.output.iterdir()), [sentinel])

    def test_host_and_capability_options_are_supported(self):
        result = self.invoke("--cpu", "amd", "--form-factor", "desktop", "--no-camera", "--capabilities", "")
        self.assertEqual(result.returncode, 0, result.stderr)
        value = yaml_json((self.output / "profile.yaml").read_text())
        self.assertEqual(value["host"]["cpu"], "amd")
        self.assertFalse(value["host"]["camera"])

    def test_iso_contains_matching_profile_and_cloud_init_metadata(self):
        result = self.invoke("--hardware", "dell-xps-9350-intel")
        self.assertEqual(result.returncode, 0, result.stderr)
        extracted = self.root / "extracted"
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(self.output / "seed.iso"),
                        "-extract", "/", str(extracted)], check=True, capture_output=True)
        for name in ("user-data", "meta-data"):
            self.assertEqual((extracted / name).read_bytes(), (self.output / name).read_bytes())
        user_data = (extracted / "user-data").read_text()
        self.assertTrue(user_data.startswith("#cloud-config\n"))
        parsed = yaml_json(user_data)
        self.assertFalse(parsed["ssh_pwauth"])
        entry = parsed["write_files"][0]
        self.assertEqual(entry["path"], "/etc/finite/home-profiles/seed-target.yaml")
        self.assertEqual(yaml_json(entry["content"]), yaml_json((self.output / "profile.yaml").read_text()))
        metadata = yaml_json((extracted / "meta-data").read_text())
        self.assertEqual(metadata["instance-id"], "finite-" + hashlib.sha256(user_data.encode()).hexdigest()[:16])
        self.assertIn("inert", result.stderr)
        self.assertTrue(all(path.stat().st_mode & 0o777 == 0o644 for path in self.output.iterdir()))


class CurrentSeedGeneration(SeedFixture):
    def test_mixed_roles_host_and_capabilities_match_actual_foundation_normalization(self):
        result = self.invoke("--roles", "support,productivity,developer", "--capabilities", "recording,office",
                             "--form-factor", "desktop", "--cpu", "intel", "--gpus", "amd-discrete,intel-integrated")
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = yaml_json((self.output / "profile.yaml").read_text())
        submitted = {"schema": 4, "foundation": "bluefin", "roles": ["support", "productivity", "developer"],
                     "capabilities": ["recording", "office"], "packages": [],
                     "identity": {"username": "seed-target", "homeDirectory": "/var/home/seed-target"}}
        host = {"formFactor": "desktop", "cpu": "intel", "gpus": ["amd-discrete", "intel-integrated"]}
        profile_file, host_file = self.root / "profile.json", self.root / "host.json"
        profile_file.write_text(json.dumps(submitted))
        host_file.write_text(json.dumps(host))
        expected = json.loads(subprocess.run(["nix-instantiate", "--store", "dummy://", "--eval", "--strict", "--json",
                    str(SOURCE / "lib/generate-profile.nix"), "--argstr", "profileFile", str(profile_file),
                    "--argstr", "hostFile", str(host_file)], check=True, text=True, capture_output=True).stdout)["profile"]
        self.assertEqual(actual, expected)
        self.assertEqual(actual["roles"], ["developer", "productivity", "support"])
        self.assertEqual(actual["capabilities"], ["office", "recording"])
        self.assertEqual(actual["host"]["gpus"], ["intel-integrated", "amd-discrete"])

    def test_dell_device_overrides_and_invalid_host_declarations(self):
        result = self.invoke("--hardware", "dell-xps-9350-intel", "--no-camera", "--fingerprint")
        self.assertEqual(result.returncode, 0, result.stderr)
        value = yaml_json((self.output / "profile.yaml").read_text())
        self.assertFalse(value["host"]["camera"])
        self.assertTrue(value["host"]["fingerprint"])
        for extra in (("--cpu", "amd"), ("--gpus", "intel-integrated,intel-integrated"),
                      ("--capabilities", "unknown"), ("--roles", "support,"),
                      ("--roles", '${builtins.abort "SEED_DATA_EXECUTED"}')):
            self.output = self.root / ("invalid-" + str(len(list(self.root.iterdir()))))
            result = self.invoke("--hardware", "dell-xps-9350-intel", *extra)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(self.output.exists())
            self.assertNotIn("error: SEED_DATA_EXECUTED", result.stderr)

    def test_bad_catalog_or_missing_generator_never_downgrades(self):
        baseline = json.loads(CATALOG.read_text())
        selected = self.root / "catalog.json"
        for changes in ({"profileSchema": 3}, {"schema": 3}, {"profileCapabilities": {"writeSchema": 3}}, {"profileCapabilities": None}):
            selected.write_text(json.dumps({**baseline, **changes}))
            result = subprocess.run([sys.executable, str(ROOT / "scripts/home/seed.py"), str(SOURCE / "lib/generate-profile.nix"),
                                     str(selected), *self.arguments()], text=True, capture_output=True)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(self.output.exists())
        result = subprocess.run([sys.executable, str(ROOT / "scripts/home/seed.py"), str(self.root / "missing-generator.nix"),
                                 str(CATALOG), *self.arguments()], text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("no bundled profile generator", result.stderr)
        self.assertFalse(self.output.exists())
        for field, name in (("foundations", "bluefin"), ("hardware", "dell-xps-9350-intel")):
            narrowed = json.loads(CATALOG.read_text())
            del narrowed[field][name]
            selected.write_text(json.dumps(narrowed))
            result = subprocess.run([sys.executable, str(ROOT / "scripts/home/seed.py"), str(SOURCE / "lib/generate-profile.nix"),
                                     str(selected), *self.arguments("--hardware", "dell-xps-9350-intel")],
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("incompatible", result.stderr)
            self.assertFalse(self.output.exists())
        for field, name in (("roles", "developer"), ("packages", "jj"), ("capabilities", "office")):
            narrowed = json.loads(CATALOG.read_text())
            del narrowed[field][name]
            selected.write_text(json.dumps(narrowed))
            result = subprocess.run([sys.executable, str(ROOT / "scripts/home/seed.py"), str(SOURCE / "lib/generate-profile.nix"),
                                     str(selected), *self.arguments("--" + field, name)], text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("outside the Finite image catalog", result.stderr)
            self.assertFalse(self.output.exists())

    def test_failed_publication_cleans_only_its_own_output_directory(self):
        spec = importlib.util.spec_from_file_location("finite_seed", ROOT / "scripts/home/seed.py")
        seed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(seed)
        args = seed.parser().parse_args(self.arguments())
        copyfile, run = shutil.copyfile, seed.run

        def fail_copy(source, destination):
            if source.name == "meta-data":
                raise OSError("injected publication failure")
            return copyfile(source, destination)

        with patch.object(seed.shutil, "copyfile", side_effect=fail_copy):
            with self.assertRaisesRegex(OSError, "injected publication failure"):
                seed.create(args, SOURCE / "lib/generate-profile.nix", CATALOG)
        self.assertFalse(self.output.exists())

        def concurrent_output(command, **kwargs):
            result = run(command, **kwargs)
            if command[0] == "xorriso":
                self.output.mkdir()
                (self.output / "sentinel").write_text("concurrent output")
            return result

        with patch.object(seed, "run", side_effect=concurrent_output):
            with self.assertRaises(FileExistsError):
                seed.create(args, SOURCE / "lib/generate-profile.nix", CATALOG)
        self.assertEqual((self.output / "sentinel").read_text(), "concurrent output")
        self.assertEqual(len(list(self.output.iterdir())), 1)

    def test_failed_iso_generation_and_dangling_output_preserve_existing_paths(self):
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        failing = fake_bin / "xorriso"
        failing.write_text("#!" + shutil.which("bash") + "\nexit 19\n")
        failing.chmod(0o755)
        env = {**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]}
        result = subprocess.run([sys.executable, str(ROOT / "scripts/home/seed.py"), str(SOURCE / "lib/generate-profile.nix"),
                                 str(CATALOG), *self.arguments()], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.output.exists())
        self.output.symlink_to(self.root / "absent-target")
        result = self.invoke()
        self.assertEqual(result.returncode, 2)
        self.assertTrue(self.output.is_symlink())
        self.assertFalse((self.root / "absent-target").exists())


class ProfileExport(SeedFixture):
    def invoke(self, *selections):
        return subprocess.run([os.environ["FINITE_TEST_PROFILE_EXPORT_COMMAND"],
                               *self.arguments(*selections)], text=True, capture_output=True)

    test_default_profile_uses_the_catalog_writer_and_target_identity = SeedGeneration.test_default_profile_uses_the_catalog_writer_and_target_identity
    test_invalid_selections_and_identity_leave_output_absent = SeedGeneration.test_invalid_selections_and_identity_leave_output_absent
    test_existing_output_is_preserved = SeedGeneration.test_existing_output_is_preserved
    test_host_and_capability_options_are_supported = SeedGeneration.test_host_and_capability_options_are_supported
    test_mixed_roles_host_and_capabilities_match_actual_foundation_normalization = CurrentSeedGeneration.test_mixed_roles_host_and_capabilities_match_actual_foundation_normalization
    test_dell_device_overrides_and_invalid_host_declarations = CurrentSeedGeneration.test_dell_device_overrides_and_invalid_host_declarations

    def test_profile_only_matches_legacy_without_iso_tooling(self):
        legacy = subprocess.run([COMMAND, *self.arguments("--hardware", "generic-x86_64")],
                                text=True, capture_output=True)
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        expected = (self.output / "profile.yaml").read_bytes()
        self.output = self.root / "profile-only"
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        failing = fake_bin / "xorriso"
        failing.write_text("#!" + shutil.which("bash") + "\nexit 19\n")
        failing.chmod(0o755)
        env = {**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]}
        result = subprocess.run([sys.executable, str(ROOT / "scripts/home/profile-export.py"),
                                 str(SOURCE / "lib/generate-profile.nix"), str(CATALOG),
                                 *self.arguments("--hardware", "generic-x86_64")],
                                env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p.name for p in self.output.iterdir()], ["profile.yaml"])
        self.assertEqual((self.output / "profile.yaml").read_bytes(), expected)
        self.assertEqual((self.output / "profile.yaml").stat().st_mode & 0o777, 0o644)
        self.assertIn("finite-home-init --profile", result.stderr)

    def test_profile_export_rejects_mismatched_catalog_without_fallback(self):
        catalog = json.loads(CATALOG.read_text())
        catalog["profileSchema"] = 3
        invalid = self.root / "invalid-catalog.json"
        invalid.write_text(json.dumps(catalog))
        result = subprocess.run([sys.executable, str(ROOT / "scripts/home/profile-export.py"),
                                 str(SOURCE / "lib/generate-profile.nix"), str(invalid),
                                 *self.arguments()], text=True, capture_output=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("schema-4", result.stderr)
        self.assertFalse(self.output.exists())

    def test_failed_copy_and_dangling_output_are_safe(self):
        spec = importlib.util.spec_from_file_location("finite_seed", ROOT / "scripts/home/seed.py")
        seed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(seed)
        args = seed.parser().parse_args(self.arguments())
        with patch.object(seed.shutil, "copyfile", side_effect=OSError("injected failure")):
            with self.assertRaisesRegex(OSError, "injected failure"):
                seed.create(args, SOURCE / "lib/generate-profile.nix", CATALOG, profile_only=True)
        self.assertFalse(self.output.exists())
        self.output.symlink_to(self.root / "absent-target")
        result = self.invoke()
        self.assertEqual(result.returncode, 2)
        self.assertTrue(self.output.is_symlink())
        self.assertFalse((self.root / "absent-target").exists())


if __name__ == "__main__":
    unittest.main()
