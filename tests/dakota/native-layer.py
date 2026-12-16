"""Exercise the Type #1 native mount derivation without an OCI daemon or keys."""
from contextlib import closing
import gzip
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


def fixture(revision):
    # A bootable image label and parent directories suffice for a transport
    # test. Neither a kernel nor a private signing key belongs in this fixture.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as layer:
        for path in ("usr", "usr/lib", "usr/lib/systemd", "usr/lib/systemd/system",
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
    native_digest, _ = native.derive(manifest, config, src["digest"])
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
        alternate = self.tmp / "retagged.tar"
        native.build(self.archive, alternate, self.pin, "base")
        self.assertEqual(self.output.read_bytes(), alternate.read_bytes())

    def test_only_a_mount_is_added_to_either_source(self):
        for variant, files, selected in [("base", self.source, self.pin),
                                         ("update", self.previous, self.pin["update"])]:
            with self.subTest(variant=variant):
                write(self.archive, files)
                output = self.tmp / variant
                self.assertEqual(native.build(self.archive, output, self.pin, variant), selected["nativeDigest"])
                self.assertEqual(native.verify(output, self.pin, variant), selected["nativeDigest"])
                generated = read(output)
                for name, data in files.items():
                    if name.startswith("blobs/"):
                        self.assertEqual(generated[name], data)
                with closing(native.oci.Image(output)) as image:
                    manifest = image.manifest
                    self.assertEqual(manifest["annotations"]["org.opencontainers.image.base.digest"], selected["digest"])
                    self.assertEqual(image.config["config"]["Labels"]["org.opencontainers.image.source"],
                                     "https://github.com/closure-labs/finite")
                    added = manifest["layers"][-1]
                    self.assertEqual(added["mediaType"], LAYER + "+gzip")
                    raw = gzip.decompress(generated[blob_name(added)])
                    self.assertEqual(image.config["rootfs"]["diff_ids"][-1], descriptor(raw, LAYER)["digest"])
                with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
                    entries = tar.getmembers()
                    self.assertEqual([m.name for m in entries], ["nix", "usr/lib/systemd/system/nix.mount",
                                     "usr/lib/systemd/system/local-fs.target.wants/nix.mount"])
                    self.assertTrue(all((m.uid, m.gid, m.mtime) == (0, 0, 0) for m in entries))
                    directory, unit, link = entries
                    self.assertTrue(directory.isdir() and directory.mode == 0o755)
                    self.assertTrue(unit.isreg() and unit.mode == 0o644)
                    self.assertEqual(tar.extractfile(unit).read(), native.MOUNT.read_bytes())
                    self.assertTrue(link.issym() and link.linkname == "../nix.mount")

    def test_changed_layer_cannot_reuse_reviewed_digest(self):
        native.build(self.archive, self.output, self.pin, "base")
        with patch.object(native, "mount_layer", return_value=b"another layer"):
            with self.assertRaisesRegex(ValueError, "derivation"):
                native.verify(self.output, self.pin, "base")
            with self.assertRaisesRegex(ValueError, "derivation"):
                native.build(self.archive, self.tmp / "bad", self.pin, "base")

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
