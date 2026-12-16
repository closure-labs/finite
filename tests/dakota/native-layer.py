"""Exercise the Type #1 native mount derivation without an OCI daemon or keys."""
from contextlib import closing
import gzip
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/dakota"))

import native_layer as native
from native_oci import CONFIG, LAYER, MANIFEST, blob_name, descriptor, encoded


# Include an initramfs stand-in spanning multiple DEFLATE blocks.
BRANDING = {"usr/share/pixmaps/finite.png": b"logo", "usr/share/finite/branding/finite.png": b"logo",
            "usr/lib/os-release": b"NAME=Finite\n",
            "usr/lib/modules/7.3.8/initramfs.img": bytes(range(256)) * 517}
HELPER = "usr/libexec/finite/password-manager-setup"
STATE = "usr/lib/tmpfiles.d/finite-state.conf"


def fixture(revision):
    # A bootable image label and parent directories suffice for a transport
    # test. Neither a kernel nor a private signing key belongs in this fixture.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as layer:
        for path in ("usr", "usr/lib", "usr/libexec", "usr/lib/tmpfiles.d", "usr/lib/systemd", "usr/lib/systemd/system",
                     "usr/lib/systemd/system/local-fs.target.wants"):
            entry = tarfile.TarInfo(path)
            entry.type, entry.mode = tarfile.DIRTYPE, 0o755
            layer.addfile(entry)
    raw = buf.getvalue()
    zipped = gzip.compress(raw)
    desc = descriptor(zipped, LAYER + "+gzip")
    labels = {"containers.bootc": "1", "org.opencontainers.image.revision": revision,
              "org.opencontainers.image.source": "https://github.com/projectbluefin/dakota"}
    config = {"os": "linux", "architecture": "amd64", "config": {"Labels": labels},
              "rootfs": {"type": "layers", "diff_ids": [descriptor(raw, LAYER)["digest"]]},
              "history": [{"created_by": "vendor"}]}
    cfg = descriptor(encoded(config), CONFIG)
    # The signed vendor manifest lacks a body mediaType. Retain its original
    # serialization even though vendor_oci adds the field for in-memory use.
    manifest = {"schemaVersion": 2, "config": cfg, "layers": [desc]}
    original = json.dumps(manifest).encode()
    src = descriptor(original, MANIFEST)
    native_digest, _ = native.derive(manifest, config, src["digest"], branded_files=BRANDING)
    return ({"digest": src["digest"], "nativeDigest": native_digest, "revision": revision},
            {"oci-layout": encoded({"imageLayoutVersion": "1.0.0"}),
             "index.json": encoded({"schemaVersion": 2, "manifests": [src]}),
             blob_name(cfg): encoded(config), blob_name(src): original, blob_name(desc): zipped})


def write(path, contents, timestamp=0):
    with tarfile.open(path, "w") as tar:
        for name, data in contents.items():
            member = tarfile.TarInfo(name)
            member.size, member.mtime = len(data), timestamp
            tar.addfile(member, io.BytesIO(data))


def read(path):
    with tarfile.open(path) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar}


class NativeLayer(unittest.TestCase):
    def setUp(self):
        self.files = self.enterContext(patch.object(native.branding, "image_files", return_value=BRANDING))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        base, self.source = fixture("a" * 40)
        update, self.previous = fixture("b" * 40)
        self.pin = {**base, "schema": 1, "repository": "https://github.com/projectbluefin/dakota",
                    "update": update}
        self.archive = self.tmp / "vendor.tar"
        self.output = self.tmp / "native.tar"
        write(self.archive, self.source)

    def test_reproducible_without_the_image_tag_or_archive_metadata(self):
        native.build(self.archive, self.output, self.pin, "base")
        reversed_files = dict(reversed(self.source.items()))
        index = json.loads(reversed_files["index.json"])
        index["manifests"][0]["annotations"] = {"org.opencontainers.image.ref.name": "irrelevant"}
        reversed_files["index.json"] = encoded(index)
        write(self.archive, reversed_files, timestamp=123)
        self.files.return_value = dict(reversed(BRANDING.items()))
        alternate = self.tmp / "retagged.tar"
        native.build(self.archive, alternate, self.pin, "base")
        self.assertEqual(self.output.read_bytes(), alternate.read_bytes())

    def test_mount_and_branding_on_both_deployments(self):
        for variant, files, selected in [("base", self.source, self.pin),
                                         ("update", self.previous, self.pin["update"])]:
            with self.subTest(variant=variant):
                write(self.archive, files)
                output = self.tmp / variant
                self.files.reset_mock()
                self.assertEqual(native.build(self.archive, output, self.pin, variant), selected["nativeDigest"])
                self.assertEqual(native.verify(output, self.pin, variant), selected["nativeDigest"])
                self.assertEqual(self.files.call_count, 2)
                for call in self.files.call_args_list:
                    archive, upstream, pin = call.args
                    self.assertIsInstance(archive, native.oci.Image)
                    self.assertEqual(upstream["layers"], json.loads(files[blob_name(selected)])["layers"])
                    self.assertEqual(pin, selected)
                generated = read(output)
                for name, data in files.items():
                    if name.startswith("blobs/"):
                        self.assertEqual(generated[name], data)
                with closing(native.oci.Image(output)) as image:
                    manifest = image.manifest
                    annotations = manifest["annotations"]
                    self.assertEqual(annotations["org.opencontainers.image.base.digest"], selected["digest"])
                    self.assertEqual(annotations["io.closure-labs.finite.base.source"], self.pin["repository"])
                    self.assertEqual(annotations["io.closure-labs.finite.base.revision"], selected["revision"])
                    for values in (annotations, image.config["config"]["Labels"]):
                        self.assertEqual(values["org.opencontainers.image.title"], "Finite")
                        self.assertEqual(values["org.opencontainers.image.vendor"], "Closure Labs")
                        for key in ("source", "url"):
                            self.assertEqual(values["org.opencontainers.image." + key],
                                             "https://github.com/closure-labs/finite")
                    added = manifest["layers"][-1]
                    self.assertEqual(added["mediaType"], LAYER + "+gzip")
                    raw = gzip.decompress(generated[blob_name(added)])
                    self.assertEqual(image.config["rootfs"]["diff_ids"][-1], descriptor(raw, LAYER)["digest"])
                with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
                    entries = tar.getmembers()
                    self.assertEqual([m.name for m in entries], [
                        "nix", "usr/libexec/finite", "usr/share/finite", "usr/share/finite/branding",
                        "usr/lib/systemd/system/nix.mount", "usr/lib/systemd/system/local-fs.target.wants/nix.mount",
                        HELPER, STATE, *sorted(BRANDING)])
                    self.assertTrue(all((m.uid, m.gid, m.mtime) == (0, 0, 0) for m in entries))
                    unit, link, helper, state, *assets = entries[4:]
                    for member, mode in ((helper, 0o755), (state, 0o644)):
                        self.assertTrue(member.isreg() and member.mode == mode)
                        self.assertEqual(tar.extractfile(member).read(), (ROOT / "files/system" / member.name).read_bytes())
                    for asset in assets:
                        self.assertTrue(asset.isreg() and asset.mode == 0o644)
                        self.assertEqual(tar.extractfile(asset).read(), BRANDING[asset.name])
                    self.assertTrue(all(d.isdir() and d.mode == 0o755 for d in entries[:4]))
                    self.assertTrue(unit.isreg() and unit.mode == 0o644)
                    self.assertEqual(tar.extractfile(unit).read(), native.MOUNT.read_bytes())
                    self.assertTrue(link.issym() and link.linkname == "../nix.mount")

    def test_changed_layer_cannot_reuse_reviewed_digest(self):
        native.build(self.archive, self.output, self.pin, "base")
        self.files.return_value = {**BRANDING, "usr/lib/os-release": b"changed identity"}
        with self.assertRaisesRegex(ValueError, "derivation"):
            native.verify(self.output, self.pin, "base")
        with self.assertRaisesRegex(ValueError, "derivation"):
            native.build(self.archive, self.tmp / "bad", self.pin, "base")

    def test_changed_or_redirected_classic_inputs_are_rejected(self):
        native.build(self.archive, self.output, self.pin, "base")
        classic = self.tmp / "classic"
        for name in (HELPER, STATE):
            target = classic / name
            target.parent.mkdir(parents=True)
            target.write_bytes((native.CLASSIC / name).read_bytes())
        with patch.object(native, "CLASSIC", classic):
            native.verify(self.output, self.pin, "base")
            for name in (HELPER, STATE):
                with self.subTest(name=name):
                    target = classic / name
                    original = target.read_bytes()
                    target.write_bytes(original + b"# changed\n")
                    with self.assertRaisesRegex(ValueError, "derivation"):
                        native.verify(self.output, self.pin, "base")
                    target.unlink()
                    target.symlink_to(ROOT / "files/system" / name)
                    with self.assertRaisesRegex(ValueError, "regular Finite"):
                        native.verify(self.output, self.pin, "base")
                    target.unlink()
                    target.write_bytes(original)

    def test_invalid_branding_or_oci_whiteouts_never_enter_layer(self):
        for path in ("/usr/lib/os-release", "usr/../etc/passwd", "var/lib/logo", "usr/lib/.wh.os-release",
                     "usr/./logo", "usr//logo", "usr/lib", "usr/lib/os-release/child", "usr/lib/logo\0x",
                     HELPER, STATE, HELPER + "/child", "usr/libexec", "usr/libexec/finite", "usr/lib/tmpfiles.d",
                     "usr/lib/systemd/system/nix.mount", "usr/lib/systemd/system/local-fs.target.wants/nix.mount"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "branding"):
                self.files.return_value = {**BRANDING, path: b"invalid"}
                native.build(self.archive, self.output, self.pin, "base")
        for files in (None, {}, {"usr/lib/os-release": b""}, {"usr/lib/os-release": "wrong type"}):
            with self.subTest(files=files), self.assertRaisesRegex(ValueError, "branding"):
                self.files.return_value = files
                native.build(self.archive, self.output, self.pin, "base")
        self.assertFalse(self.output.exists())

    def test_reproducible_large_gzip_stream_and_diff_id(self):
        # Regression for the different GzipFile write boundaries on 3.12 and 3.14.
        block = b"A" * 65535
        writer = native.LayerWriter()
        writer.write(block)
        writer.write(b"tail")
        stream = writer.finish()
        self.assertEqual(gzip.decompress(stream), block + b"tail")
        self.assertEqual(writer.digest.digest(), hashlib.sha256(block + b"tail").digest())
        self.assertEqual(hashlib.sha256(stream).hexdigest(),
                         "3cab9b0b49c0e498ba8de0fc2a2e9f3b00784407738b8f61c6b459c155882e0d")

    def test_wrong_source_variant_or_rebuilt_manifest_is_rejected(self):
        for pin, variant in [(self.pin, "update"), ({**self.pin, "revision": "c" * 40}, "base"),
                             ({**self.pin, "nativeDigest": self.pin["digest"]}, "base")]:
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                native.build(self.archive, self.output, pin, variant)
            self.assertFalse(self.output.exists())
        native.build(self.archive, self.output, self.pin, "base")
        with self.assertRaises(ValueError):
            native.verify(self.output, self.pin, "update")
        with self.assertRaises(ValueError):
            native.verify(self.archive, self.pin, "base")

    def test_reject_corrupt_source_even_if_metadata_is_unchanged(self):
        with closing(native.oci.Image(self.archive)) as image:
            layer = blob_name(image.manifest["layers"][0])
        self.source[layer] = bytes(len(self.source[layer]))
        write(self.archive, self.source)
        with self.assertRaisesRegex(ValueError, "blob differs"):
            native.build(self.archive, self.output, self.pin, "base")
        self.assertFalse(self.output.exists())

    def test_corrupt_transport_or_unreferenced_extras_are_rejected(self):
        native.build(self.archive, self.output, self.pin, "base")
        generated = read(self.output)
        damaged = self.tmp / "damaged.tar"
        for name, data in generated.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                write(damaged, {**generated, name: data[:-1] + b"!"})
                native.verify(damaged, self.pin, "base")
        extra = blob_name(descriptor(b"extra", LAYER))
        write(damaged, {**generated, extra: b"extra"})
        with self.assertRaisesRegex(ValueError, "unexpected"):
            native.verify(damaged, self.pin, "base")
        del generated[blob_name(self.pin)]
        write(damaged, generated)
        with self.assertRaisesRegex(ValueError, "Missing vendor manifest"):
            native.verify(damaged, self.pin, "base")

    def test_existing_destination_is_untouched(self):
        self.output.write_bytes(b"existing output")
        with self.assertRaisesRegex(ValueError, "Refusing"):
            native.build(self.archive, self.output, self.pin, "base")
        self.assertEqual(self.output.read_bytes(), b"existing output")


if __name__ == "__main__":
    unittest.main()
