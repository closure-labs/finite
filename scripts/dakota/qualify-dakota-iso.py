#!/usr/bin/env python3
"""Exercise the exact Dakota ISO in a disposable QEMU VM with persistent TPM."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import gzip
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
NATIVE = HERE.parent / "native-installer"
sys.path.insert(0, str(NATIVE))

ISO = runpy.run_path(str(NATIVE / "qualify-iso.py"))
TPM_QEMU = ("/usr/bin/python3", "-I", str(HERE / "tpm-qemu.py"))
PROOF = runpy.run_path(str(HERE.parent / "ci/dakota_provider_evidence.py"))
HOME_STORE = HERE / "home-store.py"
APP_PROBES = HERE.parents[1] / "tests/integration"
home_closure = runpy.run_path(str(HOME_STORE))["home_closure"]
TARGET = "finite-dakota-target"
MEMORY_MIB = 6144
PHASES = PROOF["PHASES"]
FORWARD = PROOF["FORWARD_PHASES"]
FINITE_IMAGE = "ghcr.io/closure-labs/finite"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
VERITY = re.compile(r"[0-9a-f]{128}")

INSTALL_GUEST = HERE / "qualify-iso-install.py"
TARGET_MARKER = "FINITE_DAKOTA_GRAPHICAL_READY"
SETUP_MARKER = "FINITE_DAKOTA_SETUP_READY"
INSTALL_MARKER = "FINITE_DAKOTA_ISO_INSTALLED"
BOOT_MARKER = "FINITE_DAKOTA_ISO_BOOT"
INSTALL_SIGNALS = runpy.run_path(str(INSTALL_GUEST))
INSTALL_PHASES = INSTALL_SIGNALS["INSTALL_PHASES"]
INSTALL_FAILURES = INSTALL_SIGNALS["INSTALL_FAILURES"]
INSTALL_SIGNAL = re.compile(
    rb"(?m)^FINITE_DAKOTA_INSTALL_(PHASE|FAILURE) ([a-z-]{1,32})\r?$"
)
QEMU_LINE = re.compile(rb"(?m)^qemu-system-x86_64: ([^\r\n]{1,1024})\r?$")
QEMU_FAILURES = (
    ("qemu-fw-cfg", rb"fw_cfg.*(?:too long|duplicate|invalid|failed|cannot|could not)|duplicate fw_cfg"),
    ("qemu-kvm", rb"failed to initialize kvm|could not access kvm|kvm acceleration not available"),
    ("qemu-tpm", rb"tpm.*(?:failed|error|invalid|could not|cannot)|(?:failed|error|could not|cannot).*tpm"),
    ("qemu-storage", rb"could not open.*|failed to get.*write.*lock|no space left on device"),
    ("qemu-argument", rb"invalid (?:option|parameter)|unsupported option|parameter .* is unexpected"),
)
BOOT_STAGES = frozenset((
    "checking-vm", "gdm-login-ready", "graphical-session-ready",
    "foundation-seed-ready", "foundation-login-started", "foundation-login-finished", "resolver-sandbox-verified",
    "foundation-closure-started", "foundation-closure-finished",
    "session-paths-verified", "profile-launcher-verified", "apparmor-verified", "apparmor-compatibility-verified",
    "login-seat", "login-account", "login-service", "login-session-target", "login-shell", "login-ownership", "login-shell-store",
    "service-started", "observer-started", "secure-boot-verified", "first-boot-services-verified",
    "installed-entry-verified", "encrypted-root-verified", "observer-passed", "nix-first-boot-verified",
    "nix-accounts-ready", "nix-users-verified", "nix-witness-verified",
    "nix-runtime-check", "nix-daemon-verified", "archive-verified", "forward-slot-verified",
    "forward-slot-cleared", "switch-started", "switch-staged", "receipt-ready",
))
BOOT_STAGE = re.compile(rb"(?m)^FINITE_DAKOTA_BOOT_STAGE ([a-z-]{1,40})\r?$")
LOGIN_METRICS = re.compile(
    rb"(?m)^FINITE_DAKOTA_LOGIN_MS ([0-9]{1,7}) ([0-9]{1,5}) ([0-9]{1,5}) "
    rb"(-1|[0-9]{1,7}) (-1|[0-9]{1,7}) (-1|[0-9]{1,7})\r?\n"
)
EFI_READER_FAILURE = re.compile(rb"(?m)^FINITE_DAKOTA_BOOT_EFI (unavailable|malformed)\r?$")
OBSERVER_FAILURE = re.compile(rb"(?m)^Dakota ISO guest failed at line ([1-9][0-9]{0,3})\r?$")
BOOT_SCRIPT_FAILURE = re.compile(
    rb"(?m)^Dakota ISO boot phase ([a-z-]{1,20}) failed at line ([1-9][0-9]{0,3})\r?$"
)
FOUNDATION_FAILURE = re.compile(
    rb"(?m)^Dakota Foundation ([a-z-]{1,20}) failed during "
    rb"(identity|account|manager|network|verification|cleanup|seat|greeter|shell|login-account|"
    rb"(?:seed|activation)(?:-(?:query|apply|configure|command|busy|invalid|io|exit|unit|not-started|inactive))?|"
    rb"activation-(?:pending|missing-pending)|resolver-(?:sandbox|mount)|"
    rb"shell-environment|manager-environment|login-shell|profile-launcher|home-closure|"
    rb"apparmor-(?:enforcement|audit)|brew-setup|desktop-tools|desktop-probes|flatpak-launch|"
    rb"homebrew-(?:install|sandbox|seed|catalog|tap|formula|receipt)|"
    rb"session|login-service|session-target|ownership|shell-store) at line ([1-9][0-9]{0,3})\r?\n"
)
BOOT_SCREEN_TEXT = (
    ("security violation", "security-violation-text"),
    ("access denied", "access-denied-text"),
    ("no bootable device", "no-bootable-device-text"),
    ("no bootable option", "no-bootable-device-text"),
    ("welcome to emergency mode", "emergency-mode-text"),
    ("entering emergency mode", "emergency-mode-text"),
    ("timed out waiting for device", "device-timeout-text"),
    ("a start job is running", "start-job-text"),
    ("welcome to gnome", "login-text"),
    ("login", "login-text"),
)


class InstallerFailure(RuntimeError):
    """Contains only fixed host codes, phases and a process exit code."""


def qemu_diagnostic(complete):
    for match in QEMU_LINE.finditer(complete):
        diagnostic = match[1].lower()
        if diagnostic.startswith(b"warning:"):
            continue
        for code, pattern in QEMU_FAILURES:
            if re.search(pattern, diagnostic):
                return code
    if re.search(rb"(?m)^(?:\[ *[0-9.]+\] )?Kernel panic - not syncing:", complete):
        return "kernel-panic"
    return None


def installer_diagnostics(console):
    # Guest and QEMU output remain private. Only recognize complete lines
    # matching the fixed protocol or a known QEMU startup diagnostic.
    phase = failure = None
    complete = console[:console.rfind(b"\n") + 1]
    for match in INSTALL_SIGNAL.finditer(complete):
        kind, code = match[1], match[2].decode("ascii")
        if kind == b"PHASE" and code in INSTALL_PHASES:
            phase = code
        if kind == b"FAILURE" and code in INSTALL_FAILURES:
            failure = code
    return phase, failure or qemu_diagnostic(complete)


def qemu_launcher(arguments):
    # Both Dakota trials use the host seccomp binding and the pinned QEMU
    # on PATH. Recovery has no TPM and must exercise the normal launcher.
    return TPM_QEMU if "-tpmdev" in arguments else ("qemu-system-x86_64",)


class DakotaGuest(ISO["Guest"]):
    def __init__(self, arguments, log, timeout):
        super().__init__(arguments, log, timeout, launcher=qemu_launcher(arguments))


class InstallerGuest(DakotaGuest):
    phase = "no-guest-signal"

    def diagnostic(self, code):
        status = self.process.poll()
        exit_status = str(status) if status is not None else "unavailable"
        detail = INSTALL_FAILURES.get(code, code)
        return InstallerFailure(f"Dakota first installer VM failed ({detail}, phase {self.phase}, QEMU exit {exit_status})")

    def check_failure(self):
        phase, code = installer_diagnostics(self.output)
        if phase and phase != self.phase:
            self.phase = phase
            print(f"Dakota first installer VM reached {phase}", flush=True)
        if code:
            raise self.diagnostic(code)
        super().check_failure()

    def installer_receipt(self, marker=INSTALL_MARKER, *, timeout=None):
        try:
            return self.record(marker, timeout=timeout)
        except InstallerFailure:
            raise
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as error:
            if str(error) == f"Timed out waiting for VM evidence: {marker}":
                code = "receipt-timeout"
            elif str(error) == f"QEMU exited while waiting for VM evidence: {marker}":
                code = "qemu-exited-before-receipt"
            else:
                code = "receipt-read-failed"
            raise self.diagnostic(code) from None


def foundation_failure(console, phase):
    for marker in FOUNDATION_FAILURE.finditer(console):
        if marker[1].decode("ascii") == phase:
            return f"failed during {marker[2].decode('ascii')} at line {int(marker[3])}"
    return None


def login_timing(console):
    """Format bounded numeric diagnostics, separate from acceptance evidence."""
    match = LOGIN_METRICS.search(console)
    if not match:
        return None
    elapsed, copies, builds, copy_at, build_at, activation = map(int, match.groups())
    if (elapsed > 4_200_000 or copies + builds > 20_000 or max(copy_at, build_at, activation) > elapsed
            or (copies == 0) != (copy_at == -1) or (builds == 0) != (build_at == -1)):
        return None
    return (f"Dakota Foundation timing service_ms={elapsed} copy_lines={copies} build_lines={builds} "
            f"last_copy_at_ms={copy_at} last_build_at_ms={build_at} activation_at_ms={activation}")


def installed_diagnostics(console, phase):
    complete = console[:console.rfind(b"\n") + 1]
    signals = (match[1].decode("ascii") for match in BOOT_STAGE.finditer(complete))
    stages = tuple(dict.fromkeys(code for code in signals if code in BOOT_STAGES))
    reader = EFI_READER_FAILURE.search(complete)
    if reader:
        return stages, "efi-variable-" + reader[1].decode("ascii")
    observer = OBSERVER_FAILURE.search(complete)
    if observer:
        return stages, f"observer-failed at line {int(observer[1])}"
    if failure := foundation_failure(complete, phase):
        return stages, "Foundation " + failure
    for marker in BOOT_SCRIPT_FAILURE.finditer(complete):
        if marker[1].decode("ascii") == phase:
            return stages, f"phase-script-failed at line {int(marker[2])}"
    return stages, qemu_diagnostic(complete)


def classify_boot_screen(screen, mok, native):
    if native["UNLOCK_SCREEN"].search(screen):
        return "disk-unlock-text"
    for phrase, code in BOOT_SCREEN_TEXT:
        if mok["displayed"](screen, phrase):
            return code
    return "unrecognized"


def installed_screen(guest, monitor, mok, native):
    """Read one local QMP frame for diagnosis, with no changes to the console."""
    try:
        if not monitor.is_socket() or guest.process.poll() is not None:
            return "unavailable"
        with tempfile.TemporaryDirectory(prefix="boot-diagnostic-", dir=monitor.parent) as temporary, \
                socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(3)
            connection.connect(str(monitor))
            with connection.makefile("rwb") as channel:
                screenshot = Path(temporary) / "screen.ppm"
                console = mok["Console"](guest, channel, screenshot)
                if "QMP" not in console.message():
                    return "unavailable"
                console.command("qmp_capabilities")
                console.command("screendump", filename=str(screenshot))
                if not 0 < screenshot.stat().st_size <= mok["MAX_SCREEN_BYTES"]:
                    return "unavailable"
                return classify_boot_screen(mok["recognize"](screenshot), mok, native)
    except (AttributeError, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return "unavailable"


class InstalledFailure(RuntimeError):
    """Host-rendered diagnostics from allowlisted installed boot signals."""


class InstalledGuest(DakotaGuest):
    early_screen = None
    login_start = closure_start = None

    def __init__(self, arguments, log, timeout, phase):
        super().__init__(arguments, log, timeout)
        self.phase = phase
        self.stages = []

    def diagnostic(self, outcome):
        stage = self.stages[-1] if self.stages else "no-guest-signal"
        return InstalledFailure(f"Dakota installed boot {self.phase} failed ({outcome}, last stage {stage})")

    def check_failure(self):
        stages, failure = installed_diagnostics(self.output, self.phase)
        for stage in stages:
            if stage not in self.stages:
                self.stages.append(stage)
                print(f"Dakota installed boot {self.phase} reached {stage}", flush=True)
                if self.phase == "desktop":
                    if stage == "foundation-login-started":
                        self.login_start = time.monotonic()
                    elif stage == "foundation-login-finished":
                        if self.login_start is not None:
                            elapsed("online-login-wait", self.login_start)
                        if metrics := login_timing(self.output):
                            print(metrics, flush=True)
                    elif stage == "foundation-closure-started":
                        self.closure_start = time.monotonic()
                    elif stage == "foundation-closure-finished" and self.closure_start is not None:
                        elapsed("home-closure", self.closure_start)
        if failure:
            raise self.diagnostic(failure)
        try:
            super().check_failure()
        except RuntimeError:
            raise self.diagnostic("guest-failure") from None
        if self.early_screen and not self.stages and time.monotonic() >= self.early_screen[0]:
            _, monitor, mok, native = self.early_screen
            self.early_screen = None
            screen = installed_screen(self, monitor, mok, native)
            print(f"Dakota installed boot stage awaiting first signal, display {screen}", flush=True)

    def installed_receipt(self, monitor, mok, native):
        # The staging deadline includes applying the update. A stalled boot
        # can blank its screen long before then. Sample once while waiting,
        # without interrupting record() or losing a partial receipt.
        if self.phase in ("stage", "forward-stage"):
            self.early_screen = (time.monotonic() + 60, monitor, mok, native)
        try:
            return self.record(BOOT_MARKER)
        except InstalledFailure:
            raise
        except RuntimeError as error:
            if str(error) == f"Timed out waiting for VM evidence: {BOOT_MARKER}":
                self.check_failure()
                screen = installed_screen(self, monitor, mok, native)
                raise self.diagnostic(f"receipt-timeout, display {screen}") from None
            if str(error) == f"QEMU exited while waiting for VM evidence: {BOOT_MARKER}":
                raise self.diagnostic("qemu-exited-before-receipt") from None
            raise self.diagnostic("receipt-read-failed") from None
        except (KeyError, OSError, TypeError, ValueError):
            raise self.diagnostic("receipt-read-failed") from None


def run(*args, timeout=60):
    subprocess.run(args, check=True, timeout=timeout)


def elapsed(step, start):
    print(f"Dakota stock timing {step} seconds={time.monotonic() - start:.2f}", flush=True)


@contextmanager
def timing(step):
    start = time.monotonic()
    try:
        yield
    finally:
        elapsed(step, start)


@contextmanager
def tpm(state, enabled=True):
    if not enabled:
        yield []
        return
    socket = state.parent / "tpm.sock"
    socket.unlink(missing_ok=True)
    with subprocess.Popen([
        "swtpm", "socket", "--tpm2", "--tpmstate", f"dir={state}",
        "--ctrl", f"type=unixio,path={socket}", "--flags", "not-need-init",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as daemon:
        try:
            deadline = time.monotonic() + 10
            while not socket.is_socket():
                if daemon.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("Disposable TPM did not start")
                time.sleep(0.1)
            yield ["-chardev", f"socket,id=chrtpm,path={socket}",
                   "-tpmdev", "emulator,id=tpm0,chardev=chrtpm", "-device", "tpm-tis,tpmdev=tpm0"]
        finally:
            daemon.terminate()
            try:
                daemon.wait(timeout=10)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait(timeout=10)
            socket.unlink(missing_ok=True)


def credentials(program, command, extras=None, *, stock_installed=False, graphical=False):
    """Pass systemd credentials through SMBIOS, as Dakota's smoke test does."""
    # Wait for normal first-boot activation without pulling the service in.
    ordering = "After=finite-nix-first-boot.service\n" if stock_installed else ""
    # A oneshot ordered before multi-user.target would block GDM while
    # waiting for its own UI. Type=exec still reports exec failures.
    kind = "exec" if graphical else "oneshot"
    unit = (
        "[Unit]\nAfter=local-fs.target dbus.service dakota-installer.service "
        "dakota-tpm-reseal.service dakota-secure-boot-update.service\n"
        f"{ordering}"
        f"Wants=local-fs.target\n[Service]\nType={kind}\nTimeoutStartSec=infinity\n"
        "StandardOutput=file:/dev/ttyS0\nStandardError=file:/dev/ttyS0\n"
        "LoadCredential=finite-dakota-qa\n"
        + "".join(f"LoadCredential={name}\n" for name in (extras or {}))
        + f"ExecStart={command}\n"
    )
    values = {
        "systemd.extra-unit.finite-dakota-iso.service": unit,
        "systemd.unit-dropin.graphical.target": "[Unit]\nWants=finite-dakota-iso.service\n",
        "systemd.unit-dropin.multi-user.target": "[Unit]\nWants=finite-dakota-iso.service\n",
        "finite-dakota-qa": program,
        **(extras or {}),
    }
    result = []
    for name, text in values.items():
        # SMBIOS Type 11 has a 64 KiB record budget for all credentials.
        data = text.encode("utf-8")
        if name.endswith(".gz"):
            data = gzip.compress(data, mtime=0)
        encoded = base64.b64encode(data).decode("ascii")
        result.extend(["-smbios", f"type=11,value=io.systemd.credential.binary:{name}={encoded}"])
    if sum(map(len, result[1::2])) >= 64 * 1024:
        raise ValueError("Dakota credentials exceed the SMBIOS Type 11 budget")
    return result


def firmware_mode(source, destination, secure):
    replacement = destination.with_suffix(".new")
    run("virt-fw-vars", "--input", source, "--output", replacement,
        "--set-true" if secure else "--set-false", "SecureBootEnable")
    replacement.replace(destination)


def acceptance_state(path, pin, variant):
    source = pin if variant == "base" else pin["update"]
    value = json.loads(path.read_text())
    # Both deployments need the persistent Nix mountpoint. The original
    # Dakota digest identifies the signed parent, never the installed image.
    if (not isinstance(value, dict) or value.get("variant") != variant
            or value.get("image") != pin["nativeImage"]
            or not DIGEST.fullmatch(source["nativeDigest"]) or source["nativeDigest"] == source["digest"]
            or value.get("manifestDigest") != source["nativeDigest"]
            or value.get("vendorManifestDigest") != source["digest"]
            or value.get("sourceRevision") != source["revision"]
            or value.get("certificateDerSha256") != pin["bootCertificateDerSha256"]
            or not isinstance(value.get("bootableRootDigest"), str)
            or not VERITY.fullmatch(value["bootableRootDigest"])):
        raise ValueError(f"Expected exact native Dakota {variant} manifest and composefs identity")
    return value


def validate_media(image, base, pin, iso_sha256, integrity_sha256):
    vendor = image.get("upstream")
    if (type(image.get("schema")) is not int or image["schema"] != 1 or image.get("isoSha256") != iso_sha256
            or image.get("manifestDigest") != base["manifestDigest"]
            or image.get("bootableRootDigest") != base["bootableRootDigest"]
            or image.get("imageOrigin") != pin["nativeImage"] + "@" + pin["nativeDigest"]
            or not isinstance(vendor, dict) or vendor.get("baseDigest") != pin["digest"]
            or vendor.get("installerRevision") != pin["installerRevision"]
            or image.get("type1IntegritySha256") != integrity_sha256):
        raise ValueError("The Dakota ISO differs from the verified builder receipt")


@timing("update-media")
def media(archive, receipt, work):
    folder = work / "update-files"
    folder.mkdir()
    staged = folder / "update.oci.tar"
    try:
        os.link(archive, staged)
    except OSError:
        shutil.copyfile(archive, staged)
    shutil.copyfile(receipt, folder / "update.json")
    disk = work / "update.raw"
    ISO["prepare_readonly_inputs"](disk, folder, staged.stat().st_size)
    run("e2label", disk, "DAKOTAUPDATE")
    shutil.rmtree(folder)
    return ["-drive", f"if=none,id=update,format=raw,readonly=on,file={disk}",
            "-device", "virtio-blk-pci,drive=update,serial=finite-dakota-update"]


def install_with_update(install, archive, receipt, work):
    # The installer only sees the ISO. Its target, TPM and firmware do not
    # share files with the update disk. Drain the worker before scratch cleanup.
    with ThreadPoolExecutor(max_workers=1) as worker:
        update = worker.submit(media, archive, receipt, work)
        try:
            with timing("installer"):
                recovery = install()
        finally:
            # Retrieve the exception even if both jobs failed.
            update_media = update.result()
        return recovery, update_media


def provisioning_media(kit, work):
    # Only the separate Foundation UKI harness uses this read-only disk.
    # Preserve modes and symlinks such as the Nix runtime's loader paths.
    size = int(subprocess.check_output(["du", "-sb", "--", kit], text=True).split()[0])
    disk = work / "provision-nix.raw"
    ISO["prepare_readonly_inputs"](disk, kit, size)
    run("e2label", disk, "DAKOTANIX")
    return ["-drive", f"if=none,id=nixkit,format=raw,readonly=on,file={disk}",
            "-device", "virtio-blk-pci,drive=nixkit,serial=finite-dakota-nix"]


def installed_devices(phase, monitor, update_media):
    # Every installed boot needs media checks and private display diagnostics.
    # Only the graphical and disk recovery stages receive input.
    devices = ["-qmp", f"unix:{monitor},server=on,wait=off"]
    if phase in ("stage", "forward-stage"):
        devices.extend(update_media)
    return devices


def validate_installed_media(blocks, phase, firmware, work, *, separate_kit, installer_iso=None):
    """Match the live QEMU backends, independent of the guest's logical devices."""
    expected = {
        "pflash0": (firmware / "OVMF_CODE_4M.secboot.fd", "raw", True),
        "pflash1": (work / "OVMF_VARS.fd", "raw", False),
        "target": (work / "installed.qcow2", "qcow2", False),
    }
    if phase == "install":
        if installer_iso is None or separate_kit:
            raise ValueError("Expected only the exact embedded installer")
        expected["media"] = (installer_iso, "raw", True)
    if phase == "begin" and separate_kit:
        expected["nixkit"] = (work / "provision-nix.raw", "raw", True)
    if phase in ("stage", "forward-stage"):
        expected["update"] = (work / "update.raw", "raw", True)

    if not isinstance(blocks, list):
        raise ValueError("Invalid QEMU media inventory")
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get("device"), str):
            raise ValueError("Invalid QEMU block device")
        # Q35 can expose an empty optical drive with a nonzero guest size.
        if "inserted" not in block and block.get("removable") is True:
            continue
        name = block["device"]
        if name not in expected:
            raise ValueError("Unexpected or duplicate media on installed Dakota boot")
        path, driver, readonly = expected.pop(name)
        media = block.get("inserted")
        if (not isinstance(media, dict) or media.get("file") != str(path)
                or media.get("drv") != driver or media.get("ro") is not readonly
                or media.get("backing_file_depth") != 0 or "backing_file" in media):
            raise ValueError(f"Wrong image or access mode for Dakota {name}")
    if expected:
        raise ValueError("Missing Dakota media: " + ", ".join(sorted(expected)))


def check_installed_media(guest, monitor, qmp, phase, firmware, work, *, separate_kit, installer_iso=None):
    deadline = min(guest.deadline, time.monotonic() + 60)
    while not monitor.is_socket():
        if time.monotonic() >= deadline or not guest.read_console(0.25):
            raise RuntimeError("Dakota media monitor unavailable")
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(10)
        connection.connect(str(monitor))
        with connection.makefile("rwb") as channel:
            if "QMP" not in json.loads(channel.readline()):
                raise RuntimeError("Invalid Dakota media monitor greeting")
            qmp(channel, "qmp_capabilities")
            blocks = qmp(channel, "query-block")
    validate_installed_media(blocks, phase, firmware, work, separate_kit=separate_kit, installer_iso=installer_iso)
    print(f"Verified Dakota attached media for {phase}", flush=True)


def validate(receipt, expected):
    files = expected.get("bootFiles", {})
    observed = receipt.get("bootFiles", {})
    comparisons = {
        "/vmlinuz": "kernelSha256",
        "/initramfs.img": "initrdSha256",
        "/systemd-bootx64.efi.signed": "loaderSha256",
    }
    for suffix, field in comparisons.items():
        matches = [digest for path, digest in files.items() if path.endswith(suffix)]
        if len(matches) != 1 or observed.get(field) != matches[0]:
            raise ValueError("Installed Dakota boot file differs from the verified input: " + field)
    if observed.get("certificateDerSha256") != expected["certificateDerSha256"]:
        raise ValueError("Installed Dakota certificate differs from the verified input")
    if (receipt.get("rootVerity") != expected["bootableRootDigest"]
            or receipt.get("manifestDigest") != expected["manifestDigest"]
            or any(receipt.get(field) is not True for field in ("secureBoot", "shimValidated", "mokEnrolled"))
            or receipt.get("missingVerityAllowed") is not False or receipt.get("bootType") != "Bls"):
        raise ValueError("Installed Dakota receipt differs from the expected Secure Boot and image identity")


def private_recovery(install):
    if install.keys() != {"accountCreated", "recoveryKey"} or install["accountCreated"] is not True:
        raise ValueError("Missing evidence for account creation during the Dakota installation")
    value = install.get("recoveryKey", "")
    if not isinstance(value, str) or not re.fullmatch(r"(?:[cbdefghijklnrtuv]{8}-){7}[cbdefghijklnrtuv]{8}", value):
        raise ValueError("Installer returned no valid Dakota recovery key")
    return value


def payload_digest(image):
    digest = image.get("nixPayloadSha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("The Dakota ISO receipt lacks a valid Nix payload digest")
    return digest


def validate_nix(nix, provider, payload_sha256, receipts):
    if (not isinstance(nix, dict) or nix.get("provider") != provider
            or nix.get("payloadSha256") != payload_sha256
            or nix.get("daemonActive") is not True or nix.get("ordinaryUsers") != 2
            or any(nix.get(field) is not True for field in
                   ("nativeNixMount", "rootReadOnly", "privateNixMount"))
            or not isinstance(nix.get("witness"), str)
            or not re.fullmatch(r"/nix/store/[0-9a-z]{32}-witness", nix["witness"])):
        raise ValueError("Missing evidence for the requested embedded Nix provider")
    if receipts and nix["witness"] != receipts["begin"]["nix"]["witness"]:
        raise ValueError("The Nix witness changed across an OS boot")


def desktop_arguments(command, revision):
    # The installation, firmware ceremonies and lifecycle trials
    # stay disconnected. Only a separate boot can download desktop packages.
    if command.count("-nic") != 1 or command[command.index("-nic") + 1] != "none":
        raise ValueError("Expected an isolated stock VM before desktop activation")
    result = command.copy()
    result[result.index("-nic") + 1] = "user,model=virtio-net-pci,ipv6=off"
    # Test the same offline app installs as a physical pilot, without
    # adding the test programs to the ISO or the lifecycle boots.
    extras = {"finite-foundation-revision": revision, "finite-home-store": HOME_STORE.read_text()}
    for name in ("gnome-flatpak.sh", "gnome-flatpak-frame.py", "gnome-homebrew.sh"):
        source = APP_PROBES / name
        if source.is_symlink() or not source.is_file() or not 0 < source.stat().st_size <= 64 * 1024:
            raise ValueError("Invalid desktop app probe")
        extras[name + ".gz"] = source.read_text()
    result.extend(credentials(
        (HERE / "qualify-iso-home.sh").read_text(),
        "/usr/bin/bash %d/finite-dakota-qa desktop",
        extras,
        stock_installed=True, graphical=True))
    return result


def graphical_install(guest, monitor, console, installer, gnome, password):
    ready = guest.installer_receipt(TARGET_MARKER, timeout=600)
    with console["open_console"](guest, monitor, installer=True) as ui:
        installer["install"](ui, ready)
        # The vendor transfers the seat to GNOME Initial Setup while the
        # disk is migrating. Require the independent observer's proof before
        # sending any account input to the new display.
        setup = guest.installer_receipt(SETUP_MARKER, timeout=600)
        if setup.keys() != {"displayHandover"} or setup["displayHandover"] is not True:
            raise ValueError("Missing evidence for the Dakota graphical handover")
        gnome["initial_setup"](ui, password)
        recovery = private_recovery(guest.installer_receipt())
        installer["restart"](ui)
    # -no-reboot stops the guest at the requested firmware reset.
    guest.shutdown()
    return recovery


def graphical_login(guest, monitor, console, gnome, password):
    # Require the real greeter on both the first installed boot and the
    # connected boot. A successful GIS login on the live ISO proves neither.
    guest.expect(rb"(?m)^FINITE_DAKOTA_BOOT_STAGE gdm-login-ready\r?$", filter_kernel_messages=True, timeout=1050)
    with console["open_console"](guest, monitor) as ui:
        gnome["login"](ui, password)
    guest.expect(rb"(?m)^FINITE_DAKOTA_BOOT_STAGE graphical-session-ready\r?$", filter_kernel_messages=True, timeout=240)


def lifecycle(work, finite):
    """Fork the stopped VM after the verified prior image is staged.

    An internal qcow2 snapshot shares unchanged blocks without adding a
    backing file. Restore matching firmware and TPM state before the
    original rollback and connected desktop trial.
    """
    for phase in PHASES:
        yield phase
        if not finite or phase != "stage":
            continue
        disk = work / "installed.qcow2"
        variables, state = work / "OVMF_VARS.fd", work / "tpm"
        saved = work / "prior-state"
        saved.mkdir()
        shutil.copyfile(variables, saved / variables.name)
        shutil.copytree(state, saved / "tpm")
        run("qemu-img", "snapshot", "-c", "prior", disk, timeout=180)
        yield from FORWARD
        run("qemu-img", "snapshot", "-a", "prior", disk, timeout=180)
        run("qemu-img", "snapshot", "-d", "prior", disk, timeout=180)
        (saved / variables.name).replace(variables)
        state.rename(saved / "spent")
        (saved / "tpm").rename(state)


def forward_guard(stage, base):
    """Authorize the single disposable fork using the already verified stage receipt."""
    return json.dumps({
        "candidate": stage["manifestDigest"], "candidateRoot": stage["rootVerity"],
        "prior": stage["stagedManifestDigest"], "priorRoot": stage["stagedRootVerity"],
        "archive": base["archiveSha256"],
    })


def qualify(args, work):
    if ISO["available_mib"]() < MEMORY_MIB + ISO["RESERVE_MIB"]:
        raise RuntimeError("Host lacks memory for the Dakota ISO plus its reserves")
    pin = json.loads((HERE.parents[1] / "sources/dakota.json").read_text())
    finite = pin["nativeImage"] == FINITE_IMAGE
    if not finite and pin["nativeImage"] != FINITE_IMAGE + "-gnome":
        raise ValueError("Unknown Finite qualification origin")
    base = acceptance_state(args.integrity, pin, "base")
    update = acceptance_state(args.update_integrity, pin, "update")
    image = json.loads(args.iso_integrity.read_text())
    payload_sha256 = payload_digest(image)
    revision = PROOF["foundation_revision"]()
    PROOF["validate_foundation_media"](image, revision)
    iso_sha256 = ISO["file_sha256"](args.iso)
    validate_media(image, base, pin, iso_sha256, ISO["file_sha256"](args.integrity))
    if base["manifestDigest"] == update["manifestDigest"] or base["bootableRootDigest"] == update["bootableRootDigest"]:
        raise ValueError("The update must be a distinct bootc deployment")
    firmware = Path(os.environ["FINITE_VM_FIRMWARE_DIR"])
    variables = work / "OVMF_VARS.fd"
    firmware_mode(firmware / "OVMF_VARS_4M.ms.fd", variables, False)
    disk = work / "installed.qcow2"
    run("qemu-img", "create", "-f", "qcow2", disk, "64G")
    state = work / "tpm"
    state.mkdir()
    mok = runpy.run_path(str(HERE / "dakota-mok-console.py"))
    native = runpy.run_path(str(NATIVE / "qualify-production.py"))

    def qemu(product, serial):
        command = ISO["qemu_arguments"](firmware, variables, disk, TARGET)
        command[command.index("-m") + 1] = str(MEMORY_MIB)
        command[-1] += ",bootindex=2"
        return [*command, "-smbios", f"type=1,product={product},serial={serial}"]

    console = runpy.run_path(str(HERE / "graphical-console.py"))
    installer = runpy.run_path(str(HERE / "graphical-install.py"))
    gnome = runpy.run_path(str(HERE / "gnome-setup.py"))
    # Per-run, memory-only input for this disposable GNOME user. Never put
    # it on the command line, serial port, artifact or runner log.
    password = secrets.token_hex(12)

    def install():
        with tpm(state) as device, (work / "install.log").open("xb") as log:
            command = qemu("Finite Dakota ISO Installer", "finite-dakota-iso-install")
            command.extend(ISO["install_media"](args.iso))
            monitor = work / "install.sock"
            command.extend(["-qmp", f"unix:{monitor},server=on,wait=off", *console["devices"]()])
            command.extend(credentials(INSTALL_GUEST.read_text(),
                                       f"/usr/bin/python3 %d/finite-dakota-qa {args.provider} {payload_sha256} "
                                       + image["foundationArchiveSha256"], graphical=True))
            print("Starting the first Dakota installer VM", flush=True)
            with InstallerGuest([*command, *device], log, 3600) as guest:
                check_installed_media(guest, monitor, native["qmp_command"], "install", firmware, work,
                                      separate_kit=False, installer_iso=args.iso)
                return graphical_install(guest, monitor, console, installer, gnome, password)

    recovery, update_media = install_with_update(install, args.update, args.update_integrity, work)
    graphical = dict(installer=True, displayHandover=True, initialSetup=True, liveAccount=True, recoveryPage=True)

    print("Starting Dakota MokManager enrollment", flush=True)
    monitor = work / "mok.sock"
    print("Dakota MokManager firmware before VM: " + mok["firmware_state"](variables, ISO["MOK_GUID"]),
          flush=True)
    enrollment_completed = False
    try:
        with timing("enrollment"), tpm(state) as device, (work / "mok.log").open("xb") as log:
            command = qemu("Finite Dakota Qualification", "finite-dakota-iso-enroll")
            command.extend(["-qmp", f"unix:{monitor},server=on,wait=off"])
            with DakotaGuest([*command, *device], log, 300) as guest:
                # MokManager persists the enrollment and requests a reset.
                # -no-reboot stops the VM so enforcement can be enabled first.
                mok["enroll"](guest, monitor, work)
                guest.shutdown()
        enrollment_completed = True
    finally:
        if not enrollment_completed:
            print("Dakota MokManager firmware after failed VM: "
                  + mok["firmware_state"](variables, ISO["MOK_GUID"]), flush=True)
    firmware_mode(variables, variables, True)

    # Keep per-boot logs and sockets separate from the shared TPM state.
    boots = work / "boots"
    boots.mkdir()
    receipts = {}
    for phase in lifecycle(work, finite):
        if phase == "forward-stage":
            # Reuse the read-only disk slot. The original update archive has
            # already been staged and is never needed by either rollback.
            (work / "update.raw").unlink()
            update_media = media(args.update.with_name("base.oci.tar"), args.integrity, work)
        print(f"Starting Dakota installed boot phase {phase}", flush=True)
        phase_work = boots / phase
        phase_work.mkdir()
        command = qemu("Finite Dakota Qualification", f"finite-dakota-iso-{phase}")
        extras = {"finite-dakota-observer": (HERE / "qualify-dakota-iso-guest.sh").read_text(),
                  "finite-dakota-home.gz": (HERE / "qualify-iso-home.sh").read_text(),
                  "finite-foundation-revision": revision}
        if phase == "forward-stage":
            extras["finite-forward-fork"] = forward_guard(receipts["stage"], base)
        command.extend(credentials(
            (HERE / "qualify-iso-phase.sh").read_text(),
            f"/usr/bin/bash %d/finite-dakota-qa {phase} {args.provider} {pin['nativeImage']}",
            extras, stock_installed=True, graphical=phase == "begin",
        ))
        if phase == "begin":
            command.extend(console["devices"]())
        monitor = boots / f"{phase}.sock"
        command.extend(installed_devices(phase, monitor, update_media))
        with timing(phase), tpm(state, phase != "recovery") as device, (phase_work / "serial.log").open("xb") as log:
            timeout = {"stage": 2200, "forward-stage": 2200, "begin": 1800}.get(phase, 600)
            with InstalledGuest([*command, *device], log, timeout, phase) as guest:
                check_installed_media(guest, monitor, native["qmp_command"], phase, firmware, work, separate_kit=False)
                if phase == "begin":
                    graphical_login(guest, monitor, console, gnome, password)
                    graphical["firstBootLogin"] = True
                if phase == "recovery":
                    native["unlock"](guest, monitor, phase_work / "unlock.ppm", recovery)
                observed = guest.installed_receipt(monitor, mok, native)
                validate(observed, update if phase in PROOF["PRIOR_PHASES"] else base)
                if (observed.get("phase") != phase
                        or observed.get("tpmPresent") is not (phase != "recovery")
                        or observed.get("tpmTokenVerified") is not (phase != "recovery")):
                    raise ValueError("Unexpected installed Dakota boot phase or TPM evidence")
                validate_nix(observed.get("nix"), args.provider, payload_sha256, receipts)
                PROOF["validate_foundation"](observed["nix"].get("foundation"), revision, False, phase)
                PROOF["validate_transition"](observed, phase, base, update)
                if receipts and (observed.get("luksUUID") != receipts["begin"]["luksUUID"]
                                 or observed.get("espPartUUID") != receipts["begin"]["espPartUUID"]):
                    raise ValueError("Dakota boot or update changed the installed disk identity")
                receipts[phase] = observed
                guest.shutdown()
    if len({receipt["bootID"] for receipt in receipts.values()}) != len(receipts):
        raise ValueError("Dakota ISO qualification requires a fresh boot for every phase")
    print("Starting a fresh connected boot for the installed Foundation user service", flush=True)
    command = desktop_arguments(qemu("Finite Dakota Qualification", "finite-dakota-iso-desktop"), revision)
    command.extend(console["devices"]())
    monitor = boots / "desktop.sock"
    command.extend(installed_devices("desktop", monitor, update_media))
    with timing("desktop"), tpm(state) as device, (boots / "desktop.log").open("xb") as log:
        with InstalledGuest([*command, *device], log, 4200, "desktop") as guest:
            check_installed_media(guest, monitor, native["qmp_command"], "desktop", firmware, work, separate_kit=False)
            graphical_login(guest, monitor, console, gnome, password)
            graphical["gdmLogin"] = True
            closure = home_closure(guest)
            desktop = guest.record("FINITE_DAKOTA_DESKTOP")
            graphical["waylandSession"] = True
            if desktop.keys() != {"bootID", "provider", "foundation"}:
                raise ValueError("Unexpected desktop receipt")
            guest.shutdown()
    if ISO["file_sha256"](args.iso) != iso_sha256:
        raise ValueError("Dakota ISO changed during qualification")
    schema = PROOF["FORWARD_SCHEMA"] if finite else PROOF["STOCK_SCHEMA"]
    result = {"schema": schema, "isoSha256": iso_sha256, "bootTests": receipts, "graphical": graphical,
              "desktop": {**desktop, "isoSha256": iso_sha256},
              "updateTransport": "verified-local-oci-archive"}
    PROOF["validate_stock"](result, args.provider, iso_sha256, payload_sha256, revision, schema=schema)
    if args.home_closure:
        with args.home_closure.open("x") as stream:
            json.dump(closure, stream)
            stream.write("\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("iso", "iso-integrity", "integrity", "update", "update-integrity", "scratch", "output"):
        parser.add_argument(f"--{flag}", required=True, type=Path)
    parser.add_argument("--home-closure", type=Path, help="Separate inventory of the activated VM generation")
    parser.add_argument("--provider", choices=("determinate", "community"), default="determinate")
    args = parser.parse_args()
    for name in ("iso", "iso_integrity", "integrity", "update", "update_integrity", "scratch"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise RuntimeError("Dakota ISO qualification requires accessible KVM")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="dakota-iso-test-", dir=args.scratch) as directory:
        result = qualify(args, Path(directory))
    with args.output.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
