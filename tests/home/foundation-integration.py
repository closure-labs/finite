"""Finite owns OS adapters; Foundation owns the Home Manager implementation."""
import os
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CAPABILITIES = {"schema": 1, "initializeSchemas": [4], "normalizeSchemas": [4], "editSchemas": [4],
                "writeSchema": 4, "catalogSchemas": [4], "softwarePackages": 1}


class FoundationIntegration(unittest.TestCase):
    def test_bootstrap_uses_bundled_foundation_nh_only_for_profile_initialization(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'foundation'
            (source / 'scripts').mkdir(parents=True)
            (source / 'scripts/home.py').write_text(
                'import json, shutil, sys\nprint(json.dumps([shutil.which("nh"), *sys.argv[1:]]))\n')
            tools = root / 'tools'
            tools.mkdir()
            (tools / 'nh').touch(mode=0o755)
            nix = root / 'selected-nix'
            nix.write_text(f'#!{sys.executable}\n' + '''
import os, sys
expected = "path:" + os.environ["FINITE_FOUNDATION_SOURCE"] + "#lib.inputs.nixpkgs-weekly.legacyPackages.x86_64-linux.nh"
assert sys.argv[1:6] == ["shell", "--no-update-lock-file", "--no-write-lock-file", expected, "--command"]
if "NIX_FAILURE" in os.environ:
    sys.exit(9)
os.environ["PATH"] = os.path.join(os.environ["PATH"], "tools")
os.execv(sys.argv[6], sys.argv[6:])
''')
            nix.chmod(0o755)
            shim = root / 'home-init'
            shim.write_text((ROOT / 'files/system/usr/libexec/finite/home-init').read_text().replace(
                '/usr/bin/python3', sys.executable))

            def initialize(*args, **overrides):
                return subprocess.run([shutil.which('bash'), str(shim), *args], capture_output=True, text=True,
                                      env=dict(os.environ, PATH=str(root), FINITE_FOUNDATION_SOURCE=str(source),
                                               FINITE_NIX_COMMAND=str(nix), **overrides))

            query = initialize('--capabilities', NIX_FAILURE='1')
            self.assertEqual(query.returncode, 0, query.stderr)
            self.assertEqual(json.loads(query.stdout), [None, 'init', '--capabilities'])
            for args in (['--profile', 'a profile.json'], ['--check', '--profile=seed.yaml']):
                result = initialize(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), [str(tools / 'nh'), 'init', *args])
            failed = initialize('--profile', 'seed.yaml', NIX_FAILURE='1')
            self.assertEqual(failed.returncode, 9)
            self.assertEqual(failed.stdout, '')

    def test_shims_delegate_to_the_selected_source(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)
            (source / "scripts").mkdir()
            (source / "scripts/home.py").write_text("import sys\nprint('|'.join(sys.argv[1:]))\n")
            for command, operation in (("usr/libexec/finite/home-init", "init"),
                                       ("usr/bin/finite-home-update", "update"),
                                       ("usr/bin/finite-home-migrate", "migrate"),
                                       ("usr/bin/finite-app-status", "status")):
                # Fedora provides /usr/bin/python3; the Nix sandbox supplies a store interpreter.
                shim = source / "shim"
                shim.write_text((ROOT / "files/system" / command).read_text().replace(
                    "/usr/bin/python3", sys.executable))
                # Resolve Bash from the test toolchain before isolating PATH so
                # neither host paths nor an installed Foundation affect dispatch.
                result = subprocess.run([shutil.which("bash"), str(shim), "--check"],
                                        env=dict(os.environ, PATH=str(source), FINITE_FOUNDATION_SOURCE=str(source)),
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), operation + "|--check")

    def test_update_prefers_installed_foundation_and_propagates_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)
            modern = source / 'foundation'
            modern.write_text(f'#!{shutil.which("bash")}\nprintf "%s\\n" "$*"\nexit "${{MODERN_STATUS:-0}}"\n')
            modern.chmod(0o755)
            for status in (0, 7):
                with self.subTest(status=status):
                    result = subprocess.run([shutil.which('bash'), str(ROOT / 'files/system/usr/bin/finite-home-update'), '--check'],
                                            env=dict(os.environ, PATH=str(source),
                                                     MODERN_STATUS=str(status), FINITE_FOUNDATION_SOURCE='/does-not-exist'),
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, status, result.stderr)
                    self.assertEqual(result.stdout.strip(), 'home update --check')

    def test_existing_user_configuration_skips_login_initialization(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("flake.nix", "flake.lock", "profile.json"):
                (root / name).write_text("user-owned configuration")
            result = subprocess.run(["bash", str(ROOT / "files/system/usr/libexec/finite/home-first-login")],
                                    env=dict(os.environ, FINITE_HOME_FLAKE_PATH=str(root),
                                             FINITE_NIX_COMMAND="/does-not-exist", FINITE_NIX_WAIT_SECONDS="0"),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "flake.nix").read_text(), "user-owned configuration")


class FirstLoginReaders(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.saved = self.root / "saved.json"
        self.seed = self.root / "seed.yaml"
        self.home = self.root / "home-manager"
        self.log = self.root / "events.jsonl"
        self.catalog = self.root / "catalog.json"
        self.catalog.write_text(json.dumps({
            "schema": 4, "profileSchema": 4, "profileCapabilities": CAPABILITIES,
            "foundations": {"bluefin": {"name": "bluefin"}},
            "hardware": {model: {"imageHardware": ["generic-x86_64"]}
                         for model in ("generic-x86_64", "dell-xps-9350-intel")},
            "roles": {"support": {"label": "Support", "order": 30},
                      "productivity": {"label": "Office and mail", "order": 20},
                      "developer": {"label": "Developer", "order": 10}},
        }))
        self.running = self.root / "running.json"
        self.running.write_text(json.dumps({"foundation": "bluefin", "hardware": "generic-x86_64"}))
        for command in ("nix", "systemctl", "home-init", "zenity"):
            executable = self.bin / command
            executable.write_text(f"#!{sys.executable}\n" + '''import json, os, sys
from pathlib import Path
command = Path(sys.argv[0]).name
with Path(os.environ["LOGIN_LOG"]).open("a") as stream:
    event = [command, *sys.argv[1:]]
    if command == "home-init" and "--profile" in sys.argv:
        event.append(Path(sys.argv[sys.argv.index("--profile") + 1]).read_text())
    stream.write(json.dumps(event) + "\\n")
if command == "home-init":
    if "--capabilities" in sys.argv:
        print(os.environ["LOGIN_CAPABILITIES"])
        sys.exit(int(os.environ.get("LOGIN_CAPABILITY_STATUS", "0")))
    sys.exit(int(os.environ.get("LOGIN_INIT_STATUS", "0")))
if command == "zenity" and "--list" in sys.argv:
    print(os.environ.get("LOGIN_ROLES", "developer,support"))
    sys.exit(int(os.environ.get("LOGIN_DIALOG_STATUS", "0")))
''')
            executable.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                        FINITE_HOME_PROFILE_PATH=str(self.saved), FINITE_HOME_FLAKE_PATH=str(self.home),
                        FINITE_PROVISIONED_PROFILE_PATH=str(self.seed), FINITE_RUNNING_PROFILE_PATH=str(self.running),
                        FINITE_FOUNDATION_CATALOG=str(self.catalog), FINITE_NIX_COMMAND=str(self.bin / "nix"),
                        FINITE_NIX_WAIT_SECONDS="0", FINITE_HOME_INIT_COMMAND=str(self.bin / "home-init"),
                        FINITE_DMI_ROOT=str(self.root / "no-dmi"), LOGIN_LOG=str(self.log),
                        LOGIN_CAPABILITIES=json.dumps(CAPABILITIES))

    def run_login(self, **overrides):
        before = {path: path.read_bytes() for path in (self.saved, self.seed) if path.is_file()}
        self.log.unlink(missing_ok=True)
        result = subprocess.run(["bash", str(ROOT / "files/system/usr/libexec/finite/home-first-login")],
                                env={**self.env, **overrides}, text=True, capture_output=True)
        for path, contents in before.items():
            self.assertEqual(path.read_bytes(), contents)
        events = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        self.assertFalse(self.home.exists())
        return result, events

    def selections(self, events):
        return [event for event in events if event[0] == "home-init" and "--profile" in event]

    def test_legacy_saved_profiles_are_rejected_without_replacement(self):
        for schema in (1, 2, 3):
            self.saved.write_text(json.dumps({"schema": schema, "roles": ["developer"], "packages": []}))
            with self.subTest(schema=schema):
                result, events = self.run_login()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.selections(events), [])
                self.assertFalse(any("--list" in event for event in events))

    def test_legacy_seed_is_rejected_without_replacement(self):
        self.seed.write_text("schema: 2\nroles: [developer]\n")
        result, events = self.run_login()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.selections(events), [])
        self.assertFalse(any("--list" in event for event in events))
        self.assertIn("must use schema 4", result.stderr)

    def test_saved_profile_takes_precedence_over_seed(self):
        self.saved.write_text('{"schema":4,"roles":["developer"]}')
        self.seed.write_text("schema: 4\nroles: [support]\n")
        result, events = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.selections(events)[0][2], str(self.saved))

    def test_unsupported_or_malformed_saved_profile_never_selects_a_replacement(self):
        self.seed.write_text("schema: 4\nroles: [support]\n")
        for content in ('{"schema":5}', '{"schema":true}', '{}', 'not: [valid yaml', ''):
            self.saved.write_text(content)
            with self.subTest(content=content):
                result, events = self.run_login()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.selections(events), [])
                self.assertFalse(any("--list" in event for event in events))

    def test_helper_validation_failure_does_not_open_selector_or_use_seed(self):
        self.saved.write_text('{"schema":4,"roles":["unknown","unknown"]}')
        self.seed.write_text("schema: 4\n")
        result, events = self.run_login(LOGIN_INIT_STATUS="2")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.selections(events)), 1)
        self.assertEqual(self.selections(events)[0][2], str(self.saved))
        self.assertFalse(any("--list" in event for event in events))

    def test_dangling_saved_profile_is_preserved_without_replacement(self):
        self.saved.symlink_to(self.root / "missing-profile.json")
        self.seed.write_text("schema: 4\n")
        result, events = self.run_login()
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.saved.is_symlink())
        self.assertEqual(self.selections(events), [])
        self.assertFalse(any("--list" in event for event in events))

    def test_seed_yaml_is_used_only_without_saved_profile(self):
        self.seed.write_text("schema: 4\nroles: [developer]\npackages: []\n")
        result, events = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.selections(events)[0][2], str(self.seed))

    def test_helper_without_capabilities_is_rejected(self):
        self.saved.write_text(json.dumps({"schema": 4}))
        result, events = self.run_login(LOGIN_CAPABILITY_STATUS="2")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.selections(events), [])
        self.assertFalse(any("--list" in event for event in events))

    def test_schema_four_saved_and_seeded_profiles_follow_actual_helper_capabilities(self):
        reader = {**CAPABILITIES, "initializeSchemas": [4], "normalizeSchemas": [4]}
        value = {"schema": 4, "roles": ["developer", "productivity"], "packages": [],
                 "capabilities": ["recording"], "custom": {"retain": True}}
        for path in (self.saved, self.seed):
            self.saved.unlink(missing_ok=True)
            self.seed.unlink(missing_ok=True)
            path.write_text(json.dumps(value))
            with self.subTest(path=path):
                result, events = self.run_login(LOGIN_CAPABILITIES=json.dumps(reader))
                self.assertEqual(result.returncode, 0, result.stderr)
                selected = self.selections(events)
                self.assertEqual(len(selected), 1)
                self.assertEqual(selected[0][2], str(path))
                self.assertEqual(json.loads(selected[0][-1]), value)
                self.assertFalse(any("--list" in event for event in events))

    def test_schema_three_is_not_regenerated_even_with_a_valid_schema_four_seed(self):
        value = {"schema": 3, "roles": ["family"], "capabilities": ["notes"], "custom": "retain"}
        self.saved.write_text(json.dumps(value))
        self.seed.write_text("schema: 4\nroles: [developer]\n")
        result, events = self.run_login()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.selections(events), [])
        self.assertFalse(any("--list" in event for event in events))

    def test_explicit_malformed_helper_capabilities_fail(self):
        self.saved.write_text('{"schema":4}')
        for value in ("not JSON", "{}", "null", json.dumps({**CAPABILITIES, "initializeSchemas": []})):
            with self.subTest(value=value):
                result, events = self.run_login(LOGIN_CAPABILITIES=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.selections(events), [])

    def test_partial_consumer_is_preserved_without_invoking_helper(self):
        self.home.mkdir()
        self.home.joinpath("customize.nix").write_text("private customization")
        result = subprocess.run(["bash", str(ROOT / "files/system/usr/libexec/finite/home-first-login")],
                                env=self.env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.home.joinpath("customize.nix").read_text(), "private customization")
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertFalse(any(event[0] == "home-init" for event in events))

    def test_fresh_choices_use_catalog_labels_and_order(self):
        result, events = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        dialog = next(event for event in events if "--list" in event)
        self.assertIn("--hide-column=3", dialog)
        self.assertIn("--print-column=3", dialog)
        start = dialog.index("FALSE")
        self.assertEqual(dialog[start:], ["FALSE", "Developer", "developer", "FALSE", "Office and mail",
                                          "productivity", "FALSE", "Support", "support"])
        generated = json.loads(self.selections(events)[0][-1])
        self.assertEqual(generated, {"schema": 4, "foundation": "bluefin", "hardware": "generic-x86_64",
                                     "roles": ["developer", "support"], "packages": [], "capabilities": [], "identity": {}})

    def test_finite_preset_is_used_when_the_bundled_catalog_supports_it(self):
        catalog = json.loads(self.catalog.read_text())
        catalog["foundations"]["bluefin-dx"] = catalog["foundations"]["bluefin"]
        for edition, base in (("finite", "bluefin"), ("finite-dev", "bluefin-dx"),
                              ("finite-native", "bluefin"), ("finite-native-dev", "bluefin-dx")):
            self.running.write_text(json.dumps({"profile": edition, "foundation": base, "hardware": "generic-x86_64"}))
            for modern in (False, True):
                with self.subTest(edition=edition, modern=modern):
                    candidate = {**catalog, "foundations": dict(catalog["foundations"])}
                    if modern:
                        candidate["foundations"]["finite"] = candidate["foundations"][base]
                    self.catalog.write_text(json.dumps(candidate))
                    result, events = self.run_login()
                    self.assertEqual(result.returncode, 0, result.stderr)
                    generated = json.loads(self.selections(events)[0][-1])
                    self.assertEqual(generated["foundation"], "finite" if modern else base)

    def test_catalog_without_capabilities_is_rejected(self):
        value = json.loads(self.catalog.read_text())
        del value["profileCapabilities"]
        self.catalog.write_text(json.dumps(value))
        result, events = self.run_login()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.selections(events), [])
        self.assertFalse(any("--list" in event for event in events))

    def test_newer_helper_does_not_change_the_fresh_login_writer_format(self):
        future = {**CAPABILITIES, "initializeSchemas": [4, 5], "normalizeSchemas": [4, 5], "writeSchema": 5}
        result, events = self.run_login(LOGIN_CAPABILITIES=json.dumps(future))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.selections(events)[0][-1])["schema"], 4)

    def test_current_catalog_validates_dell_hardware_against_the_running_image(self):
        dmi = self.root / "dmi"
        dmi.mkdir()
        (dmi / "sys_vendor").write_text("Dell Inc.")
        (dmi / "product_name").write_text("XPS 13 9350")
        result, events = self.run_login(FINITE_DMI_ROOT=str(dmi))
        self.assertEqual(result.returncode, 0, result.stderr)
        generated = json.loads(self.selections(events)[0][-1])
        self.assertEqual(generated["hardware"], "dell-xps-9350-intel")
        catalog = json.loads(self.catalog.read_text())
        catalog["hardware"]["dell-xps-9350-intel"]["imageHardware"] = ["other"]
        self.catalog.write_text(json.dumps(catalog))
        result, events = self.run_login(FINITE_DMI_ROOT=str(dmi))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.selections(events), [])
        self.assertFalse(any("--list" in event for event in events))

    def test_current_writer_rejects_an_incapable_helper_before_selection(self):
        old = {**CAPABILITIES, "initializeSchemas": [3], "normalizeSchemas": [3], "writeSchema": 3}
        result, events = self.run_login(LOGIN_CAPABILITIES=json.dumps(old))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.selections(events), [])
        self.assertFalse(any("--list" in event for event in events))

    def test_declared_profile_schema_must_match_selected_writer(self):
        value = json.loads(self.catalog.read_text())
        value["profileSchema"] = 2
        self.catalog.write_text(json.dumps(value))
        result, events = self.run_login()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any("--list" in event for event in events))

    def test_current_catalog_does_not_override_saved_profile_precedence(self):
        self.saved.write_text('{"schema":4,"roles":["support"]}')
        result, events = self.run_login()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.selections(events)[0][2], str(self.saved))
        self.assertFalse(any("--list" in event for event in events))

    def test_fresh_catalog_mismatch_prevents_selector_and_writer(self):
        baseline = json.loads(self.catalog.read_text())
        for change in ({"writeSchema": 2}, {"catalogSchemas": [3]}, {"initializeSchemas": [True]},
                       {"initializeSchemas": [4, 4]}, {"normalizeSchemas": []}):
            value = {**baseline, "profileCapabilities": {**baseline["profileCapabilities"], **change}}
            self.catalog.write_text(json.dumps(value))
            with self.subTest(change=change):
                result, events = self.run_login()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.selections(events), [])
                self.assertFalse(any("--list" in event for event in events))

    def test_cancelled_fresh_dialog_never_initializes(self):
        result, events = self.run_login(LOGIN_DIALOG_STATUS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.selections(events), [])


class UpdateSequence(unittest.TestCase):
    """Run real Just; substitute only host paths and external update commands."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.temporary = self.root / "temporary"
        self.temporary.mkdir()
        self.runtime = self.root / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.log = self.root / "events.jsonl"
        self.upstream = self.root / "update.just"
        self.wrapper = self.root / "custom.just"
        self.ostree_booted = self.root / "ostree-booted"
        self.ostree_booted.touch()
        self.hook = self.root / "update-shell-env"
        original_hook = ROOT / "files/system/usr/libexec/finite/lib/update-shell-env"
        self.hook.write_text(original_hook.read_text().replace("/run/ostree-booted", str(self.ostree_booted)))
        self.policy = self.root / "rpm-ostreed.conf"
        self.policy.write_text("LockLayering=false\n")
        config = self.root / "config/home-manager"
        config.mkdir(parents=True)
        self.lock = config / "flake.lock"
        self.lock.write_text(json.dumps({"root": "root", "nodes": {"root": {"inputs": {"foundation": "foundation"}}}}))
        for name in ("systemctl", "rpm-ostree", "sudo", "flatpak", "brew", "finite-home-update"):
            command = self.bin / name
            command.write_text(f"#!{sys.executable}\n" + '''import json, os, sys
from pathlib import Path
name, args = Path(sys.argv[0]).name, sys.argv[1:]
with Path(os.environ["UPDATE_LOG"]).open("a") as stream:
    stream.write(json.dumps([name, *args]) + "\\n")
if name == "systemctl":
    sys.exit(0 if args[0] == "cat" or os.environ.get("UPDATE_BUSY") == "true" else 1)
if name == "flatpak" and args == ["remotes"]:
    for scope in os.environ.get("UPDATE_REMOTES", "system,user").split(","):
        if scope: print("flathub " + scope)
    sys.exit(int(os.environ.get("UPDATE_REMOTES_STATUS", "0")))
stage = ("os" if name in ("rpm-ostree", "sudo") else
         "user-flatpak" if name == "flatpak" and "--user" in args else
         "system-flatpak" if name == "flatpak" else
         "foundation" if name == "finite-home-update" else name)
if os.environ.get("UPDATE_FAIL") == stage:
    print("injected " + stage + " failure", file=sys.stderr)
    sys.exit(17)
''')
            command.chmod(0o755)
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ("BASH_ENV", "SHELLOPTS", "BASHOPTS")}
        self.env.update(PATH=str(self.bin) + os.pathsep + os.environ["PATH"], UPDATE_LOG=str(self.log),
                        XDG_CONFIG_HOME=str(self.root / "config"), TMPDIR=str(self.temporary),
                        XDG_RUNTIME_DIR=str(self.runtime))
        self.install_upstream((ROOT / "tests/home/fixtures/bluefin-update.just").read_text())
        self.install_wrapper()

    def install_upstream(self, contents):
        self.upstream.write_text(contents.replace("/usr/bin/bash", shutil.which("bash"))
                                 .replace("/etc/rpm-ostreed.conf", str(self.policy))
                                 .replace("/var/home/linuxbrew/.linuxbrew/bin/brew", str(self.bin / "brew")))

    def install_wrapper(self, *, uid="1000", hook=None):
        # EUID is readonly in Bash. Only this test copy substitutes its value;
        # the installed recipe has no test switch or root-check bypass.
        contents = (ROOT / "files/system/usr/share/ublue-os/just/60-custom.just").read_text()
        self.wrapper.write_text(contents.replace("#!/usr/bin/env bash", "#!" + shutil.which("bash"))
                                .replace('"$EUID"', '"' + uid + '"')
                                .replace("/usr/libexec/finite/lib/update-shell-env", str(hook or self.hook))
                                .replace("/usr/share/ublue-os/just/update.just", str(self.upstream)))

    def invoke(self, **changes):
        self.log.unlink(missing_ok=True)
        result = subprocess.run(["just", "--justfile", str(self.wrapper), "update"],
                                env={**self.env, **changes}, text=True, capture_output=True)
        events = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        self.assertEqual(list(self.temporary.iterdir()), [], "Update guard leaked temporary state")
        actions = []
        for name, *args in events:
            if name in ("rpm-ostree", "sudo"):
                actions.append("os")
            elif name == "flatpak" and args[0] == "update":
                actions.append("user-flatpak" if "--user" in args else "system-flatpak")
            elif name in ("brew", "finite-home-update"):
                actions.append("foundation" if name == "finite-home-update" else name)
        return result, events, actions

    def test_order_on_both_os_update_paths(self):
        for policy, os_command in (("LockLayering=false", "rpm-ostree"), ("LockLayering=true", "sudo")):
            with self.subTest(policy=policy):
                self.policy.write_text(policy + "\n")
                result, events, actions = self.invoke()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(actions, ["os", "system-flatpak", "user-flatpak", "brew", "foundation"])
                self.assertTrue(any(event[0] == os_command for event in events))

    def test_non_ostree_boot_routes_layering_config_to_bootc(self):
        self.ostree_booted.unlink()
        result, events, actions = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(actions, ["os", "system-flatpak", "user-flatpak", "brew", "foundation"])
        self.assertIn(["sudo", "bootc", "upgrade"], events)
        self.assertNotIn(["rpm-ostree", "upgrade"], events)

    def test_each_failed_update_blocks_all_later_stages(self):
        stages = ["os", "system-flatpak", "user-flatpak", "brew", "foundation"]
        for policy in ("LockLayering=false", "LockLayering=true"):
            self.policy.write_text(policy + "\n")
            for index, stage in enumerate(stages):
                with self.subTest(policy=policy, stage=stage):
                    result, _, actions = self.invoke(UPDATE_FAIL=stage)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(actions, stages[:index + 1])
                    self.assertIn("injected " + stage + " failure", result.stderr)

    def test_intentional_brew_and_flatpak_skips_reach_foundation(self):
        (self.bin / "brew").unlink()
        result, _, actions = self.invoke(UPDATE_REMOTES="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(actions, ["os", "foundation"])

    def test_upstream_conditional_pipeline_semantics_are_preserved(self):
        # Upstream tests grep's result, not the producer's status. Enabling
        # pipefail here would silently skip both updates despite valid rows.
        result, _, actions = self.invoke(UPDATE_REMOTES_STATUS="19")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(actions, ["os", "system-flatpak", "user-flatpak", "brew", "foundation"])

    def test_busy_automatic_updater_blocks_foundation(self):
        result, _, actions = self.invoke(UPDATE_BUSY="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(actions, [])

    def test_root_is_rejected_before_any_delegation(self):
        self.install_wrapper(uid="0")
        result, events, actions = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(events, [])
        self.assertEqual(actions, [])
        self.assertIn("desktop user", result.stderr)

    def test_missing_hook_is_rejected_before_any_delegation(self):
        self.install_wrapper(hook=self.root / "missing-hook")
        result, events, _ = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(events, [])
        self.assertIn("Missing Finite update shell hook", result.stderr)

    def test_upstream_without_bash_hook_never_reaches_foundation(self):
        self.upstream.write_text(f"update:\n    #!{sys.executable}\n    print('upstream completed')\n")
        result, _, actions = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(actions, [])
        self.assertIn("did not run", result.stderr)

    def test_nested_bash_tool_receives_no_hook_or_strict_options(self):
        nested = self.bin / "nested-tool"
        report = self.root / "nested-report"
        nested.write_text(f"#!{shutil.which('bash')}\n" +
                          'printf "%s\\n" "$-" "${BASH_ENV-unset}" "${FINITE_UPDATE_SHELL_MARKER-unset}" "$SHELLOPTS" > "$UPDATE_REPORT"\n' +
                          'false\nprintf "continued\\n" >> "$UPDATE_REPORT"\n')
        nested.chmod(0o755)
        self.upstream.write_text(self.upstream.read_text().replace("    # rpm-ostree used", "    nested-tool\n    # rpm-ostree used"))
        result, _, actions = self.invoke(UPDATE_REPORT=str(report))
        self.assertEqual(result.returncode, 0, result.stderr)
        flags, startup, marker, shell_options, continued = report.read_text().splitlines()
        self.assertNotIn("e", flags)
        self.assertNotIn("u", flags)
        self.assertNotIn("pipefail", shell_options.split(":"))
        self.assertEqual((startup, marker, continued), ("unset", "unset", "continued"))
        self.assertEqual(actions[-1], "foundation")

    def test_legacy_consumer_skips_only_foundation(self):
        self.lock.write_text(json.dumps({"root": "root", "nodes": {"root": {"inputs": {}}}}))
        result, _, actions = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(actions, ["os", "system-flatpak", "user-flatpak", "brew"])
        self.assertIn("finite-home-migrate", result.stdout)


if __name__ == "__main__":
    unittest.main()
