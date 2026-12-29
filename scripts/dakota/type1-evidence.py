#!/usr/bin/env python3
"""Verify the Dakota boot artifacts and import the final Type #1 OCI archive."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import vendor_oci as oci
import native_oci
import host_importer
import native_layer
import branding
import verified_importer
import dakota_apparmor


def check_fwupd_shim(rootfs):
    # Resolve the link against the unpacked vendor files before building the ISO.
    shim = rootfs / "usr/lib/dakota/secure-boot/shimx64.efi"
    link = rootfs / "usr/libexec/fwupd/efi/shimx64.efi.signed"
    if (not shim.is_file() or shim.resolve() != shim or not shim.stat().st_size
            or not link.is_symlink() or link.readlink().is_absolute() or link.resolve() != shim):
        raise ValueError("The fwupd shim must link to the image's Dakota shim")


def boot_inputs(rootfs):
    kernels = list((rootfs / "usr/lib/modules").glob("*/vmlinuz"))
    if len(kernels) != 1 or list((rootfs / "boot/EFI/Linux").glob("*.efi")):
        raise ValueError("Expected one Dakota Type #1 kernel and no UKI")
    kernel = kernels[0]
    paths = (
        kernel,
        kernel.with_name("initramfs.img"),
        rootfs / "usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed",
        rootfs / "usr/libexec/fwupd/efi/fwupdx64.efi.signed",
        rootfs / "usr/lib/dakota/secure-boot/dakota-secure-boot.der",
    )
    for path in paths:
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Dakota boot input must be a contained regular file: {path}")
    return paths


def keep_camera_root(rootfs, scratch):
    # The root must stay in private scratch, outside both the kit and the
    # checkpoint. Rename on the same filesystem without copying the image.
    destination = scratch / "camera-root"
    if (not rootfs.is_dir() or rootfs.resolve() != rootfs or not rootfs.is_relative_to(scratch)
            or os.path.lexists(destination)):
        raise ValueError("Expected a contained camera root and a fresh destination")
    rootfs.rename(destination)


def unpack_after_import(work, variant):
    """Only the completed OCI layout feeds unpack. The import repo is disposable."""
    rootfs = work / "bundle/rootfs"
    rootfs.parent.mkdir(mode=0o700)

    def discard_repo():
        started = time.monotonic()
        shutil.rmtree(work / "repo")
        print(f"Finite Type 1 timing {variant}-repo-cleanup {time.monotonic() - started:.3f}s", flush=True)

    def unpack():
        started = time.monotonic()
        subprocess.run(["umoci", "raw", "unpack", "--rootless", "--image", f"{work / 'oci'}:candidate",
                        rootfs], check=True)
        print(f"Finite Type 1 timing {variant}-unpack {time.monotonic() - started:.3f}s", flush=True)

    if native_oci.can_overlap(work):
        with ThreadPoolExecutor(max_workers=1) as pool:
            cleanup = pool.submit(discard_repo)
            try:
                unpack()
            finally:
                cleanup.result()
    else:
        discard_repo()
        unpack()
    return rootfs


def verify(archive, receipt, certificate, scratch, variant, *, retain_camera_root=False):
    if retain_camera_root and variant != "base":
        raise ValueError("Only the verified base can supply the camera root")
    pin = json.loads((ROOT / "sources/dakota.json").read_text())
    selected = pin if variant == "base" else pin["update"]
    archive_hash = oci.sha256(archive)
    with tempfile.TemporaryDirectory(prefix="finite-dakota-type1-", dir=scratch) as temporary:
        work = Path(temporary)
        # Reconstruct the native extension and stream the verified vendor
        # blobs into the import layout in the same pass.
        started = time.monotonic()
        manifest = native_layer.verify(archive, pin, variant, layout=work / "oci")
        print(f"Finite Type 1 timing {variant}-verify-layout {time.monotonic() - started:.3f}s", flush=True)
        layout = f"oci:{work / 'oci'}:candidate"
        bootc, importer_hash, importer_version = host_importer.checked_bootc()
        cfs = [bootc, "internals", "cfs", "--", "--repo", work / "repo"]
        subprocess.run([*cfs, "init", "--insecure"], check=True)
        subprocess.run([*cfs, "oci", "pull", "--bootable", layout, "candidate"], check=True)
        digest = subprocess.check_output([*cfs, "oci", "compute-id", "--bootable", "candidate"],
                                         text=True).strip()
        if not re.fullmatch(r"[0-9a-f]{128}", digest):
            raise ValueError("Unexpected Dakota bootable-root digest")
        rootfs = unpack_after_import(work, variant)
        kernel, initrd, loader, fwupd, der = boot_inputs(rootfs)
        check_fwupd_shim(rootfs)
        branding.check_root(rootfs, selected)
        if dakota_apparmor.needs_profiles(selected["osVersion"]):
            dakota_apparmor.check_root(rootfs)
        if oci.sha256(initrd) != selected["nativeInitrdSha256"]:
            raise ValueError("Type 1 initramfs differs from the pinned Finite image")
        mountpoint = rootfs / "nix"
        unit = rootfs / "usr/lib/systemd/system/nix.mount"
        link = unit.parent / "local-fs.target.wants/nix.mount"
        if (not mountpoint.is_dir() or mountpoint.is_symlink() or any(mountpoint.iterdir())
                or unit.resolve() != unit or unit.read_bytes() != (ROOT / "experiments/dakota-foundation/native/nix.mount").read_bytes()
                or not link.is_symlink() or link.readlink() != Path("../nix.mount")):
            raise ValueError("Native Nix mount differs from the reviewed image")
        cert_hash = oci.sha256(der)
        if cert_hash != pin["bootCertificateDerSha256"]:
            raise ValueError("Embedded Dakota certificate differs from the reviewed pin")
        pem = subprocess.check_output(["openssl", "x509", "-in", der, "-inform", "DER", "-outform", "PEM"])
        verification_certificate = work / "dakota.pem"
        verification_certificate.write_bytes(pem)
        subprocess.run(["openssl", "x509", "-in", verification_certificate, "-checkend", "0", "-noout"],
                       check=True)
        for executable in (kernel, loader, fwupd):
            subprocess.run(["sbverify", "--cert", verification_certificate, executable], check=True)
        # Only the new base uses this lock. The offline predecessor can have a
        # different importer. Its signed manifest and boot files are checked above.
        if variant == "base":
            lock = json.loads((ROOT / "sources/dakota-uki-verifier.json").read_bytes())
            verified_importer.check_root(rootfs, pin, lock)
        files = {str(path.relative_to(rootfs)): oci.sha256(path) for path in (kernel, initrd, loader)}
        if oci.sha256(archive) != archive_hash or oci.sha256(bootc) != importer_hash:
            raise ValueError("Dakota archive or importer changed during verification")
        if retain_camera_root:
            keep_camera_root(rootfs, scratch)

    with certificate.open("xb") as stream:
        stream.write(pem)
    with receipt.open("xb") as stream:
        stream.write(oci.encoded({
            "schema": 1,
            "variant": variant,
            "bootType": "Bls",
            "image": pin["nativeImage"],
            "vendorManifestDigest": selected["digest"],
            "release": selected["release"],
            "sourceRevision": selected["revision"],
            "workflowRevision": selected.get("workflowRevision", selected["revision"]),
            "archiveSha256": archive_hash,
            "manifestDigest": manifest,
            "bootableRootDigest": digest,
            "certificateDerSha256": cert_hash,
            "importerBinarySha256": importer_hash,
            "importerVersion": importer_version,
            "bootFiles": files,
        }))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=("base", "update"), required=True)
    parser.add_argument("--retain-camera-root", action="store_true")
    for flag in ("archive", "receipt", "certificate", "scratch"):
        parser.add_argument(f"--{flag}", required=True, type=Path)
    args = parser.parse_args()
    verify(args.archive, args.receipt, args.certificate, args.scratch, args.variant,
           retain_camera_root=args.retain_camera_root)
