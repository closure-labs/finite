#!/usr/bin/env python3
"""Verify the Dakota boot artifacts and import the final Type #1 OCI archive."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import vendor_oci as oci


def boot_inputs(rootfs):
    kernels = list((rootfs / "usr/lib/modules").glob("*/vmlinuz"))
    if len(kernels) != 1 or list((rootfs / "boot/EFI/Linux").glob("*.efi")):
        raise ValueError("Expected one Dakota Type #1 kernel and no UKI")
    kernel = kernels[0]
    paths = (
        kernel,
        kernel.with_name("initramfs.img"),
        rootfs / "usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed",
        rootfs / "usr/lib/dakota/secure-boot/dakota-secure-boot.der",
    )
    for path in paths:
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Dakota boot input must be a contained regular file: {path}")
    return paths


def archive_manifest(archive, pin, variant):
    selected = pin if variant == "base" else pin["update"]
    image = oci.Image(archive)
    try:
        labels = image.config.get("config", {}).get("Labels", {})
        manifest = image.index["manifests"][0]["digest"]
        if (pin["schema"] != 1 or manifest != selected["digest"]
                or image.config.get("os") != "linux" or image.config.get("architecture") != "amd64"
                or labels.get("containers.bootc") != "1"
                or labels.get("org.opencontainers.image.source") != pin["repository"]
                or labels.get("org.opencontainers.image.revision") != selected["revision"]):
            raise ValueError(f"OCI image differs from the exact reviewed Dakota {variant}")
        return manifest
    finally:
        image.close()


def verify(archive, receipt, certificate, scratch, variant):
    pin = json.loads((ROOT / "sources/dakota.json").read_text())
    selected = pin if variant == "base" else pin["update"]
    archive_hash = oci.sha256(archive)
    manifest = archive_manifest(archive, pin, variant)
    bootc = Path(shutil.which("bootc") or "/missing-bootc").resolve(strict=True)
    importer_hash = oci.sha256(bootc)
    with tempfile.TemporaryDirectory(prefix="finite-dakota-type1-", dir=scratch) as temporary:
        work = Path(temporary)
        layout = oci.extract_layout(archive, work / "oci")
        cfs = [bootc, "internals", "cfs", "--", "--repo", work / "repo"]
        subprocess.run([*cfs, "init", "--insecure"], check=True)
        subprocess.run([*cfs, "oci", "pull", "--bootable", layout, "candidate"], check=True)
        digest = subprocess.check_output([*cfs, "oci", "compute-id", "--bootable", "candidate"],
                                         text=True).strip()
        if not re.fullmatch(r"[0-9a-f]{128}", digest):
            raise ValueError("Unexpected Dakota bootable-root digest")
        shutil.rmtree(work / "repo")

        subprocess.run(["umoci", "unpack", "--rootless", "--image", f"{work / 'oci'}:candidate",
                        work / "bundle"], check=True)
        rootfs = work / "bundle/rootfs"
        kernel, initrd, loader, der = boot_inputs(rootfs)
        cert_hash = oci.sha256(der)
        if cert_hash != pin["bootCertificateDerSha256"]:
            raise ValueError("Embedded Dakota certificate differs from the reviewed pin")
        pem = subprocess.check_output(["openssl", "x509", "-in", der, "-inform", "DER", "-outform", "PEM"])
        verification_certificate = work / "dakota.pem"
        verification_certificate.write_bytes(pem)
        subprocess.run(["openssl", "x509", "-in", verification_certificate, "-checkend", "0", "-noout"],
                       check=True)
        for executable in (kernel, loader):
            subprocess.run(["sbverify", "--cert", verification_certificate, executable], check=True)
        files = {str(path.relative_to(rootfs)): oci.sha256(path) for path in (kernel, initrd, loader)}
    if oci.sha256(archive) != archive_hash or oci.sha256(bootc) != importer_hash:
        raise ValueError("Dakota archive or importer changed during verification")

    with certificate.open("xb") as stream:
        stream.write(pem)
    with receipt.open("xb") as stream:
        stream.write(oci.encoded({
            "schema": 1,
            "variant": variant,
            "bootType": "Bls",
            "image": pin["image"],
            "release": selected["release"],
            "sourceRevision": selected["revision"],
            "workflowRevision": selected.get("workflowRevision", selected["revision"]),
            "archiveSha256": archive_hash,
            "manifestDigest": manifest,
            "bootableRootDigest": digest,
            "certificateDerSha256": cert_hash,
            "importerBinarySha256": importer_hash,
            "importerVersion": subprocess.check_output([bootc, "--version"], text=True).strip(),
            "bootFiles": files,
        }))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=("base", "update"), required=True)
    for flag in ("archive", "receipt", "certificate", "scratch"):
        parser.add_argument(f"--{flag}", required=True, type=Path)
    args = parser.parse_args()
    verify(args.archive, args.receipt, args.certificate, args.scratch, args.variant)
