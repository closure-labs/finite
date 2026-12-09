#!/usr/bin/env python3
"""Install and boot a sealed Dakota validation image twice on the hosted runner."""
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


def base_settings(memory=3072):
    return ["-enable-kvm", "-machine", "q35,smm=on", "-cpu", "host", "-smp", "2", "-m", str(memory),
            "-display", "none", "-serial", "stdio", "-monitor", "none", "-no-reboot"]


def drive(path, *, fmt="raw", readonly=False):
    if "," in str(path):
        raise ValueError("VM disk paths must not contain commas")
    value = f"file={path},format={fmt},if=virtio"
    return ["-drive", value + (",readonly=on" if readonly else "")]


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
    if (not isinstance(observed, dict) or observed.get("graphicalSession") != "not-assessed"
            or any(observed.get(key) != val for key, val in expected.items())):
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


def qualify(args):
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise RuntimeError("Hosted Dakota qualification requires accessible KVM")
    state, evidence = args.state.resolve(), args.evidence.resolve()
    if state == evidence or evidence.is_relative_to(state) or state.is_relative_to(evidence):
        raise ValueError("VM scratch and uploaded evidence directories must be independent")
    archive, key, certificate = (path.resolve(strict=True) for path in (args.archive, args.key, args.certificate))
    verity = boot_inputs(archive, args.integrity, certificate)
    home = expected_home_metadata(args.home)
    state.mkdir(mode=0o700, parents=True)
    evidence.mkdir(mode=0o700, parents=True)
    sys.path.insert(0, str(NATIVE_INSTALLER))
    iso = runpy.run_path(str(NATIVE_INSTALLER / "qualify-iso.py"))
    firmware = Path(os.environ["FINITE_VM_FIRMWARE_DIR"])
    variables = state / "OVMF_VARS.fd"
    run("virt-fw-vars", "--input", firmware / "OVMF_VARS_4M.ms.fd", "--output", variables,
        "--add-db", "49bc8d48-6a60-4e4d-83e7-2b3b25f6e96a", certificate, "--sb", timeout=30)

    installer, kernel = build_installer(state, key, certificate, args.bootstrap_image)
    payload = state / "payload"
    payload.mkdir()
    staged = payload / "base.oci.tar"
    try:
        os.link(archive, staged)
    except OSError:
        shutil.copyfile(archive, staged)
    source = state / "source.raw"
    iso["prepare_readonly_inputs"](source, payload, staged.stat().st_size)
    run("e2label", source, "FINITEINPUTS", timeout=30)
    staged.unlink()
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

    memory = 4096 if home else 3072
    if iso["available_mib"]() < memory + iso["RESERVE_MIB"]:
        raise RuntimeError(f"Insufficient memory for the {memory} MiB Dakota guest plus the host reserve")
    boot = [*base_settings(memory), "-global", "driver=cfi.pflash01,property=secure,value=on",
            "-drive", f"if=pflash,format=raw,readonly=on,file={firmware / 'OVMF_CODE_4M.secboot.fd'}",
            "-drive", f"if=pflash,format=raw,file={variables}",
            "-smbios", "type=1,product=Finite Dakota Qualification",
            *drive(target)]
    receipts = []
    for name, first in (("first", True), ("reboot", False)):
        network = ["-nic", "user,model=virtio-net-pci" if first else "none"]
        timeout = 9300 if first and home else 2400
        with (evidence / f"{name}-serial.log").open("xb") as log, iso["Guest"](boot + network, log, timeout) as guest:
            facts = guest.record("FINITE_DAKOTA_QUALIFICATION")
            if not valid_receipt(facts, verity, first, home):
                raise RuntimeError(f"Malformed or incomplete Dakota {name} boot evidence")
            guest.expect(rb"FINITE_DAKOTA_QUALIFICATION_COMPLETE")
            guest.shutdown()
            receipts.append(facts)
    if receipts[0]["bootID"] == receipts[1]["bootID"] or receipts[0]["runtime"] != receipts[1]["runtime"]:
        raise RuntimeError("Dakota reboot did not prove persistence on the same runtime")
    if home and receipts[0]["home"] != receipts[1]["home"]:
        raise RuntimeError("Dakota offline reboot did not preserve both initialized homes")
    record = {"schema": 1, "validationOnly": True, "archiveSha256": sha256(archive), "boots": receipts}
    (evidence / "qualification.json").write_text(json.dumps(record, indent=2) + "\n")
    print("Determinate first boot and store persistence qualified in a disposable VM")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("archive", "integrity", "certificate", "key", "state", "evidence"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--bootstrap-image", required=True, metavar="LOCAL_IMAGE")
    parser.add_argument("--home", type=Path, metavar="FOUNDATION_SOURCE_JSON",
                        help="require real minimal and developer initialization and offline persistence")
    qualify(parser.parse_args())
