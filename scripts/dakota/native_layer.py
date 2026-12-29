"""Derive both Type #1 bootc deployments from their verified Dakota archives.

The candidate is a new OCI manifest, never a vendor-signed manifest. Keep the
original vendor config and manifest in this build archive so verification can
reconstruct the addition from the pinned source without a registry lookup.
"""
import argparse
import binascii
from contextlib import ExitStack, closing
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import struct
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import branding
import dakota_apparmor
import vendor_oci as oci
from dakota_uki import check_apparmor
from native_oci import CONFIG, LAYER, blob_name, descriptor

MOUNT = ROOT / "experiments/dakota-foundation/native/nix.mount"
SYSTEM = "usr/lib/systemd/system"
APPARMOR = ROOT / "files/dakota/apparmor"
APPARMOR_FILES = {
    "usr/lib/bootc/kargs.d/20-foundation-apparmor.toml": 0o644,
    f"{SYSTEM}/apparmor.service.d/10-snap-confine.conf": 0o644,
    "usr/libexec/foundation-dakota-apparmor-verify": 0o755,
}
PROJECT = "https://github.com/closure-labs/finite"
IDENTITY = {
    "org.opencontainers.image.source": PROJECT,
    "org.opencontainers.image.title": "Finite",
    "org.opencontainers.image.url": PROJECT,
    "org.opencontainers.image.vendor": "Closure Labs",
}


class LayerWriter:
    """Stream a reproducible gzip member of stored DEFLATE blocks.

    The initramfs is already compressed. Even at level zero, gzip.GzipFile
    splits large writes differently on Python 3.12 and 3.14. Use fixed blocks
    instead (RFC 1951 §3.2.4 and RFC 1952 §2.3.1), with no timestamp or name.
    """

    BLOCK = 0xffff

    def __init__(self):
        self.stream = io.BytesIO()
        self.stream.write(bytes.fromhex("1f 8b 08 00 00 00 00 00 00 ff"))
        self.digest = hashlib.sha256()
        self.size = self.crc = 0

    def write(self, chunk):
        length = len(chunk)
        self.digest.update(chunk)
        self.size += length
        self.crc = binascii.crc32(chunk, self.crc)
        # Non-final stored block, with LEN and its one's complement.
        self.stream.write(struct.pack("<BHH", 0, length, length ^ self.BLOCK))
        self.stream.write(chunk)
        return length

    def finish(self):
        # Empty final block, then the gzip CRC32 and uncompressed size.
        self.stream.write(struct.pack("<BHHII", 1, 0, self.BLOCK, self.crc, self.size % (1 << 32)))
        return self.stream.getvalue()


def apparmor_files():
    """Read the pinned Foundation export offline, including during promotion."""
    files = {}
    for name, mode in APPARMOR_FILES.items():
        path = APPARMOR / PurePosixPath(name).name
        if APPARMOR.is_symlink() or path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing regular Foundation AppArmor input: {path.name}")
        data = path.read_bytes()
        if not data.strip() or b"/nix/store/" in data or b"\0" in data:
            raise ValueError(f"Invalid Foundation AppArmor input: {path.name}")
        if mode == 0o755:
            # writeShellApplication adds a final newline after the script.
            data += b"\n"
        files[name] = data
    return files


def check_live_entry(path):
    """Dakota copies the live kernel arguments to the installed BLS entry."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular Dakota live boot entry")
    options = [line for line in path.read_text().splitlines() if line.split(maxsplit=1)[:1] == ["options"]]
    if len(options) != 1 or not options[0].startswith("options ") or "\0" in options[0]:
        raise ValueError("Expected one Dakota live options line")
    command = options[0].removeprefix("options ")
    check_apparmor(command)
    if [arg for arg in command.split() if arg.partition("=")[0] == "lockdown"] != ["lockdown=integrity"]:
        raise ValueError("Expected the vendor kernel lockdown setting")


def write_layer(tar, files, *, restore_profiles=False):
    """Install AppArmor, the mount, fwupd shim link and branding."""
    if MOUNT.is_symlink() or not MOUNT.is_file():
        raise ValueError("Expected the reviewed native nix.mount unit")
    # Give composefs the new directories before their children. Preserve
    # the vendor's existing bootc/kargs.d and systemd directory metadata.
    directories = ["nix"]
    policies = {}
    if restore_profiles:
        policies = dakota_apparmor.profiles()
        directories.extend(sorted({str(parent) for name in policies for parent in PurePosixPath(name).parents
                                   if str(parent).startswith("etc/apparmor.d")}))
    else:
        directories.append(f"{SYSTEM}/apparmor.service.d")
    if "usr/share/finite/branding/finite.png" in files:
        directories.extend(("usr/share/finite", "usr/share/finite/branding"))
    for name in directories:
        directory = tarfile.TarInfo(name)
        directory.type, directory.mode = tarfile.DIRTYPE, 0o755
        tar.addfile(directory)
    unit = f"{SYSTEM}/nix.mount"
    data = MOUNT.read_bytes()
    add(tar, unit, len(data), io.BytesIO(data))
    links = {
        f"{SYSTEM}/local-fs.target.wants/nix.mount": "../nix.mount",
        # Let fwupd check SBAT and stage shim on the selected ESP even when
        # a fallback boot left no vendor shim in fwupd's EFI directory.
        "usr/libexec/fwupd/efi/shimx64.efi.signed": "../../../lib/dakota/secure-boot/shimx64.efi",
    }
    for name, destination in links.items():
        link = tarfile.TarInfo(name)
        link.type, link.mode, link.linkname = tarfile.SYMTYPE, 0o777, destination
        tar.addfile(link)
    if not all(isinstance(name, str) for name in files):
        raise ValueError("Invalid native branding path")
    security = apparmor_files()
    if restore_profiles:
        del security[f"{SYSTEM}/apparmor.service.d/10-snap-confine.conf"]
        verifier = "usr/libexec/foundation-dakota-apparmor-verify"
        security[verifier] = dakota_apparmor.verifier(security[verifier].decode()).encode()
    names = {unit, *links, *files, *security}
    if any(str(parent) in names for name in names for parent in PurePosixPath(name).parents):
        raise ValueError("Conflicting native branding paths")
    for name, content in sorted(files.items()):
        path = PurePosixPath(name)
        if (str(path) != name or not name.startswith("usr/") or "\0" in name
                or any(part == ".." or part.startswith(".wh.") for part in path.parts)
                or name == unit or name in links or name in security
                or name.startswith(("usr/lib/bootc/", f"{SYSTEM}/apparmor.service"))
                or not isinstance(content, bytes) or not content):
            raise ValueError("Invalid native branding entry")
        add(tar, name, len(content), io.BytesIO(content))
    for name, content in policies.items():
        add(tar, name, len(content), io.BytesIO(content))
    for name, content in security.items():
        add(tar, name, len(content), io.BytesIO(content), mode=APPARMOR_FILES[name])


def derive(manifest, config, source_digest, branded_files=None):
    """Derive an OCI delta from verified vendor metadata and the staged files."""
    writer = LayerWriter()
    with tarfile.open(fileobj=writer, mode="w|", bufsize=writer.BLOCK, copybufsize=writer.BLOCK,
                      format=tarfile.USTAR_FORMAT) as tar:
        # Use the signed image version, independent of base vs rollback role.
        version = config["config"]["Labels"].get("org.opencontainers.image.version", "")
        write_layer(tar, {} if branded_files is None else branded_files,
                    restore_profiles=bool(version) and dakota_apparmor.needs_profiles(version))
    layer = writer.finish()
    layer_desc = descriptor(layer, LAYER + "+gzip")
    diff_id = "sha256:" + writer.digest.hexdigest()
    rootfs = {**config["rootfs"], "diff_ids": [*config["rootfs"]["diff_ids"], diff_id]}
    history = [*config.get("history", []), {"created_by": "Finite Dakota desktop, AppArmor and native Nix mount"}]
    vendor_labels = config["config"]["Labels"]
    labels = {**vendor_labels, **IDENTITY}
    config_data = oci.encoded({**config, "rootfs": rootfs, "history": history,
                               "config": {**config["config"], "Labels": labels}})
    config_desc = descriptor(config_data, CONFIG)
    annotations = {**manifest.get("annotations", {}),
                   "org.opencontainers.image.base.digest": source_digest,
                   "org.opencontainers.image.base.name": "ghcr.io/projectbluefin/dakota@" + source_digest,
                   "io.closure-labs.finite.base.source": vendor_labels["org.opencontainers.image.source"],
                   "io.closure-labs.finite.base.revision": vendor_labels["org.opencontainers.image.revision"],
                   **IDENTITY}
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
    if pin.get("nativeImage") != "ghcr.io/closure-labs/finite":
        raise ValueError("Expected the canonical Finite image")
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
            or ("osVersion" in selected and labels.get("org.opencontainers.image.version") != selected["osVersion"])
            or labels.get("containers.bootc") != "1"
            or labels.get("org.opencontainers.image.source") != pin["repository"]
            or labels.get("org.opencontainers.image.revision") != selected["revision"]):
        raise ValueError("Expected the pinned bootable Dakota source")
    files = branding.image_files(image, vendor, selected)
    if not isinstance(files, dict) or not files:
        raise ValueError("Expected the reviewed native branding files")
    digest, added = derive(vendor, config, source["digest"], files)
    if digest != selected["nativeDigest"] or digest == source["digest"]:
        raise ValueError("Native image derivation differs from the reviewed pin")

    blobs = {blob_name(d): d for d in [source, vendor["config"], *vendor["layers"]]}
    expected = set(added) if derived else {"index.json", "oci-layout"}
    if blobs.keys() & added.keys() or image.members.keys() != blobs.keys() | expected:
        raise ValueError("Missing, unexpected or colliding OCI blobs")
    return digest, blobs, added


def add(tar, name, size, stream, *, mode=0o644):
    member = tarfile.TarInfo(name)
    member.size, member.mode = size, mode
    tar.addfile(member, stream)


def check_blobs(image, blobs, output=None, *, layout=None):
    """Stream the full source once. Reconstruct outer headers, never layer bytes."""
    for name, desc in sorted(blobs.items()):
        member = image.members[name]
        if member.size != desc["size"]:
            raise ValueError("Vendor OCI descriptor size differs")
        with image.archive.extractfile(member) as stream:
            reader = oci.DigestReader(stream)
            if layout is not None:
                with (layout / name).open("xb") as target:
                    shutil.copyfileobj(reader, target, 1024**2)
            elif output is None:
                while reader.read(1024**2):
                    pass
            else:
                add(output, name, member.size, reader)
            if reader.digest.hexdigest() != desc["digest"][7:]:
                raise ValueError("Vendor OCI blob differs from the pinned digest")


def verify(archive, pin, variant, *, layout=None):
    """Require the exact native derivation, optionally writing a fresh import layout."""
    with ExitStack() as cleanup, closing(oci.Image(archive)) as image:
        digest, blobs, added = source_and_delta(image, pin, variant, derived=True)
        for name, data in added.items():
            member = image.members[name]
            if member.size != len(data):
                raise ValueError("Native layer or OCI metadata size differs")
            view = memoryview(data)
            with image.archive.extractfile(member) as stream:
                for offset in range(0, len(view), 1024**2):
                    if stream.read(1024**2) != view[offset:offset + 1024**2]:
                        raise ValueError("Unexpected native layer or OCI metadata")
        if layout is not None:
            layout.mkdir(mode=0o700)
            cleanup.callback(shutil.rmtree, layout)
            (layout / "blobs/sha256").mkdir(mode=0o700, parents=True)
        check_blobs(image, blobs, layout=layout)
        if layout is not None:
            # These bytes matched the archive byte-for-byte above. The
            # deterministic index already carries the local candidate name.
            for name, data in added.items():
                path = layout / name
                if name.startswith("blobs/") and hashlib.sha256(data).hexdigest() != path.name:
                    raise ValueError("Native OCI blob differs from its digest")
                with path.open("xb") as target:
                    target.write(data)
            cleanup.pop_all()
    return digest


def build(archive, output, pin, variant):
    output = Path(output)
    if os.path.lexists(output):
        raise ValueError("Refusing to replace an existing archive")
    with closing(oci.Image(archive)) as image:
        digest, blobs, added = source_and_delta(image, pin, variant, derived=False)
        with tempfile.TemporaryDirectory(prefix="finite-native-", dir=output.parent) as work:
            staged = Path(work) / "native.oci.tar"
            with tarfile.open(staged, "w", format=tarfile.PAX_FORMAT, copybufsize=1024**2) as tar:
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
