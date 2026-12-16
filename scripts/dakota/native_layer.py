"""Derive both Type #1 bootc deployments from their verified Dakota archives.

The candidate is a new OCI manifest, never a vendor-signed manifest. Keep the
original vendor config and manifest in this build archive so verification can
reconstruct the addition from the pinned source without a registry lookup.
"""
import argparse
from contextlib import closing
import gzip
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import vendor_oci as oci
from native_oci import CONFIG, LAYER, blob_name, descriptor

MOUNT = ROOT / "experiments/dakota-foundation/native/nix.mount"
SYSTEM = "usr/lib/systemd/system"
PROJECT = "https://github.com/closure-labs/finite"


def mount_layer():
    """Add three root-owned paths. Keep the vendor parent directory metadata."""
    if MOUNT.is_symlink() or not MOUNT.is_file():
        raise ValueError("Expected the reviewed native nix.mount unit")
    data = MOUNT.read_bytes()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        directory = tarfile.TarInfo("nix")
        directory.type, directory.mode = tarfile.DIRTYPE, 0o755
        tar.addfile(directory)
        unit = tarfile.TarInfo(f"{SYSTEM}/nix.mount")
        unit.size, unit.mode = len(data), 0o644
        tar.addfile(unit, io.BytesIO(data))
        link = tarfile.TarInfo(f"{SYSTEM}/local-fs.target.wants/nix.mount")
        link.type, link.mode, link.linkname = tarfile.SYMTYPE, 0o777, "../nix.mount"
        tar.addfile(link)
    return buf.getvalue()


def derive(manifest, config, source_digest):
    """Construct only the new bytes from already authenticated inputs."""
    raw = mount_layer()
    # Registry transports can otherwise recompress and reidentify this layer.
    # A stored DEFLATE block avoids implementation-dependent compression.
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, filename="", mode="wb", mtime=0, compresslevel=0) as gz:
        gz.write(raw)
    layer = buf.getvalue()
    layer_desc = descriptor(layer, LAYER + "+gzip")
    rootfs = {**config["rootfs"], "diff_ids": [*config["rootfs"]["diff_ids"], descriptor(raw, LAYER)["digest"]]}
    history = [*config.get("history", []), {"created_by": "Finite Dakota native Nix mount"}]
    labels = {**config["config"]["Labels"], "org.opencontainers.image.source": PROJECT}
    config_data = oci.encoded({**config, "rootfs": rootfs, "history": history,
                               "config": {**config["config"], "Labels": labels}})
    config_desc = descriptor(config_data, CONFIG)
    annotations = {**manifest.get("annotations", {}),
                   "org.opencontainers.image.base.digest": source_digest,
                   "org.opencontainers.image.base.name": "ghcr.io/projectbluefin/dakota@" + source_digest,
                   "org.opencontainers.image.source": PROJECT,
                   "io.closure-labs.finite.base.source": config["config"]["Labels"]["org.opencontainers.image.source"]}
    manifest_data = oci.encoded({
        **manifest, "mediaType": oci.MANIFEST, "config": config_desc, "annotations": annotations,
        "layers": [*manifest["layers"], layer_desc],
    })
    candidate = descriptor(manifest_data, oci.MANIFEST)
    candidate["annotations"] = {"org.opencontainers.image.ref.name": "candidate"}
    return candidate["digest"], {
        "oci-layout": oci.encoded({"imageLayoutVersion": "1.0.0"}),
        "index.json": oci.encoded({"schemaVersion": 2, "manifests": [candidate]}),
        blob_name(config_desc): config_data,
        blob_name(candidate): manifest_data,
        blob_name(layer_desc): layer,
    }


def source_and_delta(image, pin, variant, *, derived):
    """Check immutable source identity, then enforce the independent result pin."""
    if variant not in ("base", "update") or pin.get("schema") != 1:
        raise ValueError("Expected a Dakota base or update pin")
    selected = pin if variant == "base" else pin["update"]
    source = {"mediaType": oci.MANIFEST, "digest": selected["digest"]}
    if image.index["manifests"][0]["digest"] != selected["nativeDigest" if derived else "digest"]:
        raise ValueError("Archive manifest differs from the reviewed pin")
    name = blob_name(source)
    if name not in image.members:
        raise ValueError("Missing vendor manifest")
    source["size"] = image.members[name].size
    vendor = image.read_descriptor(source)
    config = image.read_descriptor(vendor["config"])
    labels = config.get("config", {}).get("Labels", {})
    if (vendor.get("schemaVersion") != 2 or vendor.get("mediaType") != oci.MANIFEST
            or vendor["config"]["mediaType"] != CONFIG or config["rootfs"]["type"] != "layers"
            or len(config["rootfs"]["diff_ids"]) != len(vendor["layers"])
            or config.get("os") != "linux" or config.get("architecture") != "amd64"
            or labels.get("containers.bootc") != "1"
            or labels.get("org.opencontainers.image.source") != pin["repository"]
            or labels.get("org.opencontainers.image.revision") != selected["revision"]):
        raise ValueError("Expected the pinned bootable Dakota source")
    digest, added = derive(vendor, config, source["digest"])
    if digest != selected["nativeDigest"] or digest == source["digest"]:
        raise ValueError("Native mount derivation differs from the reviewed pin")

    blobs = {blob_name(d): d for d in [source, vendor["config"], *vendor["layers"]]}
    expected = set(added) if derived else {"index.json", "oci-layout"}
    if blobs.keys() & added.keys() or image.members.keys() != blobs.keys() | expected:
        raise ValueError("Missing, unexpected or colliding OCI blobs")
    return digest, blobs, added


def add(tar, name, size, stream):
    member = tarfile.TarInfo(name)
    member.size, member.mode = size, 0o644
    tar.addfile(member, stream)


def check_blobs(image, blobs, output=None):
    """Stream the full source once. Reconstruct outer headers, never layer bytes."""
    for name, desc in sorted(blobs.items()):
        member = image.members[name]
        if member.size != desc["size"]:
            raise ValueError("Vendor OCI descriptor size differs")
        with image.archive.extractfile(member) as stream:
            reader = oci.DigestReader(stream)
            if output is None:
                while reader.read(1024**2):
                    pass
            else:
                add(output, name, member.size, reader)
            if reader.digest.hexdigest() != desc["digest"][7:]:
                raise ValueError("Vendor OCI blob differs from the pinned digest")


def verify(archive, pin, variant):
    """Recompute the native manifest and require exact blobs and no extras."""
    with closing(oci.Image(archive)) as image:
        digest, blobs, added = source_and_delta(image, pin, variant, derived=True)
        for name, data in added.items():
            member = image.members[name]
            if member.size != len(data) or image.archive.extractfile(member).read() != data:
                raise ValueError("Unexpected native mount layer or OCI metadata")
        check_blobs(image, blobs)
    return digest


def build(archive, output, pin, variant):
    output = Path(output)
    if os.path.lexists(output):
        raise ValueError("Refusing to replace an existing archive")
    with closing(oci.Image(archive)) as image:
        digest, blobs, added = source_and_delta(image, pin, variant, derived=False)
        with tempfile.TemporaryDirectory(prefix="finite-native-", dir=output.parent) as work:
            staged = Path(work) / "native.oci.tar"
            with tarfile.open(staged, "w", format=tarfile.PAX_FORMAT) as tar:
                check_blobs(image, blobs, tar)
                for name, data in sorted(added.items()):
                    add(tar, name, len(data), io.BytesIO(data))
            os.link(staged, output)
    return digest


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", required=True, choices=("base", "update"))
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    pins = json.loads((ROOT / "sources/dakota.json").read_bytes())
    print(build(args.archive, args.output, pins, args.variant))
