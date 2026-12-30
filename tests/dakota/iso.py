"""Validate receipts and guest delivery for Dakota ISO qualification."""
import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import socket
import stat
import subprocess
import tempfile
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

ROOT = Path(__file__).resolve().parents[2]
HARNESS = runpy.run_path(str(ROOT / "scripts/dakota/qualify-dakota-iso.py"))
INSTALL = runpy.run_path(str(ROOT / "scripts/dakota/qualify-iso-install.py"))
MOK = runpy.run_path(str(ROOT / "scripts/dakota/dakota-mok-console.py"))
SHIM_GUID = HARNESS["ISO"]["MOK_GUID"]


class IsoBuilderTests(unittest.TestCase):
    def test_pinned_tools_overlap_private_staging_and_join_before_assembly_or_cleanup(self):
        program = (ROOT / "scripts/dakota/build-dakota-iso.sh").read_text()
        helpers = program[program.index("die() {"):program.index("camera=()")]
        cleanup = program[program.index("cleanup() {"):program.index("trap cleanup EXIT")] + "trap cleanup EXIT\n"
        stage = program[program.index("in_builder() ("):program.index("media=$build/out")]
        mocks = r"""
root=$1 failure=$2 fixture=$PWD work=$PWD/scratch source=$work/upstream
export FINITE_NAMI_SNAPSHOT="$fixture/nami-catalog"
mkdir -p "$source/scripts"
touch "$work/finite-ipu7.der"
cat > "$source/scripts/live_iso.py" <<'PY'
def sandbox_command(origin):
    return ["python3", "/usr/libexec/dakota-live-iso/build.py", "/image", "/out", origin]
def run(command):
    assert command == ["python3", "/build/iso-installer.py", "kit", command[3], command[4],
                       "/usr/libexec/dakota-live-iso/build.py", "/image", "/out", "test"]
    assert len(command[3]) == 64 and len(command[4]) == 40
PY
archive=$work/archive payload=$work/kit camera=()
touch "$archive" "$payload"
archive_sha=$(hash_file "$archive")
origin=test payload_sha=kit revision=revision manifest=sha256:manifest
bst_image=pinned
export BST_RUNNER=bad BST_FLAGS=bad BST_FLAGS_OVERRIDE=bad BST_PODMAN_EXTRA_ARGS=bad
meet() {
    for ((i=0; i<200; i++)); do
        if [[ -f $1 ]]; then return; fi
        sleep 0.01
    done
    return 90
}
wait() { touch "$work/joining"; builtin wait "$@"; }
just() {
    [[ $* == "bst build iso/tools.bst" && $PWD == "$source" && $BST2_IMAGE == pinned ]]
    [[ $BUILD_SECURE_BOOT_SIGNING == false && $BUILD_GAMING == false ]]
    [[ ! -v BST_RUNNER && ! -v BST_FLAGS && ! -v BST_FLAGS_OVERRIDE && ! -v BST_PODMAN_EXTRA_ARGS ]]
    touch "$work/tools-started"
    meet "$work/joining"
    [[ ! -e .build-iso ]]
    if [[ $failure == collision ]]; then mkdir .build-iso; fi
    if [[ $failure == changed ]]; then echo changed >scripts/live_iso.py; fi
    mkdir scripts/live_iso
    echo 'raise AssertionError("unexpected package import")' > scripts/live_iso/__init__.py
    touch "$fixture/tools-finished"
    [[ $failure != tools ]] || return 17
}
bash() {
    [[ $1 == */export-foundation.sh && $2 != "$source/"* && ! -e $work/joining ]]
    [[ $FINITE_NAMI_SNAPSHOT == "$fixture/nami-catalog" ]]
    meet "$work/tools-started"
    [[ $failure != export ]] || return 18
    touch "$2/foundation.export.gz"
}
python3() {
    if [[ $1 == */vendor_oci.py ]]; then
        [[ $2 == "$archive" && $3 != "$source/"* && ! -e $work/joining ]]
        [[ $failure != extract ]] || return 19
        if [[ $failure == archive ]]; then echo changed > "$archive"; fi
        mkdir -p "$3/blobs/sha256"
        echo '{"manifests":[{"digest":"sha256:manifest"}]}' > "$3/index.json"
        printf -v config "%064d" 1
        printf '{"config":{"digest":"sha256:%s"}}' "$config" > "$3/blobs/sha256/manifest"
        jq -n '{os:"linux", architecture:"amd64", config:{Labels:{"containers.bootc":"1",
          "org.opencontainers.image.source":"https://github.com/closure-labs/finite",
          "org.opencontainers.image.title":"Finite","org.opencontainers.image.revision":"revision"}}}' \
            > "$3/blobs/sha256/$config"
    else
        [[ $PWD == "$source" && -f $fixture/tools-finished && $BST2_IMAGE == pinned ]]
        [[ -f .build-iso/work/foundation.export.gz && -f .build-iso/work/nix-provisioning.tar.gz ]]
        [[ -f .build-iso/image/index.json && -f .build-iso/work/finite-assets/finite-ipu7.der ]]
        cmp "$root/files/dakota/iso/nami-daemon.service" .build-iso/work/finite-assets/nami-daemon.service
        command python3 "$@"
        touch "$fixture/assembled"
    fi
}
"""
        for failure, code in (("", 0), ("tools", 17), ("export", 18), ("extract", 19),
                              ("archive", 1), ("changed", 1), ("collision", 1)):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                result = subprocess.run(["bash", "-euo", "pipefail", "-c", helpers + mocks + cleanup + stage,
                                         "qa", ROOT, failure], cwd=directory, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertFalse((Path(directory) / "scratch").exists())
                self.assertTrue((Path(directory) / "tools-finished").exists())
                self.assertEqual((Path(directory) / "assembled").exists(), not failure)


class StockTimingTests(unittest.TestCase):
    def test_login_metrics_use_only_unit_lifetime_and_never_forward_messages(self):
        script = ROOT / "scripts/dakota/qualify-iso-home.sh"
        command = r"""
source "$1"
uid=1000
session() {
  [[ "$*" == 'systemctl --user show -P ExecMainExitTimestampMonotonic finite-home-first-login.service' ]] || return 1
  echo 10000000
}
timeout() {
  [[ "$*" == '10 journalctl --boot --quiet --no-pager --lines=20000 --output=json --output-fields=MESSAGE _UID=1000 _SYSTEMD_USER_UNIT=finite-home-first-login.service _TRANSPORT=stdout' ]] || return 1
  cat
}
login_metrics 1000000 finite-home-first-login.service
"""
        rows = [(500000, "copying path before"), (1001000, "copying path /private"),
                (2000000, "building '/private.drv'..."), (2500000, [10, 20]),
                (3000555, "copying path /private2"), (4000000, "Starting Home Manager activation"),
                (5000000, "Activating private"), (12000000, "building 'after.drv'")]
        for events, expected in ((rows, "9000 2 1 2000 1000 3000\n"), ([], "9000 0 0 -1 -1 -1\n")):
            stream = "\n".join(json.dumps({"__MONOTONIC_TIMESTAMP": str(t), "MESSAGE": msg}) for t, msg in events)
            result = subprocess.run(["bash", "-c", command, "qa", script], input=stream, text=True,
                                    capture_output=True, check=True)
            self.assertEqual((result.stdout, result.stderr), (expected, ""))

    def test_login_diagnostics_are_numeric_bounded_and_reported_once(self):
        prefix = b"FINITE_DAKOTA_LOGIN_MS "
        for invalid in (b"9000 1 0 10 -1 100", b"9000 1 0 10 -1 100 private\n",
                        b"4200001 0 0 -1 -1 -1\n", b"9000 2 0 9001 -1 -1\n",
                        b"9000 0 0 -1 50 -1\n", b"9000 20000 1 100 200 300\n"):
            self.assertIsNone(HARNESS["login_timing"](prefix + invalid))
        guest_type = HARNESS["InstalledGuest"]
        guest = guest_type.__new__(guest_type)
        guest.phase, guest.stages = "desktop", []
        guest.output = (b"FINITE_DAKOTA_BOOT_STAGE foundation-login-started\nprivate text\n"
                        b"FINITE_DAKOTA_LOGIN_MS 9000 2 1 2000 1000 3000\r\n"
                        b"FINITE_DAKOTA_BOOT_STAGE foundation-login-finished\n"
                        b"FINITE_DAKOTA_BOOT_STAGE foundation-closure-started\n"
                        b"FINITE_DAKOTA_BOOT_STAGE foundation-closure-finished\n")
        with contextlib.redirect_stdout(io.StringIO()) as log, patch("time.monotonic", side_effect=[0, 8, 9, 11]):
            guest.check_failure()
            guest.check_failure()
        self.assertNotIn("private", log.getvalue())
        self.assertEqual(log.getvalue().count("Dakota Foundation timing service_ms=9000 copy_lines=2 build_lines=1 "
                                              "last_copy_at_ms=2000 last_build_at_ms=1000 activation_at_ms=3000"), 1)
        self.assertIn("online-login-wait seconds=8.00", log.getvalue())
        self.assertIn("home-closure seconds=2.00", log.getvalue())

    def test_update_media_overlaps_installer_and_is_joined_on_either_failure(self):
        overlap = HARNESS["install_with_update"]
        for failure in (None, "installer", "media", "both"):
            started, installing, finished = Event(), Event(), Event()

            def media(archive, receipt, work):
                self.assertEqual((archive, receipt, work), ("archive", "receipt", "work"))
                started.set()
                self.assertTrue(installing.wait(5))
                finished.set()
                if failure in ("media", "both"):
                    raise ValueError("media")
                return ["read-only disk"]

            def install():
                self.assertTrue(started.wait(5))
                installing.set()
                if failure in ("installer", "both"):
                    raise ValueError("installer")
                return "private"

            with self.subTest(failure=failure), patch.dict(overlap.__globals__, media=media), \
                    contextlib.redirect_stdout(io.StringIO()) as log:
                if failure == "both":
                    with self.assertRaisesRegex(ValueError, "media") as error:
                        overlap(install, "archive", "receipt", "work")
                    self.assertEqual(str(error.exception.__context__), "installer")
                elif failure:
                    with self.assertRaisesRegex(ValueError, failure):
                        overlap(install, "archive", "receipt", "work")
                else:
                    self.assertEqual(overlap(install, "archive", "receipt", "work"), ("private", ["read-only disk"]))
                self.assertTrue(finished.is_set())
                self.assertIn("timing installer seconds=", log.getvalue())
                self.assertNotIn("private", log.getvalue())


class DakotaMokConsoleTests(unittest.TestCase):
    PPM = b"P6\n3 1\n255\n\x00\x00\x98\x00\x00\x00\x98\x98\x98"
    PGM = b"P5\n3 1\n255\n\xff\xff\x00"

    def test_efi_palette_maps_both_backgrounds_to_white(self):
        convert = MOK["contrast_view"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qemu.ppm"
            path.write_bytes(self.PPM)
            self.assertEqual(convert(path, len(self.PPM)), self.PGM)
            for image in (self.PPM[:-1], self.PPM + b"\x00", b"P6\n99999 99999\n255\n", self.PGM):
                with self.subTest(image=image):
                    path.write_bytes(image)
                    self.assertIsNone(convert(path, len(image)))

    def test_exact_menu_anchors_survive_a_missing_highlighted_selection(self):
        entry = MOK["enrollment_menu"]
        words = MOK["words"]
        self.assertTrue(entry(words("Perform MOK management\nEnroll MOK\nEnroll key from disk")))
        self.assertFalse(entry(words("Perform MOK management\nEnroll key from disk")))
        self.assertFalse(entry(words("Perform MOK management\nEnroll MOKX\nEnroll key from disk")))
        self.assertFalse(entry(words("Perform MOK management\nEnroll MOK")))

    def test_incomplete_raw_ocr_uses_a_private_contrast_view_of_the_same_frame(self):
        guest = SimpleNamespace(deadline=time.monotonic() + 30, check_failure=Mock(), read_console=Mock())
        with tempfile.TemporaryDirectory() as directory, patch("subprocess.check_output") as ocr:
            path = Path(directory) / "qemu.ppm"
            path.write_bytes(self.PPM)
            console = MOK["Console"](guest, Mock(), path)
            console.command = Mock()
            ocr.side_effect = [b"[Enroll MOKI\nprivate text", b"View key 0\nContinue"]
            with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as errors:
                screen = console.screen("key list", MOK["key_list"])
            self.assertTrue(MOK["key_list"](screen))
            console.command.assert_called_once_with("screendump", filename=str(path))
            raw, fallback = ocr.call_args_list
            self.assertEqual(raw.args[0][1], str(path))
            self.assertIsNone(raw.kwargs["input"])
            self.assertEqual(fallback.args[0][1], "stdin")
            self.assertEqual(fallback.kwargs["input"], self.PGM)
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(output.getvalue() + errors.getvalue(), "")

            ocr.reset_mock(side_effect=True)
            ocr.return_value = b"Perform MOK management\nEnroll MOK\nEnroll key from disk"
            console.screen("entry prompt", MOK["enrollment_menu"])
            ocr.assert_called_once()

            ocr.side_effect = [b"Perform MOK management\nprivate text", b"Password doesn't match"]
            with self.assertRaisesRegex(RuntimeError, "^Dakota MokManager rejected enrollment during reboot menu$"):
                console.screen("reboot menu", lambda screen: MOK["displayed"](screen, MOK["MENU"], "reboot"))


class DakotaIsoTests(unittest.TestCase):
    def test_stock_qemu_filters_only_boots_with_a_tpm(self):
        native = HARNESS["ISO"]["Guest"]
        filtered = ["/usr/bin/python3", "-I", str(ROOT / "scripts/dakota/tpm-qemu.py")]
        direct = ["qemu-system-x86_64"]
        for phase in ("install", "mok", *HARNESS["PHASES"], "desktop", "native"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory, \
                    patch.dict(native.__init__.__globals__, available_mib=lambda: 16384), \
                    patch("selectors.DefaultSelector"), patch("subprocess.Popen") as spawn, \
                    patch.object(Path, "is_socket", return_value=True):
                work = Path(directory)
                guest = {"install": HARNESS["InstallerGuest"], "mok": HARNESS["DakotaGuest"],
                         "native": native}.get(phase, HARNESS["InstalledGuest"])
                extra = [phase] if guest is HARNESS["InstalledGuest"] else []
                # A non-Dakota caller keeps its original launcher even with a TPM.
                with HARNESS["tpm"](work / "state", phase != "recovery") as device, \
                        (work / "boot.log").open("xb") as log:
                    args = ["-enable-kvm", "-nic", "none", *device]
                    with guest(args, log, 30, *extra):
                        command = spawn.call_args.args[0]
                launcher = direct if phase in ("native", "recovery") else filtered
                prefix = ["nice", "-n", "19", *launcher, *args]
                self.assertEqual(command[:len(prefix)], prefix)
                self.assertEqual(command.count("-tpmdev"), int(phase != "recovery"))
                self.assertIn("chardev=finite-evidence", command[-1])
                if device:
                    self.assertEqual(spawn.call_args_list[0].args[0][0], "swtpm")

    def test_live_payload_matches_the_iso_and_only_community_needs_selection(self):
        prepare = INSTALL["verify_embedded_nix"]
        error = INSTALL["QualificationError"]
        with tempfile.TemporaryDirectory() as directory, patch("subprocess.run") as run:
            payload = Path(directory) / "nix-provisioning.tar.gz"
            payload.write_bytes(b"embedded runtimes")
            digest = hashlib.sha256(payload.read_bytes()).hexdigest()
            archive = payload.with_name("foundation.export.gz")
            archive.write_bytes(b"pinned tools and template")
            foundation = hashlib.sha256(archive.read_bytes()).hexdigest()
            with patch.dict(prepare.__globals__, {"NIX_PAYLOAD": payload}):
                prepare("determinate", digest, foundation)
                with self.assertRaisesRegex(error, "^nix-provider$"):
                    prepare("other", digest, foundation)
                for invalid in ("0" * 64, digest + "\n"):
                    with self.assertRaisesRegex(error, "^nix-payload$"):
                        prepare("community", invalid, foundation)
                for invalid in (digest, "", foundation + "\n"):
                    with self.assertRaisesRegex(error, "^foundation-payload$"):
                        prepare("community", digest, invalid)
                archive.chmod(0o666)
                with self.assertRaisesRegex(error, "^foundation-payload$"):
                    prepare("community", digest, foundation)
                archive.chmod(0o600)
                run.assert_not_called()
                prepare("community", digest, foundation)
                run.assert_called_once_with(
                    ["/usr/bin/setpriv", "--reuid=live", "--regid=live", "--init-groups", "--reset-env",
                     "/usr/bin/sudo", "-n", "/etc/finite-nix/select-provider", "community"],
                    check=True, timeout=60, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                run.side_effect = subprocess.CalledProcessError(1, "private selector output")
                with self.assertRaisesRegex(error, "^nix-provider$"):
                    prepare("community", digest, foundation)
                payload.chmod(0o666)
                with self.assertRaisesRegex(error, "^nix-payload$"):
                    prepare("determinate", digest, foundation)
                payload.chmod(0o600)
                target = payload.rename(payload.with_suffix(".other"))
                with self.assertRaisesRegex(error, "^nix-payload$"):
                    prepare("determinate", digest, foundation)
                payload.symlink_to(target)
                with self.assertRaisesRegex(error, "^nix-payload$"):
                    prepare("determinate", digest, foundation)

    def test_payload_digest_is_required_in_the_iso_and_every_installed_boot(self):
        digest = HARNESS["payload_digest"]({"nixPayloadSha256": "a" * 64})
        self.assertEqual(digest, "a" * 64)
        for value in (None, False, 42, digest[:-1], digest + "\n", digest.upper(), "sha256:" + digest):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Nix payload digest"):
                HARNESS["payload_digest"]({"nixPayloadSha256": value})
        verify = HARNESS["validate_nix"]
        nix = dict(provider="community", payloadSha256=digest, daemonActive=True, ordinaryUsers=2,
                   nativeNixMount=True, rootReadOnly=True, privateNixMount=True,
                   witness="/nix/store/" + "0" * 32 + "-witness")
        receipts = {}
        for phase in HARNESS["PHASES"]:
            with self.subTest(phase=phase):
                verify(nix, "community", digest, receipts)
                for changed in (dict(payloadSha256="b" * 64), dict(provider="determinate"),
                                dict(ordinaryUsers=1), dict(rootReadOnly=False), dict(privateNixMount=False),
                                dict(nativeNixMount=False), dict(nativeNixMount=1)):
                    with self.assertRaisesRegex(ValueError, "embedded Nix"):
                        verify({**nix, **changed}, "community", digest, receipts)
                without_digest = nix.copy()
                del without_digest["payloadSha256"]
                with self.assertRaisesRegex(ValueError, "embedded Nix"):
                    verify(without_digest, "community", digest, receipts)
                legacy = nix.copy()
                legacy["hostNixAbsent"] = legacy.pop("nativeNixMount")
                with self.assertRaisesRegex(ValueError, "embedded Nix"):
                    verify(legacy, "community", digest, receipts)
                receipts[phase] = {"nix": nix}
        with self.assertRaisesRegex(ValueError, "witness changed"):
            verify({**nix, "witness": "/nix/store/" + "1" * 32 + "-witness"}, "community", digest, receipts)

    def test_guest_requires_a_single_automatic_first_boot_and_no_provisioning_disk(self):
        program = (ROOT / "scripts/dakota/qualify-iso-phase.sh").read_text()
        block = program[program.index("[[ ! -e /dev/disk/by-id/"):program.index("boot_stage nix-first-boot-verified")]
        block = block.replace("/dev/disk/by-id/", "").replace("/dev/disk/by-label/", "")
        block = block.replace("/var/lib/finite-nix/control", ".").replace("/var/lib/finite-installer", ".")
        block = block.replace("/etc/sudoers.d/zz-finite-nix", "zz-finite-nix")
        mocks = r"""
phase=$1 start=$2 result=$3 active=$4
systemctl() {
  case "$*" in
    'show -P ExecMainStartTimestampMonotonic finite-nix-first-boot.service') echo "$start" ;;
    'show -P Result finite-nix-first-boot.service') echo "$result" ;;
    'is-active --quiet finite-nix-first-boot.service') [[ $active == yes ]] ;;
    *) return 1 ;;
  esac
}
"""
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "payload.sha256"
            digest = "a" * 64
            receipt.write_text(digest + "\n")

            def check(phase="begin", start=42, result="success", active="yes"):
                run = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c", mocks + block + 'echo "$payload_sha256"',
                     "qa", phase, str(start), result, active],
                    capture_output=True, text=True, cwd=directory)
                if run.returncode == 0:
                    self.assertEqual(run.stdout, digest + "\n")
                return run.returncode == 0

            for phase in HARNESS["PHASES"]:
                with self.subTest(phase=phase):
                    start = 42 if phase == "begin" else 0
                    self.assertTrue(check(phase, start))
                    self.assertFalse(check(phase, 0 if phase == "begin" else 42))
                    for name in ("virtio-finite-dakota-nix", "DAKOTANIX"):
                        media = Path(directory) / name
                        media.touch()
                        self.assertFalse(check(phase, start))
                        media.unlink()
            self.assertFalse(check(active="no"))
            self.assertFalse(check(result="failed"))
            grant = Path(directory) / "zz-finite-nix"
            grant.touch()
            self.assertFalse(check())
            grant.unlink()
            grant.symlink_to("absent")
            self.assertFalse(check())
            grant.unlink()
            for name in ("nix-provisioning.tar.gz", "foundation.export.gz"):
                archive = Path(directory) / name
                archive.touch()
                self.assertFalse(check())
                archive.unlink()
                archive.symlink_to("absent")
                self.assertFalse(check())
                archive.unlink()
            for malformed in (digest, digest + "\n\n", digest.upper() + "\n", "0\n"):
                receipt.write_text(malformed)
                self.assertFalse(check())

    def test_stock_media_and_foundation_use_the_newer_stable_pin(self):
        pin = json.loads((ROOT / "sources/dakota.json").read_bytes())
        self.assertGreater(pin["release"], pin["update"]["release"])
        self.assertNotEqual(pin["digest"], pin["update"]["digest"])
        source = (ROOT / ".github/workflows/dakota-pilot.yml").read_text()
        self.assertIn("upstream=$(bash scripts/dakota/upstream.sh base)", source)
        self.assertNotIn("scripts/dakota/upstream.sh update", source)

    def test_both_type1_deployments_require_native_layer_and_their_own_vendor(self):
        pin = json.loads((ROOT / "sources/dakota.json").read_bytes())
        for variant, source in (("base", pin), ("update", pin["update"])):
            receipt = dict(variant=variant, sourceRevision=source["revision"], image=pin["nativeImage"],
                           certificateDerSha256=pin["bootCertificateDerSha256"], bootableRootDigest="a" * 128,
                           manifestDigest=source["nativeDigest"], vendorManifestDigest=source["digest"])

            def read(value):
                return HARNESS["acceptance_state"](Mock(read_text=Mock(return_value=json.dumps(value))), pin, variant)

            self.assertEqual(read(receipt), receipt)
            for field, value in (("manifestDigest", source["digest"]), ("vendorManifestDigest", source["nativeDigest"]),
                                 ("sourceRevision", "0" * 40), ("image", pin["image"]), ("bootableRootDigest", "bad"),
                                 ("certificateDerSha256", "0" * 64), ("variant", "base" if variant == "update" else "update")):
                with self.subTest(variant=variant, field=field), self.assertRaisesRegex(ValueError, "native Dakota"):
                    read({**receipt, field: value})

    def test_image_binds_installer_native_root_and_update_origin(self):
        pin = json.loads((ROOT / "sources/dakota.json").read_bytes())
        iso, integrity = "f" * 64, "b" * 64
        base = dict(bootableRootDigest="a" * 128, manifestDigest=pin["nativeDigest"])
        vendor = dict(installerRevision=pin["installerRevision"], baseDigest=pin["digest"])
        image = dict(**base, schema=1, isoSha256=iso, upstream=vendor,
                     imageOrigin=pin["nativeImage"] + "@" + pin["nativeDigest"],
                     type1IntegritySha256=integrity)
        verify = HARNESS["validate_media"]
        verify(image, base, pin, iso, integrity)
        for change in (dict(manifestDigest=pin["digest"]), dict(bootableRootDigest="b" * 128),
                       dict(imageOrigin=pin["nativeImage"] + ":stable"),
                       dict(imageOrigin=pin["nativeImage"] + "@" + pin["update"]["nativeDigest"]),
                       dict(imageOrigin=pin["image"] + "@" + pin["digest"]), dict(isoSha256=integrity), dict(schema=True),
                       dict(type1IntegritySha256=iso), dict(upstream=None),
                       dict(upstream=dict(vendor, baseDigest=pin["nativeDigest"])),
                       dict(upstream=dict(vendor, installerRevision=pin["update"]["revision"]))):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "builder receipt"):
                verify({**image, **change}, base, pin, iso, integrity)

    def test_forward_switch_clears_only_the_verified_candidate_in_the_fork(self):
        program = (ROOT / "scripts/dakota/qualify-iso-phase.sh").read_text()
        block = program[program.index('  archive="$mountpoint/update.oci.tar"'):program.index('  umount "$mountpoint"')]
        mocks = r"""
mountpoint=$1
CREDENTIALS_DIRECTORY=$1
phase=$2
boot_stage() { echo "$1"; }
bootc() {
  [[ $* == "status --json" ]]
  cat "$mountpoint/$slot"
}
timeout() {
  if [[ $* == "180 bootc delete-deployment $expected_id" ]]; then
    echo removed >&2
    [[ $fail != remove ]] || return 1
    slot=after
  elif [[ $* == "1800 bootc switch --transport oci-archive $mountpoint/update.oci.tar" ]]; then
    echo switched >&2
    [[ $fail != switch ]] || return 1
    slot=staged
  else
    echo unexpected >&2
    return 1
  fi
}
slot=before
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = "ghcr.io/closure-labs/finite"
            (root / "update.oci.tar").write_bytes(b"candidate")
            manifest, verity = "sha256:" + "a" * 64, "b" * 128
            prior, previous = "sha256:" + "c" * 64, "d" * 128
            media = dict(archiveSha256=hashlib.sha256(b"candidate").hexdigest(), variant="base", image=image,
                         manifestDigest=manifest, bootableRootDigest=verity)
            guard = HARNESS["forward_guard"](dict(manifestDigest=manifest, rootVerity=verity,
                                                  stagedManifestDigest=prior, stagedRootVerity=previous), media)
            live = dict(manifestDigest=prior, rootVerity=previous)

            def deployment(digest, identity):
                return dict(pinned=False, image=dict(imageDigest=digest), composefs=dict(
                    bootloader="systemd", bootType="Bls", missingVerityAllowed=False, verity=identity))

            target, running = deployment(manifest, verity), deployment(prior, previous)
            after = dict(booted=running, rollbackQueued=False, staged=None, rollback=None)
            before = dict(after, rollback=target)
            staged = dict(after, staged=target)

            def run(*, initial=before, cleared=after, final=staged, metadata=media,
                    credential=guard, current=live, fail="", phase="forward-stage"):
                (root / "update.json").write_text(json.dumps(metadata))
                (root / "finite-forward-fork").write_text(credential)
                for name, value in (("before", initial), ("after", cleared), ("staged", final)):
                    (root / name).write_text(json.dumps(dict(status=value)))
                result = subprocess.run(["bash", "-euo", "pipefail", "-c", mocks + block, "qa", tmp, phase, image],
                                        env={**os.environ, "expected_id": verity, "fail": fail,
                                             "observed": json.dumps(current)}, capture_output=True, text=True)
                actions = [line for line in result.stderr.splitlines() if line in ("removed", "switched", "unexpected")]
                return result.returncode == 0, actions

            self.assertEqual(run(), (True, ["removed", "switched"]))
            self.assertEqual(run(phase="stage", credential=""), (True, ["switched"]))
            for changes in (dict(rollback=None), dict(rollback=running), dict(rollback=dict(target, pinned=True)),
                            dict(rollback=deployment(prior, verity)), dict(rollback=deployment(manifest, previous)),
                            dict(staged=target), dict(rollbackQueued=True), dict(otherDeployments=[target]),
                            dict(booted=target), dict(booted=deployment(prior, verity))):
                with self.subTest(changes=changes):
                    self.assertEqual(run(initial=dict(before, **changes)), (False, []))
            for changes in (dict(archiveSha256="f" * 64), dict(variant="update"), dict(image="other"),
                            dict(manifestDigest=prior), dict(bootableRootDigest=previous)):
                with self.subTest(changes=changes):
                    self.assertEqual(run(metadata=dict(media, **changes)), (False, []))
            self.assertEqual(run(credential=""), (False, []))
            self.assertEqual(run(credential=guard.replace(verity, "invalid")), (False, []))
            self.assertEqual(run(current=dict(live, rootVerity=verity)), (False, []))
            self.assertEqual(run(fail="remove"), (False, ["removed"]))
            for status in (before, dict(after, booted=target), dict(after, staged=target), dict(after, rollbackQueued=True)):
                self.assertEqual(run(cleared=status), (False, ["removed"]))
            self.assertEqual(run(fail="switch"), (False, ["removed", "switched"]))
            for changes in (dict(rollbackQueued=True), dict(rollbackQueued=None), dict(staged=running),
                            dict(staged=deployment(manifest, previous))):
                self.assertEqual(run(final=dict(staged, **changes)), (False, ["removed", "switched"]))

    def test_secure_boot_refresh_is_required_on_both_post_switch_boots(self):
        program = (ROOT / "scripts/dakota/qualify-iso-phase.sh").read_text()
        # Exercise the switch/rollback block alone, with no live system manager or disk.
        block = program[program.index("staged_manifest=''"):program.index("boot_stage receipt-ready")]
        mocks = r"""
phase=$1
failure=$2
home_probe='check_apparmor_audit() { [[ $failure != audit ]]; }'
bootc() {
  [[ $* == 'status --json' ]]
  echo '{"status":{"rollback":{"composefs":{"bootType":"Bls","missingVerityAllowed":false,"verity":"test"}},"rollbackQueued":true}}'
}
timeout() {
  [[ $* == '180 bootc rollback' ]]
  echo queued
}
systemctl() {
  if [[ $3 == "$failure" ]]; then
    echo 0
    return
  fi
  case "$*" in
    'show -P Wants multi-user.target') echo dakota-secure-boot-update.service ;;
    'show -P Result dakota-secure-boot-update.service') echo success ;;
    'show -P ExecMainStartTimestampMonotonic dakota-secure-boot-update.service') echo 42 ;;
    *) return 1 ;;
  esac
}
"""
        for phase in ("updated", "rolled-back", "forward-boot", "forward-rollback"):
            for failure in ("", "Wants", "Result", "ExecMainStartTimestampMonotonic", "audit"):
                with self.subTest(phase=phase, failure=failure):
                    result = subprocess.run(["bash", "-euo", "pipefail", "-c", mocks + block, "qa", phase, failure],
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode == 0, not failure, result.stderr)
                    self.assertEqual("queued" in result.stderr.splitlines(), phase in ("updated", "forward-boot") and failure in ("", "audit"))

    def test_requires_the_exact_kernel_and_active_shim(self):
        expected = {
            "manifestDigest": "sha256:" + "a" * 64,
            "bootableRootDigest": "b" * 128,
            "certificateDerSha256": "c" * 64,
            "bootFiles": {
                "usr/lib/modules/7.3.6/vmlinuz": "d" * 64,
                "usr/lib/modules/7.3.6/initramfs.img": "e" * 64,
                "usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed": "f" * 64,
            },
        }
        boot = {
            "manifestDigest": expected["manifestDigest"], "rootVerity": expected["bootableRootDigest"],
            "secureBoot": True, "shimValidated": True, "mokEnrolled": True,
            "missingVerityAllowed": False, "bootType": "Bls",
            "bootFiles": {
                "kernelSha256": "d" * 64, "initrdSha256": "e" * 64,
                "loaderSha256": "f" * 64, "certificateDerSha256": "c" * 64,
            },
        }
        HARNESS["validate"](boot, expected)
        with self.assertRaisesRegex(ValueError, "boot file"):
            HARNESS["validate"]({**boot, "bootFiles": {**boot["bootFiles"], "initrdSha256": "0" * 64}}, expected)
        with self.assertRaisesRegex(ValueError, "Secure Boot"):
            HARNESS["validate"]({**boot, "shimValidated": False}, expected)

    def test_guest_programs_and_long_systemd_ids_round_trip_through_smbios(self):
        scripts = ROOT / "scripts/dakota"
        program = (scripts / "qualify-iso-phase.sh").read_bytes()
        observer = (scripts / "qualify-dakota-iso-guest.sh").read_bytes()
        home = (scripts / "qualify-iso-home.sh").read_bytes()
        revision = HARNESS["PROOF"]["foundation_revision"]()
        command = "/usr/bin/bash %d/finite-dakota-qa forward-stage determinate ghcr.io/closure-labs/finite"
        guard = HARNESS["forward_guard"](
            dict(manifestDigest="sha256:" + "a" * 64, rootVerity="b" * 128,
                 stagedManifestDigest="sha256:" + "c" * 64, stagedRootVerity="d" * 128),
            dict(archiveSha256="e" * 64))
        args = HARNESS["credentials"](program.decode(), command,
                                      {"finite-dakota-observer": observer.decode(),
                                       "finite-dakota-home.gz": home.decode(),
                                       "finite-foundation-revision": revision,
                                       "finite-forward-fork": guard}, stock_installed=True)
        self.assertEqual(args[::2], ["-smbios"] * 8)
        prefix = "type=11,value=io.systemd.credential.binary:"
        credentials = {}
        for value in args[1::2]:
            self.assertTrue(value.startswith(prefix))
            name, encoded = value.removeprefix(prefix).split("=", 1)
            credentials[name] = base64.b64decode(encoded, validate=True)
        unit_id = "systemd.extra-unit.finite-dakota-iso.service"
        self.assertGreater(len(f"opt/io.systemd.credentials/{unit_id}"), 55)
        self.assertIn(b"LoadCredential=finite-dakota-observer\n", credentials[unit_id])
        self.assertIn(f"ExecStart={command}\n".encode(), credentials[unit_id])
        self.assertIn(b"After=finite-nix-first-boot.service\n", credentials[unit_id])
        self.assertEqual(credentials[unit_id].count(b"finite-nix-first-boot.service"), 1)
        ordinary = HARNESS["credentials"]("test", "test")
        default_unit = base64.b64decode(ordinary[1].removeprefix(f"{prefix}{unit_id}="), validate=True)
        self.assertNotIn(b"finite-nix-first-boot.service", default_unit)
        for target in ("graphical", "multi-user"):
            self.assertEqual(credentials[f"systemd.unit-dropin.{target}.target"],
                             b"[Unit]\nWants=finite-dakota-iso.service\n")
        self.assertEqual(credentials["finite-dakota-qa"], program)
        self.assertEqual(credentials["finite-dakota-observer"], observer)
        self.assertEqual(gzip.decompress(credentials["finite-dakota-home.gz"]), home)
        self.assertLess(sum(len(value) for value in args[1::2]), 64 * 1024)
        self.assertEqual(credentials["finite-foundation-revision"], revision.encode())
        self.assertEqual(credentials["finite-forward-fork"], guard.encode())
        self.assertIn(b"LoadCredential=finite-forward-fork\n", credentials[unit_id])
        self.assertIn(b"LoadCredential=finite-dakota-home.gz\n", credentials[unit_id])
        self.assertIn(b"LoadCredential=finite-foundation-revision\n", credentials[unit_id])
        with self.assertRaisesRegex(ValueError, "SMBIOS"):
            HARNESS["credentials"]("a" * 49152, command)

    def test_only_separate_desktop_boot_can_download_the_user_profile(self):
        command = ["-no-reboot", "-nic", "none", "-m", "6144"]
        revision = HARNESS["PROOF"]["foundation_revision"]()
        desktop = HARNESS["desktop_arguments"](command, revision)
        self.assertEqual(command[2], "none")
        self.assertEqual(desktop[2], "user,model=virtio-net-pci,ipv6=off")
        credentials = {}
        for value in desktop[len(command) + 1::2]:
            name, encoded = value.split("binary:", 1)[1].split("=", 1)
            credentials[name] = base64.b64decode(encoded, validate=True)
        self.assertEqual(credentials["finite-foundation-revision"], revision.encode())
        self.assertNotIn("finite-forward-fork", credentials)
        self.assertEqual(credentials["finite-dakota-qa"],
                         (ROOT / "scripts/dakota/qualify-iso-home.sh").read_bytes())
        self.assertEqual(credentials["finite-home-store"], (ROOT / "scripts/dakota/home-store.py").read_bytes())
        self.assertIn(b"LoadCredential=finite-home-store\n", credentials["systemd.extra-unit.finite-dakota-iso.service"])
        for name in ("gnome-flatpak.sh", "gnome-flatpak-frame.py", "gnome-homebrew.sh"):
            self.assertEqual(gzip.decompress(credentials[name + ".gz"]), (ROOT / "tests/integration" / name).read_bytes())
            self.assertIn(f"LoadCredential={name}.gz\n".encode(), credentials["systemd.extra-unit.finite-dakota-iso.service"])
        self.assertLess(sum(len(value) for value in desktop[len(command) + 1::2]), 64 * 1024)
        self.assertIn(b"ExecStart=/usr/bin/bash %d/finite-dakota-qa desktop\n",
                      credentials["systemd.extra-unit.finite-dakota-iso.service"])
        for unsafe in ([], ["-nic", "user"], command + ["-nic", "none"]):
            with self.assertRaisesRegex(ValueError, "isolated stock VM"):
                HARNESS["desktop_arguments"](unsafe, revision)

    def test_desktop_rejects_missing_empty_oversized_and_redirected_probes(self):
        arguments = HARNESS["desktop_arguments"]
        with tempfile.TemporaryDirectory() as directory, patch.dict(arguments.__globals__, APP_PROBES=Path(directory)):
            probe = Path(directory) / "gnome-homebrew.sh"
            for name in ("gnome-flatpak.sh", "gnome-flatpak-frame.py"):
                (probe.parent / name).write_text("valid")
            for case in ("missing", "empty", "oversized", "symlink"):
                with self.subTest(case=case), self.assertRaisesRegex(ValueError, "desktop app probe"):
                    probe.unlink(missing_ok=True)
                    if case == "symlink":
                        probe.symlink_to("gnome-flatpak.sh")
                    elif case == "empty":
                        probe.touch()
                    elif case == "oversized":
                        probe.write_bytes(b"x" * 65537)
                    arguments(["-nic", "none"], "a" * 40)

    def test_only_an_enforcing_desktop_with_both_app_probes_can_issue_the_extended_receipt(self):
        script = ROOT / "scripts/dakota/qualify-iso-home.sh"
        guest = script.read_text()
        start = guest.index("if [[ $phase == desktop ]]; then", guest.index("\nstep=verification\n"))
        end = guest.index("\nif [[ $phase == desktop ]]; then", guest.index("\nreceipt=$(", start))
        block = guest[start:end].replace("/usr/libexec/foundation-dakota-apparmor-verify", "verify")
        mocks = r"""
source "$1"
phase=$2
failure=$3
activated=false
if [[ $phase == desktop ]]; then activated=true; fi
uid=1000
revision=test
checks=0
verify() { ((checks+=1)); [[ $1 == --verify && $failure != "verify-$checks" ]]; }
wait_for_homebrew() { [[ $phase == desktop && $failure != brew ]]; }
as_user() { [[ $phase == desktop && $failure != tools ]]; }
check_desktop_probes() { [[ $phase == desktop && $checks == 1 && $failure != probes ]]; }
"""
        for phase in ("begin", "desktop"):
            failures = ["verify-1"] + (["brew", "tools", "probes", "verify-2"] if phase == "desktop" else [])
            for failure in ["", *failures]:
                with self.subTest(phase=phase, failure=failure):
                    command = mocks + block + '\nprintf "%s" "$receipt"'
                    result = subprocess.run(["bash", "-euc", command, "qa", script, phase, failure],
                                            text=True, capture_output=True)
                    if failure:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(result.stdout, "")
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        policy = {"enforcing": True, "denials": 0}
                        if phase == "desktop":
                            policy.update(nixpkgs=True, flatpak=True, homebrew=True, flatpakLaunch=True, homebrewInstall=True)
                        self.assertEqual(json.loads(result.stdout)["apparmor"], policy)

    def test_shell_search_paths_need_exact_nul_separated_environment_entries(self):
        script = ROOT / "scripts/dakota/qualify-iso-home.sh"
        home = "/var/home/finite-desktop"
        runtime = "/var/lib/finite-nix/runtime-bin"
        profile = home + "/.nix-profile"
        nami = home + "/.local/state/nami/profile"
        path = f"PATH=/usr/bin:{runtime}:{profile}/bin:{nami}/bin"
        data = f"XDG_DATA_DIRS={profile}/share:{nami}/share:/usr/share"
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "environ"

            def check(*items):
                env.write_bytes(b"private=value\n" + path.encode() + b"\0" +
                                b"".join(item.encode() + b"\0" for item in items))
                result = subprocess.run(["bash", "-c", 'source "$1"; check_shell_paths "$2" "$3"',
                                         "qa", script, home, env], capture_output=True)
                self.assertEqual(result.stdout + result.stderr, b"")
                return result.returncode == 0

            self.assertTrue(check(path, data))
            self.assertFalse(check(data))
            self.assertFalse(check(path))
            self.assertFalse(check(path + "-other", data))
            self.assertFalse(check(path.replace(runtime, runtime + "2"), data))
            self.assertFalse(check(path.replace(profile, profile + "2"), data))
            self.assertFalse(check(path, data.replace(nami, nami + "2")))
            self.assertFalse(check(path, data.replace("share:", "share-alt:")))

    def test_nami_release_matches_foundation_and_the_actual_desktop_client(self):
        script = ROOT / "scripts/dakota/qualify-iso-home.sh"
        with tempfile.TemporaryDirectory() as directory:
            tools = Path(directory) / "home-tools"
            binary = tools / "bin/nami"
            version = tools / "share/finite/nami-version"
            binary.parent.mkdir(parents=True)
            version.parent.mkdir(parents=True)
            binary.write_text('#!/bin/sh\n[ "$1" = --version ] || exit 2\necho "nami $REPORTED"\nexit "$STATUS"\n')
            binary.chmod(0o755)
            profile = Path(directory) / "nami"
            profile.symlink_to(binary)

            def check(selected, reported, client=profile, status=0):
                version.write_text(selected + "\n")
                result = subprocess.run(
                    ["bash", "-c", 'source "$1"; check_nami_release "$2" "$3"', "qa", script, tools, client],
                    env=dict(os.environ, REPORTED=reported, STATUS=str(status)), capture_output=True, timeout=5)
                return result.returncode == 0

            self.assertTrue(check("0.51.0", "0.51.0", binary))
            self.assertTrue(check("0.51.0", "0.51.0"))
            self.assertFalse(check("0.51.0", "0.50.0"))
            self.assertFalse(check("0.51.0", "0.51.0", status=1))
            for invalid in ("", "0.51", "0.51.0-rc.1", "0.51.0+dev", "00.51.0"):
                with self.subTest(version=invalid):
                    self.assertFalse(check(invalid, invalid))
            # Even a standalone install reporting the same version cannot
            # substitute for the actual executable used by the daemon.
            profile.unlink()
            profile.write_bytes(binary.read_bytes())
            profile.chmod(0o755)
            self.assertFalse(check("0.51.0", "0.51.0"))

    def test_installed_boot_requires_the_seeded_daemon_and_both_pinned_driver_links(self):
        script = ROOT / "scripts/dakota/qualify-iso-home.sh"
        program = script.read_text()
        self.assertLess(program.index("\ncheck_nami_host /\n"), program.index("gdm-login-ready"))
        mocks = r"""
source "$1"
failure=$2
sleep() { :; }
systemctl() {
  case "$*" in
    'is-active --quiet nami-daemon.service') [[ $failure != inactive ]] ;;
    'is-enabled nami-daemon.service')
      case "$failure" in
        disabled) echo disabled; return 1 ;;
        transient) echo enabled-runtime ;;
        *) echo enabled ;;
      esac ;;
    'show -P MainPID nami-daemon.service') echo 42 ;;
    *) return 1 ;;
  esac
}
session() {
  if [[ $* == "/usr/bin/test -w $PWD/run/nami/daemon.sock" ]]; then
    [[ $failure != permissions ]]
    return
  fi
  [[ $* == "/usr/bin/timeout 30 $PWD/var/lib/finite-nix/home-tools/bin/nami info --json ripgrep" ]] || return 1
  if [[ $failure == catalog ]]; then echo '[]'
  else echo '[{"attr":"ripgrep","version":"16.0"}]'; fi
}
check_nami_host "$PWD"
"""
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX) as daemon:
            root = Path(temp)
            tools = root / "var/lib/finite-nix/home-tools"
            for path in (tools / "bin", tools / "share/finite", root / "proc/42", root / "run/nami"):
                path.mkdir(parents=True)
            cli = tools / "bin/nami"
            cli.touch(mode=0o755)
            (root / "proc/42/exe").symlink_to(cli)
            sock = root / "run/nami/daemon.sock"
            daemon.bind(str(sock))
            rules = tools / "share/finite/nix-system-graphics.conf"
            with rules.open("w") as output:
                for name in ("opengl-driver", "opengl-driver-32"):
                    driver = root / "nix/store" / name
                    (driver / "lib/dri").mkdir(parents=True)
                    (driver / "lib/dri/swrast_dri.so").write_bytes(b"test driver")
                    (root / "run" / name).symlink_to(driver)
                    print(f"L+ /run/{name} - - - - {driver}", file=output)

            def check(failure=""):
                result = subprocess.run(["bash", "-c", mocks, "qa", script, failure],
                                        cwd=temp, capture_output=True, timeout=5)
                self.assertEqual(result.stdout + result.stderr, b"")
                return result.returncode == 0

            self.assertTrue(check())
            self.assertFalse(check("inactive"))
            self.assertFalse(check("disabled"))
            self.assertFalse(check("transient"))
            self.assertFalse(check("permissions"))
            self.assertFalse(check("catalog"))
            for file in (cli, sock, root / "nix/store/opengl-driver/lib/dri/swrast_dri.so",
                         root / "nix/store/opengl-driver-32/lib/dri/swrast_dri.so"):
                saved = file.with_suffix(".old")
                file.rename(saved)
                self.assertFalse(check())
                saved.rename(file)
            rules.write_text(rules.read_text().replace("store/opengl-driver-32", "store/other"))
            self.assertFalse(check())

    def test_gio_needs_a_visible_profile_launcher_for_the_profile_executable(self):
        # PyGObject is in Dakota. The separate ISO builder only needs Python.
        program = (ROOT / "scripts/dakota/qualify-iso-home.sh").read_text()
        code = program.split("check_profile_launcher() {", 1)[1].split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        code = compile(code.replace("from gi.repository import Gio", ""), "<launcher>", "exec")
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "home", return_value=Path(directory)):
            data = Path(directory) / "data"
            entry = data / "applications/nami.desktop"
            binary = Path(directory) / ".local/state/nami/profile/bin/nami-gui"
            other = Path(directory) / "other"
            for path in (entry, binary, other):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch(mode=0o755)
            entry.write_text("[Desktop Entry]\nX-Nami-Managed=true\n")

            @patch.dict(os.environ, XDG_DATA_HOME=str(data))
            def check(visible=True, filename=entry, command=binary, name=entry.name):
                app = Mock()
                app.should_show.return_value = visible
                app.get_id.return_value = name
                app.get_filename.return_value = str(filename)
                app.get_executable.return_value = str(command)
                gio = SimpleNamespace(AppInfo=SimpleNamespace(get_all=lambda: [app]))
                exec(code, {"Gio": gio})

            check()
            with self.assertRaises(SystemExit):
                check(name="other.desktop")
            with self.assertRaises(SystemExit):
                check(visible=False)
            with self.assertRaises(SystemExit):
                check(filename=other)
            with self.assertRaises(SystemExit):
                check(command=other)

            entry.write_text("[Desktop Entry]\n")
            with self.assertRaises(SystemExit):
                check()

    def test_installed_daemon_must_follow_resolver_replacement_without_a_file_bind(self):
        program = (ROOT / "scripts/dakota/qualify-iso-home.sh").read_text()
        block = program[program.index("check_daemon_resolver()"):program.index("active_wayland()")]
        block = block.replace("/proc/$pid/", "proc/$pid/").replace("-ef /etc/resolv.conf", "-ef host-resolver")
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory) / "proc/42"
            resolver = proc / "root/etc/resolv.conf"
            stub = proc / "root/run/systemd/resolve/stub-resolv.conf"
            host = Path(directory) / "host-resolver"
            resolver.parent.mkdir(parents=True)
            stub.parent.mkdir(parents=True)
            resolver.symlink_to("../run/systemd/resolve/stub-resolv.conf")
            host.symlink_to(stub)
            stub.write_text("nameserver 127.0.0.53\n")

            def check(bind=None, mode="ro"):
                mounts = f"12 1 0:1 / /run {mode} - tmpfs tmpfs rw\n"
                if bind:
                    mounts += f"13 1 0:1 /stub {bind} ro - tmpfs tmpfs rw\n"
                (proc / "mountinfo").write_text(mounts)
                result = subprocess.run(["bash", "-euo", "pipefail", "-c",
                                         'systemctl() { echo 42; }\n' + block + "check_daemon_resolver"],
                                        capture_output=True, cwd=directory)
                self.assertEqual(result.stdout + result.stderr, b"")
                return result.returncode == 0

            self.assertTrue(check())
            self.assertFalse(check(mode="rw"))
            for path in ("/etc/resolv.conf", "/run/systemd/resolve/stub-resolv.conf"):
                self.assertFalse(check(path))
            host.unlink()
            host.write_bytes(stub.read_bytes())
            self.assertFalse(check())  # Same bytes, stale inode.
            stub.unlink()
            stub.hardlink_to(host)
            self.assertTrue(check())
            resolver.unlink()
            resolver.hardlink_to(stub)
            self.assertFalse(check())

    def test_resolver_builder_needs_nameserver_and_sandbox_privacy_without_network_access(self):
        program = (ROOT / "scripts/dakota/qualify-iso-home.sh").read_text()
        build = program[program.index("check_resolver_build()"):program.index("check_daemon_resolver()")]
        script = build.split('args = [ "-ec" \'\'', 1)[1].split("'' ];", 1)[0]
        script = script.replace("/etc/resolv.conf", "resolv.conf").replace("! -e /", "! -e ./")
        with tempfile.TemporaryDirectory() as directory:
            resolver = Path(directory) / "resolv.conf"
            output = Path(directory) / "out"

            def check():
                result = subprocess.run(["/bin/sh", "-ec", script], cwd=directory, capture_output=True,
                                        env={"out": str(output), "nonce": "fresh"})
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(b"127.0.0.53", result.stderr)
                self.assertEqual(output.exists(), result.returncode == 0)
                return result.returncode == 0

            self.assertFalse(check())
            for contents in ("", "nameserver\n", "# nameserver 127.0.0.53\n"):
                resolver.write_text(contents)
                self.assertFalse(check())
            resolver.write_text("nameserver 127.0.0.53\n")
            hidden = Path(directory) / ".finite-nix"
            hidden.mkdir()
            self.assertFalse(check())
            hidden.rmdir()
            self.assertTrue(check())
            self.assertEqual(output.read_bytes(), b"fresh")

    def test_desktop_errors_do_not_disclose_guest_data(self):
        guest_type = HARNESS["InstalledGuest"]
        guest = guest_type.__new__(guest_type)
        guest.phase, guest.stages = "desktop", []
        guest.output = b"personal data\nDakota Foundation desktop failed during activation at line 128\r\n"
        with self.assertRaisesRegex(RuntimeError, r"^Dakota installed boot desktop failed \(Foundation failed "
                                                  r"during activation at line 128, last stage no-guest-signal\)$"):
            guest.check_failure()

    def test_login_unit_diagnostics_accept_only_complete_fixed_labels(self):
        decode = HARNESS["installed_diagnostics"]
        checkpoints = ("foundation-seed-ready", "foundation-login-started", "foundation-login-finished",
                       "session-paths-verified", "profile-launcher-verified", "resolver-sandbox-verified")
        stages = "".join(f"FINITE_DAKOTA_BOOT_STAGE {name}\r\n" for name in checkpoints).encode()
        self.assertEqual(decode(stages, "begin"), (checkpoints, None))
        for name in ("seed-not-started", "seed-inactive", "activation-query", "activation-apply",
                     "activation-configure", "activation-command", "activation-busy", "activation-invalid",
                     "activation-io", "activation-exit", "activation-unit", "activation-pending",
                     "activation-missing-pending", "shell-environment", "manager-environment", "login-shell",
                     "profile-launcher", "resolver-sandbox", "resolver-mount"):
            failure = f"Dakota Foundation begin failed during {name} at line 123".encode()
            self.assertEqual(decode(stages + failure + b"\r\n", "begin"),
                             (checkpoints, f"Foundation failed during {name} at line 123"))
            self.assertEqual(decode(failure + b"\n", "desktop"), ((), None))
            self.assertEqual(decode(failure, "begin"), ((), None))
            self.assertEqual(decode(failure + b" private data\n", "begin"), ((), None))
        self.assertEqual(decode(b"Dakota Foundation begin failed during activation-private at line 123\n"
                                b"FINITE_DAKOTA_BOOT_STAGE foundation-private\n", "begin"), ((), None))

    def test_requires_the_stock_recovery_key_format(self):
        key = "-".join(["cbdefghi"] * 8)
        self.assertEqual(HARNESS["private_recovery"]({"accountCreated": True, "recoveryKey": key}), key)
        for bad_key in ("placeholder", key + "\n", None):
            with self.assertRaisesRegex(ValueError, "valid Dakota recovery"):
                HARNESS["private_recovery"]({"accountCreated": True, "recoveryKey": bad_key})

    def test_live_handover_and_account_must_precede_recovery_and_restart(self):
        run = HARNESS["graphical_install"]
        ready = {"disk": "vda", "serial": "finite-dakota-target"}
        handover = {"displayHandover": True}
        key = "-".join(["cbdefghi"] * 8)
        receipt = {"accountCreated": True, "recoveryKey": key}
        password = object()
        ui, monitor = object(), object()
        console = {"open_console": Mock(return_value=contextlib.nullcontext(ui))}
        flow = Mock()
        installer = {"install": flow.install, "restart": flow.restart}
        gnome = {"initial_setup": flow.setup}
        flow.installer_receipt.side_effect = [ready, handover, receipt]
        self.assertEqual(run(flow, monitor, console, installer, gnome, password), key)
        console["open_console"].assert_called_once_with(flow, monitor, installer=True)
        self.assertEqual(flow.mock_calls, [
            call.installer_receipt("FINITE_DAKOTA_GRAPHICAL_READY", timeout=600),
            call.install(ui, ready),
            call.installer_receipt("FINITE_DAKOTA_SETUP_READY", timeout=600),
            call.setup(ui, password),
            call.installer_receipt(),
            call.restart(ui),
            call.shutdown(),
        ])
        for invalid in ({}, {"displayHandover": False}, {"displayHandover": 1}, {**handover, "other": True}):
            flow.reset_mock()
            flow.installer_receipt.side_effect = [ready, invalid]
            with self.assertRaisesRegex(ValueError, "graphical handover"):
                run(flow, monitor, console, installer, gnome, password)
            flow.setup.assert_not_called()
            flow.restart.assert_not_called()
        for invalid in ({"recoveryKey": key}, {**receipt, "accountCreated": False},
                        {**receipt, "accountCreated": 1}, {**receipt, "other": True}):
            flow.reset_mock()
            flow.installer_receipt.side_effect = [ready, handover, invalid]
            with self.assertRaisesRegex(ValueError, "account creation") as failure:
                run(flow, monitor, console, installer, gnome, password)
            self.assertNotIn(key, str(failure.exception))
            flow.restart.assert_not_called()

    def test_installed_login_requires_greeter_then_gdm_then_verified_user_session(self):
        login = HARNESS["graphical_login"]
        ui, monitor, password = object(), object(), object()
        console = {"open_console": Mock(return_value=contextlib.nullcontext(ui))}
        guest = Mock()
        gnome = {"login": guest.login}
        login(guest, monitor, console, gnome, password)
        self.assertEqual(guest.mock_calls, [
            call.expect(rb"(?m)^FINITE_DAKOTA_BOOT_STAGE gdm-login-ready\r?$", filter_kernel_messages=True, timeout=1050),
            call.login(ui, password),
            call.expect(rb"(?m)^FINITE_DAKOTA_BOOT_STAGE graphical-session-ready\r?$",
                        filter_kernel_messages=True, timeout=240),
        ])
        for expected in (0, 1):
            guest.reset_mock()
            guest.expect.side_effect = [None] * expected + [RuntimeError("missing stage")]
            with self.assertRaisesRegex(RuntimeError, "missing stage"):
                login(guest, monitor, console, gnome, password)
            self.assertEqual(guest.login.call_count, expected)

    def test_private_handover_rejects_prior_receipt_order_before_account_entry(self):
        # Feed a complete old-protocol installation through the real reader.
        # A receipt queued before the wizard may not cause a login or restart.
        guest_type = HARNESS["InstallerGuest"]
        guest = guest_type.__new__(guest_type)
        guest.process = Mock()
        guest.process.poll.return_value = None
        guest.deadline = time.monotonic() + 60
        guest.records = io.BytesIO(
            b'{"marker":"FINITE_DAKOTA_GRAPHICAL_READY","value":{"disk":"vda","serial":"finite-dakota-target"}}\n'
            b'{"marker":"FINITE_DAKOTA_ISO_INSTALLED","value":{"recoveryKey":"private"}}\n')
        flow = Mock()
        with self.assertRaisesRegex(HARNESS["InstallerFailure"], "receipt-read-failed") as failure:
            HARNESS["graphical_install"](guest, Mock(), {"open_console": lambda *a, **kw: contextlib.nullcontext()},
                                          {"install": flow.install, "restart": flow.restart}, {"initial_setup": flow.setup},
                                          object())
        self.assertNotIn("private", str(failure.exception))
        flow.install.assert_called_once()
        flow.setup.assert_not_called()
        flow.restart.assert_not_called()

    def test_selects_blank_disk_by_exact_virtual_serial_and_matching_devno(self):
        row = ("vda", "17|preserve-this-identity|disk|68719476736", "disk", "", 68719476736, False, "")
        daemon = Mock()
        daemon.GetDisks.return_value = [row]
        select = INSTALL["target_disk"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            entry = path / "sysfs" / "vda"
            entry.mkdir(parents=True)
            kernel_devno = entry / "dev"
            kernel_serial = entry / "serial"
            kernel_devno.write_text("253:0\n")
            kernel_serial.write_text("finite-dakota-target\n")
            with patch.object(Path, "stat", autospec=True) as read_node:
                read_node.return_value = SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=os.makedev(253, 0))
                self.assertEqual(select(daemon, devices=path / "dev", sysfs=entry.parent), row[:2])
                daemon.GetDisks.assert_called_once_with(timeout=15)
                read_node.assert_called_once_with(path / "dev" / "vda", follow_symlinks=False)
                for serial in ("another-disk\n", "finite-dakota-target \n", None):
                    with self.subTest(serial=serial):
                        if serial is None:
                            kernel_serial.unlink()
                        else:
                            kernel_serial.write_text(serial)
                        with self.assertRaisesRegex(INSTALL["QualificationError"], "^disk-serial$"):
                            select(daemon, devices=path / "dev", sysfs=entry.parent)
                kernel_serial.write_text("finite-dakota-target\n")
                kernel_devno.write_text("253:1\n")
                with self.assertRaisesRegex(INSTALL["QualificationError"], "^disk-devno$"):
                    select(daemon, devices=path / "dev", sysfs=entry.parent)
                daemon.GetDisks.return_value = [(*row[:5], True, "")]
                with self.assertRaisesRegex(INSTALL["QualificationError"], "^disk-not-blank$"):
                    select(daemon, devices=path / "dev", sysfs=entry.parent)

    def test_installer_diagnostics_require_complete_allowlisted_signals(self):
        inspect = HARNESS["installer_diagnostics"]
        prefix = b"FINITE_DAKOTA_INSTALL"
        for code in INSTALL["INSTALL_PHASES"]:
            with self.subTest(phase=code):
                self.assertEqual(inspect(prefix + b"_PHASE " + code.encode() + b"\r\n"), (code, None))
        for code in INSTALL["INSTALL_FAILURES"]:
            with self.subTest(code=code):
                self.assertEqual(inspect(prefix + b"_FAILURE " + code.encode() + b"\r\n"), (None, code))
        self.assertEqual(
            inspect(prefix + b"_PHASE daemon-ready\r\n"
                    + prefix + b"_FAILURE unknown\n"
                    + prefix + b"_FAILURE disk-count with raw data\n"
                    + prefix + b"_FAILURE disk-serial"),
            ("daemon-ready", None),
        )
        self.assertEqual(INSTALL["QualificationError"]("untrusted").code, "driver-error")

    def test_qemu_failure_reports_fixed_category_and_never_console_text(self):
        inspect = HARNESS["installer_diagnostics"]
        startup = {
            "qemu-fw-cfg": b"-fw_cfg name=private: fw_cfg item name too long (max 55 bytes)",
            "qemu-kvm": b"failed to initialize kvm: Permission denied",
            "qemu-tpm": b"-tpmdev emulator: error communicating with TPM",
            "qemu-storage": b"Could not open private-file: Permission denied",
            "qemu-argument": b"-bad-option: invalid option",
        }
        for code, message in startup.items():
            with self.subTest(code=code):
                self.assertEqual(inspect(b"qemu-system-x86_64: " + message + b"\n"), (None, code))
        self.assertEqual(inspect(b"qemu-system-x86_64: warning: invalid option ignored\n"), (None, None))

        guest_type = HARNESS["InstallerGuest"]
        guest = guest_type.__new__(guest_type)
        guest.process = Mock()
        guest.process.poll.return_value = 1
        guest.output = b"qemu-system-x86_64: " + startup["qemu-fw-cfg"] + b"\n"
        with self.assertRaisesRegex(HARNESS["InstallerFailure"], r"qemu-fw-cfg, phase no-guest-signal, QEMU exit 1") as failure:
            guest.check_failure()
        self.assertNotIn("private", str(failure.exception))

    def test_installer_receipt_retains_private_data_and_sanitizes_unknown_failure(self):
        guest_type = HARNESS["InstallerGuest"]
        guest = guest_type.__new__(guest_type)
        guest.process = Mock()
        guest.process.poll.return_value = 0
        guest.output = b"FINITE_DAKOTA_INSTALL_PHASE live-guest-verified\n"
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            guest.check_failure()
            guest.check_failure()
        self.assertEqual(log.getvalue().count("live-guest-verified"), 1)

        secret = "-".join(["cbdefghi"] * 8)
        guest.record = Mock(return_value={"recoveryKey": secret})
        with contextlib.redirect_stdout(log):
            self.assertEqual(guest.installer_receipt(), {"recoveryKey": secret})
        guest.record.side_effect = ValueError(secret)
        with self.assertRaisesRegex(HARNESS["InstallerFailure"], "receipt-read-failed") as failure:
            guest.installer_receipt()
        self.assertNotIn(secret, str(failure.exception))
        self.assertNotIn(secret, log.getvalue())
        self.assertTrue(failure.exception.__suppress_context__)

    def test_installed_diagnostics_parse_only_complete_known_stages_and_matching_failure(self):
        inspect = HARNESS["installed_diagnostics"]
        progress = ("nix-first-boot-verified", "nix-accounts-ready", "nix-users-verified",
                    "nix-witness-verified", "nix-runtime-check")
        markers = b"".join(f"FINITE_DAKOTA_BOOT_STAGE {stage}\n".encode() for stage in progress)
        self.assertEqual(inspect(markers + b"Dakota ISO boot phase begin failed at line 98\n", "begin"),
                         (progress, "phase-script-failed at line 98"))
        output = (b"private host and disk details\nFINITE_DAKOTA_BOOT_STAGE service-started\r\n"
                  b"FINITE_DAKOTA_BOOT_STAGE private-content\nFINITE_DAKOTA_BOOT_STAGE observer-started\n"
                  b"FINITE_DAKOTA_BOOT_STAGE service-started\nDakota ISO boot phase recovery failed at line 12\n"
                  b"Dakota ISO guest failed at line 132 appended text\nFINITE_DAKOTA_BOOT_STAGE receipt-ready")
        stages = ("service-started", "observer-started")
        self.assertEqual(inspect(output, "begin"), (stages, None))
        self.assertEqual(inspect(output, "recovery"), (stages, "phase-script-failed at line 12"))
        self.assertEqual(inspect(output + b"\x00\nDakota ISO guest failed at line 132\r\n", "begin"),
                         (stages, "observer-failed at line 132"))
        observer_failure = output + b"\x00\nDakota ISO guest failed at line 7\r\n"
        for fault in ("unavailable", "malformed"):
            self.assertEqual(inspect(observer_failure + f"FINITE_DAKOTA_BOOT_EFI {fault}\r\n".encode(), "begin"),
                             (stages, f"efi-variable-{fault}"))
        self.assertEqual(inspect(observer_failure + b"FINITE_DAKOTA_BOOT_EFI private information\n", "begin"),
                         (stages, "observer-failed at line 7"))
        self.assertEqual(inspect(b"qemu-system-x86_64: Could not open private-file\n", "begin"),
                         ((), "qemu-storage"))

    def test_installed_foundation_diagnostic_is_phase_specific_and_bounded(self):
        inspect = HARNESS["installed_diagnostics"]
        stages = ("gdm-login-ready", "login-seat", "login-account", "login-service", "login-session-target",
                  "login-shell", "login-ownership", "graphical-session-ready")
        console = b"".join(f"FINITE_DAKOTA_BOOT_STAGE {stage}\r\n".encode() for stage in stages)
        self.assertEqual(inspect(console, "begin"), (stages, None))
        self.assertEqual(inspect(console, "desktop"), (stages, None))
        for stage in ("desktop-probes", "flatpak-launch", "homebrew-install", "homebrew-sandbox", "homebrew-seed",
                      "homebrew-catalog", "homebrew-tap", "homebrew-formula", "homebrew-receipt"):
            marker = f"Dakota Foundation desktop failed during {stage} at line 117\n".encode()
            self.assertEqual(inspect(marker, "desktop"), ((), f"Foundation failed during {stage} at line 117"))
            self.assertEqual(inspect(marker.replace(b"117", b"117 private details"), "desktop"), ((), None))
        for stage in ("cleanup", "seat", "greeter", "shell", "login-account", "session", "login-service",
                      "session-target", "ownership"):
            marker = f"FINITE_DAKOTA_BOOT_STAGE gdm-login-ready\nDakota Foundation begin failed during {stage} at line 117\n"
            self.assertEqual(inspect(marker.encode(), "begin"),
                             (("gdm-login-ready",), f"Foundation failed during {stage} at line 117"))
        for phase in HARNESS["PHASES"]:
            marker = f"Dakota Foundation {phase} failed during seed at line 117".encode()
            outer = f"Dakota ISO boot phase {phase} failed at line 120\n".encode()
            self.assertEqual(inspect(marker + b"\r\n" + outer, phase), ((), "Foundation failed during seed at line 117"))
            for bad in (marker, marker + b" details\n", marker.replace(b"seed", b"private") + b"\n",
                        marker.replace(b"117", b"12345") + b"\n"):
                self.assertEqual(inspect(bad, phase), ((), None))
            self.assertEqual(inspect(marker + b"\n", "desktop"), ((), None))

    def test_installed_guest_emits_new_stages_and_sanitizes_timeout_and_receipt_failures(self):
        guest_type = HARNESS["InstalledGuest"]
        guest = guest_type.__new__(guest_type)
        guest.phase, guest.stages = "begin", []
        guest.output = b"FINITE_DAKOTA_BOOT_STAGE service-started\nprivate guest data\n"
        log = io.StringIO()
        monitor = Path("mok.sock")
        native = {}
        guest.record = Mock(side_effect=RuntimeError("Timed out waiting for VM evidence: FINITE_DAKOTA_ISO_BOOT"))
        globals_ = guest_type.installed_receipt.__globals__
        screen = Mock(return_value="disk-unlock-text")
        with contextlib.redirect_stdout(log), patch.dict(globals_, {"installed_screen": screen}):
            guest.check_failure()
            guest.check_failure()
            reason = r"begin failed \(receipt-timeout, display disk-unlock-text, last stage service-started\)"
            with self.assertRaisesRegex(HARNESS["InstalledFailure"], reason):
                guest.installed_receipt(monitor, MOK, native)
        screen.assert_called_once_with(guest, monitor, MOK, native)
        self.assertEqual(log.getvalue(), "Dakota installed boot begin reached service-started\n")

        guest.record.side_effect = ValueError("private malformed receipt")
        with self.assertRaisesRegex(HARNESS["InstalledFailure"], "receipt-read-failed") as failure:
            guest.installed_receipt(monitor, MOK, native)
        self.assertNotIn("private", str(failure.exception))
        self.assertTrue(failure.exception.__suppress_context__)

    def test_slow_stage_boot_samples_once_without_restarting_the_receipt_reader(self):
        guest_type = HARNESS["InstalledGuest"]
        for phase, output, samples in (("stage", b"", 1), ("stage", b"firmware\nFINITE_DAKOTA_BOOT_STAGE checking-vm\n", 0),
                                       ("updated", b"", 0)):
            with self.subTest(phase=phase, samples=samples):
                guest = guest_type.__new__(guest_type)
                guest.phase, guest.stages, guest.output = phase, [], output
                monitor = Path("private.sock")
                screen = Mock(return_value="start-job-text")
                receipt = {"phase": phase}

                def wait_for_receipt(marker):
                    self.assertEqual(marker, HARNESS["BOOT_MARKER"])
                    for now in (59, 60, 120):
                        with patch("time.monotonic", return_value=now):
                            guest.check_failure()
                        self.assertEqual(screen.call_count, samples if now >= 60 else 0)
                    return receipt

                guest.record = Mock(side_effect=wait_for_receipt)
                log = io.StringIO()
                with patch.dict(guest_type.installed_receipt.__globals__, {"installed_screen": screen}), \
                        contextlib.redirect_stdout(log), patch("time.monotonic", return_value=0):
                    self.assertIs(guest.installed_receipt(monitor, MOK, {}), receipt)
                guest.record.assert_called_once_with(HARNESS["BOOT_MARKER"])
                self.assertEqual(log.getvalue().count("display start-job-text"), samples)
                self.assertNotIn("private", log.getvalue())

    def test_forward_path_forks_only_the_stopped_vm_and_restores_both_hardware_states(self):
        lifecycle = HARNESS["lifecycle"]
        with tempfile.TemporaryDirectory() as temporary, patch.dict(lifecycle.__globals__, run=Mock()):
            work = Path(temporary)
            variables, state = work / "OVMF_VARS.fd", work / "tpm" / "state"
            state.parent.mkdir()
            for path in (variables, state):
                path.write_text("original")
            run = lifecycle.__globals__["run"]
            self.assertEqual(tuple(lifecycle(work, False)), HARNESS["PHASES"])
            run.assert_not_called()
            phases = []
            for phase in lifecycle(work, True):
                phases.append(phase)
                if phase == "forward-stage":
                    for path in (variables, state):
                        path.write_text("forward")
                if phase in ("forward-boot", "forward-rollback", "updated", "rolled-back"):
                    for path in (variables, state):
                        self.assertEqual(path.read_text(), "forward" if phase.startswith("forward-") else "original")
            self.assertEqual(phases, ["begin", "tpm", "recovery", "stage", "forward-stage", "forward-boot",
                                      "forward-rollback", "updated", "rolled-back"])
            self.assertEqual(run.call_args_list, [
                call("qemu-img", "snapshot", flag, "prior", work / "installed.qcow2", timeout=180)
                for flag in ("-c", "-a", "-d")])

    def test_every_installed_phase_has_a_private_monitor_and_only_its_own_media(self):
        for phase in (*HARNESS["PHASES"], *HARNESS["FORWARD"], "desktop"):
            with self.subTest(phase=phase):
                monitor = Path("boots") / f"{phase}.sock"
                devices = HARNESS["installed_devices"](phase, monitor, ["update"])
                media = ["update"] if phase in ("stage", "forward-stage") else []
                self.assertEqual(devices, ["-qmp", f"unix:{monitor},server=on,wait=off", *media])

    def test_live_media_are_exact_for_both_installer_layouts(self):
        firmware, work = Path("/fw"), Path("/work")

        def drive(name, path, driver="raw", ro=True):
            return {"device": name, "inserted": {"file": str(path), "drv": driver,
                                                  "ro": ro, "backing_file_depth": 0}}

        target = drive("target", work / "installed.qcow2", "qcow2", False)
        kit = drive("nixkit", work / "provision-nix.raw")
        update = drive("update", work / "update.raw")
        base = [drive("pflash0", firmware / "OVMF_CODE_4M.secboot.fd"),
                drive("pflash1", work / "OVMF_VARS.fd", ro=False),
                {"device": "ide2-cd0", "removable": True}, target]

        installer = work / "finite.iso"
        media = drive("media", installer)
        for phase in (*HARNESS["PHASES"], *HARNESS["FORWARD"], "desktop", "install"):
            for separate in (False, True):
                with self.subTest(phase=phase, separate=separate):
                    def verify(blocks):
                        HARNESS["validate_installed_media"](blocks, phase, firmware, work,
                                                           separate_kit=separate, installer_iso=installer)

                    blocks = base.copy()
                    if phase == "install":
                        blocks.append(media)
                        if separate:
                            with self.assertRaisesRegex(ValueError, "embedded installer"):
                                verify(blocks)
                            continue
                    elif phase in ("stage", "forward-stage"):
                        blocks.append(update)
                    elif phase == "begin" and separate:
                        blocks.append(kit)
                    verify(list(reversed(blocks)))
                    for i in range(len(blocks)):
                        if "inserted" in blocks[i]:
                            with self.assertRaisesRegex(ValueError, "Missing"):
                                verify(blocks[:i] + blocks[i + 1:])
                    for extra in (kit, update, target, media, drive("ide2-cd0", "/private/live.iso"),
                                  drive("other", "/private/disk"), {"device": "other"}):
                        with self.assertRaisesRegex(ValueError, "Unexpected") as error:
                            verify([*blocks, extra])
                        self.assertNotIn("private", str(error.exception))
                    for change in (dict(file="/private/substitution"), dict(drv="other"),
                                   dict(ro=not blocks[-1]["inserted"]["ro"]), dict(backing_file_depth=1)):
                        bad = {**blocks[-1], "inserted": {**blocks[-1]["inserted"], **change}}
                        with self.assertRaisesRegex(ValueError, "Wrong image") as error:
                            verify([*blocks[:-1], bad])
                        self.assertNotIn("private", str(error.exception))

    def test_media_query_requires_live_read_only_qmp_inventory(self):
        guest = SimpleNamespace(deadline=time.monotonic() + 60)
        connection = MagicMock()
        connection.__enter__.return_value = connection
        channel = connection.makefile.return_value.__enter__.return_value
        channel.readline.return_value = b'{"QMP": {}}\n'
        qmp = Mock(side_effect=[{}, []])
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            monitor = work / "qmp.sock"
            with patch("socket.socket", return_value=connection), patch.object(Path, "is_socket", return_value=True):
                with self.assertRaisesRegex(ValueError, "Missing Dakota media"):
                    HARNESS["check_installed_media"](guest, monitor, qmp, "begin", work, work, separate_kit=False)
            connection.connect.assert_called_once_with(str(monitor))
            self.assertEqual(qmp.call_args_list, [call(channel, "qmp_capabilities"), call(channel, "query-block")])

    def test_installed_screen_uses_only_read_only_qmp_and_discards_the_private_frame(self):
        guest = Mock()
        guest.process.poll.return_value = None
        connection = MagicMock()
        connection.__enter__.return_value = connection
        console = Mock()
        console.message.return_value = {"QMP": {}}
        native = {"UNLOCK_SCREEN": re.compile(r"enter the passphrase")}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            monitor = root / "qmp.sock"

            def observe(command, **arguments):
                if command == "screendump":
                    Path(arguments["filename"]).write_bytes(b"private frame fixture")

            console.command.side_effect = observe
            mok = {**MOK, "Console": Mock(return_value=console),
                   "recognize": Mock(return_value=" enter the passphrase private words ")}
            with patch.object(Path, "is_socket", return_value=True), patch("socket.socket", return_value=connection):
                self.assertEqual(HARNESS["installed_screen"](guest, monitor, mok, native), "disk-unlock-text")
            screenshot = mok["recognize"].call_args.args[0]
            self.assertEqual(console.command.call_args_list,
                             [call("qmp_capabilities"), call("screendump", filename=str(screenshot))])
            self.assertEqual(list(root.iterdir()), [])

        classify = HARNESS["classify_boot_screen"]
        for raw, expected in (("Security Violation: private text", "security-violation-text"),
                              ("A start job is running for private path", "start-job-text"),
                              ("Timed out waiting for device private UUID", "device-timeout-text"),
                              ("No bootable device private ID", "no-bootable-device-text"),
                              ("private unrelated details", "unrecognized")):
            with self.subTest(expected=expected):
                self.assertEqual(classify(MOK["words"](raw), MOK, native), expected)

    def test_mok_variable_summary_restricts_guid_and_decodes_signed_timeout(self):
        summarize = MOK["summarize_variables"]
        new = {"name": "MokNew", "guid": SHIM_GUID, "attr": 7, "data": "deadbeef"}
        auth = {"name": "MokAuth", "guid": SHIM_GUID, "attr": 7, "data": "feedface"}
        timeout = {"name": "MokTimeout", "guid": SHIM_GUID, "attr": 7}
        for data, state in (("ffffffff", "indefinite"), ("00000000", "zero"),
                            ("3c000000", "countdown"), ("ffff", "invalid"), (None, "invalid")):
            with self.subTest(state=state, data=data):
                snapshot = {"version": 2, "variables": [new, auth, {**timeout, "data": data}]}
                actual = summarize(snapshot, SHIM_GUID)
                self.assertEqual(actual, f"MokNew=present, MokAuth=present, MokTimeout={state}")
                self.assertNotIn("feedface", actual)
                self.assertNotIn("deadbeef", actual)
        snapshot = {"version": 2, "variables": [{**new, "guid": "foreign"}]}
        self.assertEqual(summarize(snapshot, SHIM_GUID), "MokNew=absent, MokAuth=absent, MokTimeout=absent")
        for snapshot in (None, {"version": 1, "variables": []}, {"version": 2, "variables": [new, new]}):
            with self.subTest(snapshot=snapshot):
                self.assertEqual(summarize(snapshot, SHIM_GUID), "unavailable")

    def test_mok_firmware_subprocess_suppresses_private_output_and_uses_read_only_json(self):
        inspect = MOK["firmware_state"]
        with tempfile.TemporaryDirectory() as directory:
            variables = Path(directory) / "OVMF_VARS.fd"
            variables.write_bytes(b"firmware fixture")
            with patch("subprocess.run") as run:
                run.return_value = SimpleNamespace(stdout=json.dumps({"version": 2, "variables": []}).encode())
                self.assertEqual(inspect(variables, SHIM_GUID), "MokNew=absent, MokAuth=absent, MokTimeout=absent")
                run.assert_called_once_with(
                    ["virt-fw-vars", "--input", str(variables), "--output-json", "-"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=True,
                )
                run.return_value.stdout = b"private malformed variable dump"
                self.assertEqual(inspect(variables, SHIM_GUID), "unavailable")
                run.side_effect = subprocess.CalledProcessError(1, "virt-fw-vars", output=b"private error")
                self.assertEqual(inspect(variables, SHIM_GUID), "unavailable")

    def test_mok_entry_ocr_records_only_known_text_without_changing_match(self):
        guest = Mock(deadline=float("inf"))
        guest.read_console.return_value = False
        with tempfile.TemporaryDirectory() as directory:
            screenshot = Path(directory) / "screen.ppm"
            screenshot.write_bytes(b"synthetic frame")
            console = MOK["Console"](guest, Mock(), screenshot)
            console.command = Mock()
            with patch("subprocess.check_output", return_value=b"Perform MOK management\nprivate screen data"):
                with self.assertRaisesRegex(RuntimeError, "exited while waiting for MokManager entry prompt"):
                    console.screen("entry prompt", lambda screen: "continue boot" in screen)
            self.assertEqual(console.entry_text, {"management-text"})
            self.assertNotIn("private", str(console.entry_text))


if __name__ == "__main__":
    unittest.main()
