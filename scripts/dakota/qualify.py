#!/usr/bin/env python3
"""Install and qualify signed Dakota images on a disposable hosted runner."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "scripts/vm-composefs"
NATIVE_INSTALLER = ROOT / "scripts/native-installer"


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(*command, timeout=1800, **options):
    return subprocess.run(command, check=True, timeout=timeout, **options)


def output(*command):
    return subprocess.check_output(command, text=True, timeout=90).strip()


def boot_inputs(archive, integrity, certificate):
    receipt = json.loads(integrity.read_text())
    verity = receipt.get("bootableRootDigest", "")
    certificate_der = run("openssl", "x509", "-in", certificate, "-outform", "DER",
                          stdout=subprocess.PIPE, timeout=30).stdout
    if (receipt.get("strictVerity") is not True or not re.fullmatch(r"[0-9a-f]{128}", verity)
            or sha256(archive) != receipt.get("archiveSha256")
            or hashlib.sha256(certificate_der).hexdigest() != receipt.get("certificateDerSha256")):
        raise ValueError("Sealed archive or disposable certificate differs from its integrity receipt")
    return verity


def make_installer_disk(archive, installer_disk):
    # Budget bootc's temporary import space in the expendable guest root.
    with installer_disk.open("xb") as stream:
        stream.truncate(archive.stat().st_size + 18 * 1024**3)
    run("mkfs.ext4", "-q", "-F", "-m", "0", "-E", "root_owner=0:0,root_perms=0755",
        installer_disk)
    markers = (".dockerenv", "run/.containerenv", "run/systemd/container")
    exclusions = [f"--exclude={prefix}{marker}" for prefix in ("", "./") for marker in markers]
    # Extract the original Docker export directly into the test disk. Keep
    # numeric owners and file capabilities, and omit the container markers.
    mountpoint = Path(tempfile.mkdtemp(dir=installer_disk.parent))
    run("sudo", "-n", "mount", "-t", "ext4", "-o", "loop,nodev,nosuid,noexec",
        "--", installer_disk, mountpoint, timeout=60)
    try:
        run("sudo", "-n", "tar", "--extract", "--file", archive, "--directory", mountpoint,
            "--numeric-owner", "--same-owner", "--same-permissions", "--delay-directory-restore",
            "--xattrs", "--xattrs-include=*", "--acls", "--selinux", "--anchored", *exclusions)
    finally:
        run("sudo", "-n", "umount", "--", mountpoint, timeout=60)
        mountpoint.rmdir()


def build_installer(state, key, certificate, bootstrap_image):
    context = state / "installer-context"
    context.mkdir()
    for name in ("Containerfile", "install.sh", "provision.sh", "finite-vm-install.service", "finite-vm-provision.service"):
        shutil.copyfile(INSTALLER / name, context / name)
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("Docker BuildKit is required on the hosted runner")
    with tempfile.TemporaryDirectory(dir=state) as key_dir:
        ssh_key = Path(key_dir) / "throwaway"
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", ssh_key, timeout=30)
        shutil.copyfile(ssh_key.with_suffix(".pub"), context / "ssh-key.pub")
    # The bootstrap boots directly, bypassing its Secure Boot loader. The
    # same isolated build interface still validates both signing inputs.
    image_tag = f"finite-dakota-bootstrap:{os.getpid()}"
    run(docker, "build", "--pull=false", "--target", "rootfs", "-t", image_tag,
        "--build-arg", f"BASE_IMAGE={bootstrap_image}",
        "--secret", f"id=secureboot_key,src={key}", "--secret", f"id=secureboot_cert,src={certificate}",
        "-f", context / "Containerfile", context)
    container = output(docker, "create", image_tag, "/bin/true")
    archive = state / "installer.tar"
    modules = state / "installer-modules"
    try:
        run(docker, "export", "-o", archive, container)
        run(docker, "cp", f"{container}:/usr/lib/modules", modules)
    finally:
        run(docker, "rm", container, timeout=90)
    run(docker, "image", "rm", image_tag, timeout=90)
    installer_disk = state / "installer.raw"
    make_installer_disk(archive, installer_disk)
    archive.unlink()
    kernels = list(modules.glob("*/vmlinuz"))
    if len(kernels) != 1 or not kernels[0].with_name("initramfs.img").is_file():
        raise RuntimeError("Expected one kernel and initramfs in the disposable installer")
    return installer_disk, kernels[0]


def base_settings(memory=3072, cpus=2):
    return ["-enable-kvm", "-machine", "q35,smm=on", "-cpu", "host", "-smp", str(cpus), "-m", str(memory),
            "-display", "none", "-serial", "stdio", "-monitor", "none", "-no-reboot"]


def drive(path, *, fmt="raw", readonly=False, serial=None):
    if "," in str(path):
        raise ValueError("VM disk paths must not contain commas")
    value = f"file={path},format={fmt},if=virtio"
    return ["-drive", value + (",readonly=on" if readonly else "") + (f",serial={serial}" if serial else "")]


def readonly_media(iso, state, archive, *, name, label, metadata=None):
    payload = state / f"{name}-files"
    payload.mkdir()
    staged = payload / ("update.oci.tar" if metadata else "base.oci.tar")
    try:
        os.link(archive, staged)
    except OSError:
        shutil.copyfile(archive, staged)
    if metadata:
        (payload / "update.json").write_text(json.dumps(metadata) + "\n")
    disk = state / f"{name}.raw"
    iso["prepare_readonly_inputs"](disk, payload, staged.stat().st_size)
    run("e2label", disk, label, timeout=30)
    shutil.rmtree(payload)
    return disk


def expected_home_metadata(path):
    if path is None:
        return None
    source = json.loads(path.read_text())
    if (source.get("schema") != 1 or source.get("compatibility") != 1
            or not re.fullmatch(r"[0-9a-f]{40}", source.get("rev") or "")
            or not re.fullmatch(r"sha256-[A-Za-z0-9+/]{43}=", source.get("narHash") or "")):
        raise ValueError("Preview home qualification needs the immutable Foundation payload identity")
    return {"revision": source["rev"], "narHash": source["narHash"]}


def valid_home_receipt(value, expected):
    if expected is None:
        return "home" not in value
    observed = value.get("home")
    if not isinstance(observed, dict) or any(observed.get(key) != val for key, val in expected.items()):
        return False
    users = observed.get("users")
    profiles = [("minimal", "finite-qa-a"), ("developer", "finite-qa-b")]
    if not isinstance(users, list) or len(users) != len(profiles):
        return False
    return all(isinstance(row, dict) and (row.get("selection"), row.get("account")) == profile
               and row.get("portalConfiguration") is True
               and re.fullmatch(r"/nix/store/[0-9a-z]{32}-[\w.+-]+", row.get("generation") or "")
               and all(re.fullmatch(r"[0-9a-f]{64}", row.get(key) or "")
                       for key in ("profileSha256", "lockSha256", "customizationSha256"))
               for row, profile in zip(users, profiles))


def valid_receipt(value, verity, first, home=None):
    return (value.get("schema") == 1 and value.get("provider") == "determinate"
            and value.get("rootVerity") == verity and value.get("firstBoot") is first
            and value.get("secureBoot") is True and value.get("persistentStore") is True
            and value.get("ordinaryUsers") == 2 and value.get("coldSubstitutions") is first
            and value.get("sandboxBuilds") is first
            and re.fullmatch(r"/nix/store/[0-9a-z]{32}-determinate-nix-[\w.+-]+", value.get("runtime", ""))
            and re.fullmatch(r"[0-9a-f-]{36}", value.get("bootID", ""))
            and valid_home_receipt(value, home))


def valid_gnome(value, home):
    session = value.get("session", {})
    terminal = value.get("terminal", {})
    portals = value.get("portals", {})
    foundation = value.get("foundation", {})
    return (value.get("schema") == 1 and value.get("status") == "pass"
            and session.get("Type") == "wayland" and session.get("Service") == "gdm-autologin"
            and session.get("clientRoundTrip") is True
            and terminal.get("application") == "Ghostty" and terminal.get("executable") == "/usr/bin/ghostty"
            and terminal.get("nix") == "/usr/bin/nix" and terminal.get("daemon") is True
            and terminal.get("waylandWindowBuffer") is True
            and portals.get("fileChooser") == "saved-uri" and portals.get("screenCast") == "pipewire-frame"
            and foundation.get("role") == "minimal" and foundation.get("firstLogin") == "gnome-user-service"
            and foundation.get("selection") == "role-picker"
            and foundation.get("revision") == home["revision"] and foundation.get("narHash") == home["narHash"]
            and foundation.get("generation") == home["users"][0]["generation"])


def validate_transitions(receipts, update_identity):
    baseline, stage, updated, rolled_back = receipts
    base = baseline["rootVerity"]
    update = update_identity["bootableRootDigest"]
    generations = [user["generation"] for user in baseline["home"]["users"]]
    pending, active, restored = (boot.get("lifecycle", {}) for boot in receipts[1:])
    binary_hashes = ("runtimeSha256", "librarySha256", "nixdSha256")
    sha256_pattern = re.compile(r"[0-9a-f]{64}")
    store_path = re.compile(r"/nix/store/[0-9a-z]{32}-[A-Za-z0-9+._?=-]+")
    probes = pending.get("retainedProbePaths", [])
    if len(probes) != 4 or len(set(probes)) != 4 or not all(store_path.fullmatch(path) for path in probes):
        raise RuntimeError("Dakota did not retain both signed cache paths and both sandbox results")
    for boot, facts in zip((stage, updated, rolled_back), (pending, active, restored)):
        if (facts.get("phase") != boot["phase"] or facts.get("bootedRootVerity") != boot["rootVerity"]
                or facts.get("runtime") != boot["runtime"]
                or facts.get("version") != boot["runtime"].rsplit("-", 1)[-1]
                or facts.get("daemonExecutable") != boot["runtime"] + "/bin/nix"
                or not all(sha256_pattern.fullmatch(facts.get(key, "")) for key in binary_hashes)
                or facts.get("retainedGenerations") != generations or facts.get("retainedProbePaths") != probes):
            raise RuntimeError(f"Incomplete active-daemon or store evidence for Dakota {boot['phase']}")
    runtimes = [baseline["runtime"], update_identity["runtimePath"]]
    if (pending.get("stagedRootVerity") != update
            or pending.get("stagedManifestDigest") != update_identity["manifestDigest"]
            or pending.get("retainedRuntimes") != runtimes[:1]
            or active.get("rollbackRootVerity") != base or active.get("rollbackQueued") is not True
            or active.get("retainedRuntimes") != runtimes or active.get("garbageCollected") is not True
            or restored.get("rollbackRootVerity") != update or restored.get("rollbackQueued") is not False
            or restored.get("retainedRuntimes") != runtimes):
        raise RuntimeError("Dakota update, garbage collection, or rollback evidence differs from its signed inputs")
    witness = active.get("upgradeWitness", "")
    if (not store_path.fullmatch(witness) or restored.get("upgradeWitness") != witness
            or any(pending[key] != restored[key] or pending[key] == active[key] for key in binary_hashes)):
        raise RuntimeError("Rolled-back Determinate daemon did not preserve the updated store registration")


def image_manifest(archive):
    digest = output("skopeo", "inspect", "--format", "{{.Digest}}", f"oci-archive:{archive}")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Invalid manifest digest for sealed Dakota archive")
    return digest


def valid_kiri_receipt(value, verity, runtime):
    if (value.get("schema") != 1 or value.get("rootVerity") != verity or value.get("runtime") != runtime
            or value.get("secureBoot") is not True
            or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value.get("bootID", ""))):
        return False
    engines = value.get("engines")
    if not isinstance(engines, dict) or engines.get("schema") != 1 or any(engines.get(key) is not True for key in (
            "disabledByDefault", "kiriOnlyLeavesDockerSocketAbsent", "separateSockets",
            "defaultBridgeNetworks", "serviceStopped")):
        return False
    for name, socket in (("kiri", "/run/kiri/docker.sock"), ("docker", "/run/docker.sock")):
        engine = engines.get(name)
        if (not isinstance(engine, dict) or engine.get("socket") != socket
                or not re.fullmatch(r"[0-9a-f]{64}", engine.get("containerId", ""))):
            return False
    return engines["kiri"]["containerId"] != engines["docker"]["containerId"]


def qualify(args):
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise RuntimeError("Hosted Dakota qualification requires accessible KVM")
    state, evidence = args.state.resolve(), args.evidence.resolve()
    if state == evidence or evidence.is_relative_to(state) or state.is_relative_to(evidence):
        raise ValueError("VM scratch and uploaded evidence directories must be independent")
    archive, key, certificate = (path.resolve(strict=True) for path in (args.archive, args.key, args.certificate))
    verity = boot_inputs(archive, args.integrity, certificate)
    home = expected_home_metadata(args.home)
    extended = args.update_archive is not None
    graphical = args.live_gnome or extended
    if extended:
        update_archive = args.update_archive.resolve(strict=True)
        update_verity = boot_inputs(update_archive, args.update_integrity, certificate)
        runtime_pattern = re.compile(r"/nix/store/[0-9a-z]{32}-determinate-nix-([0-9]+\.[0-9]+\.[0-9]+)")
        versions = [runtime_pattern.fullmatch(path) for path in (args.base_runtime, args.update_runtime)]
        if (not all(versions) or tuple(map(int, versions[0][1].split('.'))) >= tuple(map(int, versions[1][1].split('.')))
                or update_verity == verity):
            raise ValueError("Lifecycle qualification requires a newer Determinate version and a distinct sealed root")
        update_identity = {"archiveSha256": sha256(update_archive), "bootableRootDigest": update_verity,
                           "manifestDigest": image_manifest(update_archive), "runtimePath": args.update_runtime}
    state.mkdir(mode=0o700, parents=True)
    evidence.mkdir(mode=0o700, parents=True)
    sys.path.insert(0, str(NATIVE_INSTALLER))
    iso = runpy.run_path(str(NATIVE_INSTALLER / "qualify-iso.py"))
    firmware = Path(os.environ["FINITE_VM_FIRMWARE_DIR"])
    variables = state / "OVMF_VARS.fd"
    run("virt-fw-vars", "--input", firmware / "OVMF_VARS_4M.ms.fd", "--output", variables,
        "--add-db", "49bc8d48-6a60-4e4d-83e7-2b3b25f6e96a", certificate, "--sb", timeout=30)

    installer, kernel = build_installer(state, key, certificate, args.bootstrap_image)
    source = readonly_media(iso, state, archive, name="source", label="FINITEINPUTS")
    target = state / "target.raw"
    run("qemu-img", "create", "-f", "raw", target, "64G", timeout=30)

    # The installer sees exactly three file-backed disks. Its existing VM
    # guard verifies the SMBIOS product name, karg and exact writable size.
    install = [*base_settings(), "-nic", "none", "-smbios", "type=1,product=Finite Composefs Installer",
               "-kernel", str(kernel), "-initrd", str(kernel.with_name("initramfs.img")),
               "-append", "root=/dev/vda rw console=ttyS0,115200n8 enforcing=0 audit=0 "
               "systemd.mask=selinux-autorelabel.service systemd.unit=multi-user.target finite.vm.install=1",
               *drive(installer), *drive(target), *drive(source, readonly=True)]
    with (evidence / "install-serial.log").open("xb") as log, iso["Guest"](install, log, 2400) as guest:
        guest.expect(rb"FINITE_VM_INSTALL_COMPLETE")
        guest.shutdown()
    installer.unlink()
    source.unlink()

    memory = 6144 if graphical else 4096 if home else 3072
    if iso["available_mib"]() < memory + iso["RESERVE_MIB"]:
        raise RuntimeError(f"Insufficient memory for the {memory} MiB Dakota guest plus the host reserve")
    boot = [*base_settings(memory, 4 if graphical else 2), "-global", "driver=cfi.pflash01,property=secure,value=on",
            "-drive", f"if=pflash,format=raw,readonly=on,file={firmware / 'OVMF_CODE_4M.secboot.fd'}",
            "-drive", f"if=pflash,format=raw,file={variables}",
            *drive(target)]
    receipts = []
    if args.kiri:
        phases = ("baseline",)
    elif extended:
        phases = ("baseline", "stage", "updated", "rolled-back")
    else:
        phases = ("baseline" if graphical else "first", "reboot")
    for index, name in enumerate(phases):
        first = index == 0
        graphics = ["-vga", "none", "-device", "virtio-vga"] if graphical and first else []
        smbios = ["-smbios", "type=1,product=Finite Dakota Qualification"
                  + (f",serial=finite-dakota-{name}" if graphical or args.kiri else "")]
        media = []
        if name == "stage":
            disk = readonly_media(iso, state, update_archive, name="update", label="FINITEUPDATE",
                                  metadata=update_identity)
            media = drive(disk, readonly=True, serial="FINITEUPDATE")
        network = ["-nic", "user,model=virtio-net-pci" if first and not args.kiri else "none"]
        timeout = 9300 if first and home else 2400
        print(f"Dakota VM boot {name}", flush=True)
        with (evidence / f"{name}-serial.log").open("xb") as log, \
                iso["Guest"](boot + smbios + graphics + media + network, log, timeout) as guest:
            if args.kiri:
                facts = guest.record("FINITE_DAKOTA_KIRI")
                if not valid_kiri_receipt(facts, verity, args.base_runtime):
                    raise RuntimeError("Malformed or incomplete Dakota Kiri coexistence evidence")
                (evidence / "kiri.json").write_text(json.dumps(facts, indent=2) + "\n")
                guest.expect(rb"FINITE_DAKOTA_QUALIFICATION_COMPLETE")
                guest.shutdown()
                print("Qualified Kiri and Docker coexistence on the signed Dakota desktop image")
                return
            facts = guest.record("FINITE_DAKOTA_QUALIFICATION")
            expected_verity = update_verity if name == "updated" else verity
            if not valid_receipt(facts, expected_verity, first, home):
                raise RuntimeError(f"Malformed or incomplete Dakota {name} boot evidence")
            if graphical:
                expected_runtime = args.update_runtime if name == "updated" else args.base_runtime
                if facts.get("phase") != name or facts["runtime"] != expected_runtime:
                    raise RuntimeError(f"Dakota {name} boot did not select its exact runtime and phase")
                if first and not valid_gnome(facts.get("gnome", {}), facts["home"]):
                    raise RuntimeError("Dakota baseline did not prove the live GNOME session")
            guest.expect(rb"FINITE_DAKOTA_QUALIFICATION_COMPLETE")
            guest.shutdown()
            receipts.append(facts)
        if media:
            disk.unlink()
        print(f"Verified Dakota VM boot {name}", flush=True)
    if len({receipt["bootID"] for receipt in receipts}) != len(phases):
        raise RuntimeError("Dakota did not return distinct boot identities")
    if home and any(receipt["home"] != receipts[0]["home"] for receipt in receipts[1:]):
        raise RuntimeError("Dakota did not preserve both initialized homes")
    record = {"schema": 1, "validationOnly": True, "archiveSha256": sha256(archive), "boots": receipts}
    if extended:
        validate_transitions(receipts, update_identity)
        record["update"] = update_identity
    elif receipts[0]["runtime"] != receipts[1]["runtime"]:
        raise RuntimeError("Dakota did not reboot with the same runtime")
    (evidence / "qualification.json").write_text(json.dumps(record, indent=2) + "\n")
    if extended:
        print("Qualified the live GNOME session and Determinate update and rollback")
    elif graphical:
        print("Qualified live GNOME and the direct Determinate install with an offline reboot")
    else:
        print("Determinate first boot and store persistence qualified in a disposable VM")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("archive", "integrity", "certificate", "key", "state", "evidence"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--bootstrap-image", required=True, metavar="LOCAL_IMAGE")
    parser.add_argument("--home", type=Path, metavar="FOUNDATION_SOURCE_JSON",
                        help="require real minimal and developer initialization and offline persistence")
    parser.add_argument("--live-gnome", action="store_true", help="require a live GNOME session on first boot")
    parser.add_argument("--kiri", action="store_true", help="qualify Kiri and Docker on the first signed boot only")
    parser.add_argument("--update-archive", type=Path, help="exercise live GNOME and the sealed upgrade and rollback")
    parser.add_argument("--update-integrity", type=Path)
    parser.add_argument("--base-runtime")
    parser.add_argument("--update-runtime")
    args = parser.parse_args()
    if args.update_archive and not all((args.update_integrity, args.base_runtime, args.update_runtime, args.home)):
        parser.error("An extended preview requires both runtime paths, the update integrity receipt, and Foundation")
    if args.live_gnome and not all((args.base_runtime, args.home)):
        parser.error("Live GNOME qualification requires an expected runtime and Foundation pin")
    if args.kiri and (args.live_gnome or args.home or args.update_archive or not args.base_runtime):
        parser.error("Kiri qualification needs the exact runtime and runs independently of home and upgrades")
    qualify(args)
