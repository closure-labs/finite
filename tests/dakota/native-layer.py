"""Exercise the Type #1 native mount derivation without an OCI daemon or keys."""
from contextlib import closing
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/dakota"))

import native_layer as native
from native_oci import CONFIG, LAYER, MANIFEST, blob_name, descriptor, encoded


def branded_files(kernel):
    # Include an initramfs stand-in spanning multiple DEFLATE blocks.
    return {"usr/share/pixmaps/finite.png": b"logo", "usr/share/finite/branding/finite.png": b"logo",
            "usr/lib/os-release": b"NAME=Finite\n",
            f"usr/lib/modules/{kernel}/initramfs.img": bytes(range(256)) * 517}


def fixture(revision, kernel, *, version=None):
    # A bootable image label and parent directories suffice for a transport
    # test. Neither a kernel nor a private signing key belongs in this fixture.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as layer:
        for path in ("usr", "usr/lib", "usr/lib/systemd", "usr/lib/systemd/system",
                     "usr/lib/bootc", "usr/lib/bootc/kargs.d",
                     "usr/lib/systemd/system/local-fs.target.wants", "usr/libexec",
                     "usr/libexec/fwupd", "usr/libexec/fwupd/efi"):
            entry = tarfile.TarInfo(path)
            entry.type, entry.mode = tarfile.DIRTYPE, 0o755
            layer.addfile(entry)
    raw = buf.getvalue()
    zipped = gzip.compress(raw)
    desc = descriptor(zipped, LAYER + "+gzip")
    labels = {"containers.bootc": "1", "org.opencontainers.image.revision": revision,
              "org.opencontainers.image.source": "https://github.com/projectbluefin/dakota"}
    if version is not None:
        labels["org.opencontainers.image.version"] = version
    config = {"os": "linux", "architecture": "amd64", "config": {"Labels": labels},
              "rootfs": {"type": "layers", "diff_ids": [descriptor(raw, LAYER)["digest"]]},
              "history": [{"created_by": "vendor"}]}
    cfg = descriptor(encoded(config), CONFIG)
    # The signed vendor manifest lacks a body mediaType. Retain its original
    # serialization even though vendor_oci adds the field for in-memory use.
    manifest = {"schemaVersion": 2, "config": cfg, "layers": [desc]}
    original = json.dumps(manifest).encode()
    src = descriptor(original, MANIFEST)
    native_digest, _ = native.derive(manifest, config, src["digest"], branded_files=branded_files(kernel))
    return ({"digest": src["digest"], "nativeDigest": native_digest, "revision": revision, "kernelRelease": kernel},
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
        base, self.source = fixture("a" * 40, "6.1.2-test")
        update, self.previous = fixture("b" * 40, "6.1.1-test")
        self.branding = branded_files(base["kernelRelease"])
        self.files = self.enterContext(patch.object(native.branding, "image_files", return_value=self.branding))
        self.pin = {**base, "schema": 1, "repository": "https://github.com/projectbluefin/dakota",
                    "nativeImage": "ghcr.io/closure-labs/finite", "update": update}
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
        self.files.return_value = dict(reversed(self.branding.items()))
        alternate = self.tmp / "retagged.tar"
        native.build(self.archive, alternate, self.pin, "base")
        self.assertEqual(self.output.read_bytes(), alternate.read_bytes())

    def test_verified_layout_matches_separate_extraction_for_both_deployments(self):
        for variant, files, selected in (("base", self.source, self.pin),
                                         ("update", self.previous, self.pin["update"])):
            with self.subTest(variant=variant):
                self.files.return_value = branded_files(selected["kernelRelease"])
                write(self.archive, files)
                archive = self.tmp / (variant + ".tar")
                native.build(self.archive, archive, self.pin, variant)
                reference = self.tmp / (variant + "-reference")
                native.oci.extract_layout(archive, reference)
                layout = self.tmp / variant
                self.assertEqual(native.verify(archive, self.pin, variant, layout=layout), selected["nativeDigest"])
                self.assertEqual(layout.stat().st_mode & 0o777, 0o700)

                def contents(root):
                    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

                self.assertEqual(contents(layout), contents(reference))
                self.assertEqual(contents(layout), {Path(name): data for name, data in read(archive).items()})
                # The larger copy buffer must leave the original transport unchanged.
                legacy = self.tmp / (variant + "-legacy.tar")
                write(legacy, read(archive))
                self.assertEqual(archive.read_bytes(), legacy.read_bytes())

    def test_verified_layout_requires_a_fresh_destination_and_cleans_failed_writes(self):
        native.build(self.archive, self.output, self.pin, "base")
        existing = self.tmp / "existing"
        existing.mkdir()
        sentinel = existing / "keep"
        sentinel.write_bytes(b"unchanged")
        link = self.tmp / "link"
        link.symlink_to(existing)
        for name in (existing, link, self.archive):
            with self.subTest(name=name), self.assertRaises(FileExistsError):
                native.verify(self.output, self.pin, "base", layout=name)
        self.assertEqual(sentinel.read_bytes(), b"unchanged")
        self.assertTrue(link.is_symlink())
        self.assertEqual(read(self.archive), self.source)
        layout = self.tmp / "partial"
        with patch.object(native.shutil, "copyfileobj", side_effect=OSError("out of space")), \
                self.assertRaisesRegex(OSError, "out of space"):
            native.verify(self.output, self.pin, "base", layout=layout)
        self.assertFalse(layout.exists())

    def test_even_exact_reconstructed_layer_must_match_its_layout_blob_name(self):
        native.build(self.archive, self.output, self.pin, "base")
        generated = read(self.output)
        with closing(native.oci.Image(self.output)) as image:
            name = blob_name(image.manifest["layers"][-1])
            digest, _, added = native.source_and_delta(image, self.pin, "base", derived=True)
        generated[name] = added[name] = generated[name][:-1] + b"!"
        write(self.output, generated)
        layout = self.tmp / "layout"
        with patch.object(native, "derive", return_value=(digest, added)), \
                self.assertRaisesRegex(ValueError, "Native OCI blob"):
            native.verify(self.output, self.pin, "base", layout=layout)
        self.assertFalse(layout.exists())

    def test_mount_fwupd_shim_branding_and_apparmor_on_both_deployments(self):
        for variant, files, selected in [("base", self.source, self.pin),
                                         ("update", self.previous, self.pin["update"])]:
            with self.subTest(variant=variant):
                write(self.archive, files)
                output = self.tmp / variant
                self.files.reset_mock()
                expected = branded_files(selected["kernelRelease"])
                self.files.return_value = expected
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
                    policy = {
                        "usr/lib/bootc/kargs.d/20-foundation-apparmor.toml": 0o644,
                        "usr/lib/systemd/system/apparmor.service.d/10-snap-confine.conf": 0o644,
                        "usr/libexec/foundation-dakota-apparmor-verify": 0o755,
                    }
                    self.assertEqual([m.name for m in entries], [
                        "nix", "usr/lib/systemd/system/apparmor.service.d", "usr/share/finite",
                        "usr/share/finite/branding", "usr/lib/systemd/system/nix.mount",
                        "usr/lib/systemd/system/local-fs.target.wants/nix.mount",
                        "usr/libexec/fwupd/efi/shimx64.efi.signed", *sorted(expected), *policy])
                    self.assertTrue(all((m.uid, m.gid, m.mtime) == (0, 0, 0) for m in entries))
                    unit, link, shim = entries[4:7]
                    for asset in entries[7:-len(policy)]:
                        self.assertTrue(asset.isreg() and asset.mode == 0o644)
                        self.assertEqual(tar.extractfile(asset).read(), expected[asset.name])
                    self.assertTrue(all(d.isdir() and d.mode == 0o755 for d in entries[:4]))
                    for name, mode in policy.items():
                        entry = tar.getmember(name)
                        self.assertTrue(entry.isreg() and entry.mode == mode)
                        contents = tar.extractfile(entry).read()
                        source = (native.APPARMOR / Path(name).name).read_bytes()
                        self.assertEqual(contents, source + (b"\n" if mode == 0o755 else b""))
                        if mode == 0o755:
                            self.assertTrue(contents.startswith(b"#!/usr/bin/bash\n"))
                            self.assertNotIn(b"/nix/store/", contents)
                        elif "FINITE_TEST_DAKOTA_APPARMOR" in os.environ:
                            overlay = Path(os.environ["FINITE_TEST_DAKOTA_APPARMOR"])
                            self.assertEqual(contents, (overlay / name).read_bytes())
                    self.assertTrue(unit.isreg() and unit.mode == 0o644)
                    self.assertEqual(tar.extractfile(unit).read(), native.MOUNT.read_bytes())
                    self.assertTrue(link.issym() and link.linkname == "../nix.mount")
                    self.assertTrue(shim.issym())
                    self.assertEqual(shim.linkname, "../../../lib/dakota/secure-boot/shimx64.efi")

    def test_policy_switch_depends_on_vendor_version_and_requires_a_new_pin(self):
        def layer(version):
            source = json.loads(self.source[blob_name(self.pin)])
            config = json.loads(self.source[blob_name(source["config"])])
            if version is not None:
                config["config"]["Labels"]["org.opencontainers.image.version"] = version
            source["config"] = descriptor(encoded(config), CONFIG)
            digest, added = native.derive(source, config, descriptor(encoded(source), MANIFEST)["digest"],
                                          branded_files=self.branding)
            manifest = json.loads(added[blob_name({"digest": digest})])
            return manifest["layers"][-1]

        # Compare the actual delta, independent of changes to the parent manifest.
        legacy = layer(None)
        modern = layer("20261222")
        self.assertEqual(layer("20261221"), legacy)
        self.assertNotEqual(legacy, modern)
        self.assertEqual(layer("20261223"), modern)

        candidate, vendor = fixture(self.pin["revision"], self.pin["kernelRelease"], version="20261222")
        write(self.archive, vendor)
        pin = {**self.pin, **candidate}
        stale = {**pin, "nativeDigest": self.pin["nativeDigest"]}
        with self.assertRaisesRegex(ValueError, "derivation"):
            native.build(self.archive, self.output, stale, "base")
        self.assertFalse(self.output.exists())
        self.files.return_value = dict(reversed(self.branding.items()))
        self.assertEqual(native.build(self.archive, self.output, pin, "base"), pin["nativeDigest"])
        self.assertEqual(native.verify(self.output, pin, "base"), pin["nativeDigest"])
        with closing(native.oci.Image(self.output)) as image:
            self.assertEqual(image.manifest["layers"][-1], modern)
            raw = gzip.decompress(read(self.output)[blob_name(modern)])
            self.assertEqual(image.config["rootfs"]["diff_ids"][-1], descriptor(raw, LAYER)["digest"])
        # Even a newly approved policy package must not inherit this image's digest.
        changed = native.dakota_apparmor.profiles()
        changed["etc/apparmor.d/bin.ping"] += b"# edited\n"
        with patch.object(native.dakota_apparmor, "profiles", return_value=changed):
            with self.assertRaisesRegex(ValueError, "derivation"):
                native.verify(self.output, pin, "base")
            self.assertEqual(layer("20261217"), legacy)

    def test_snap_free_layer_installs_the_complete_reviewed_policy(self):
        candidate, vendor = fixture(self.pin["revision"], self.pin["kernelRelease"], version="20261222")
        write(self.archive, vendor)
        native.build(self.archive, self.output, {**self.pin, **candidate}, "base")
        blobs = read(self.output)
        manifest = json.loads(blobs[blob_name({"digest": candidate["nativeDigest"]})])
        profiles = json.loads((native.APPARMOR / "profiles-4.1.8.json").read_bytes())
        self.assertEqual(len(profiles), 310)
        self.assertTrue({"bin.ping", "abi/4.0", "tunables/global", "abstractions/base"} <= profiles.keys())
        expected = {"etc/apparmor.d/" + name: value.encode() for name, value in profiles.items()}
        with tarfile.open(fileobj=io.BytesIO(blobs[blob_name(manifest["layers"][-1])])) as tar:
            names = tar.getnames()
            self.assertEqual(len(names), len(set(names)))
            self.assertNotIn("usr/lib/systemd/system/apparmor.service.d/10-snap-confine.conf", names)
            self.assertEqual({m.name for m in tar if m.name.startswith("etc/apparmor.d/") and not m.isdir()},
                             expected.keys())
            for member in tar:
                self.assertEqual((member.uid, member.gid, member.mtime), (0, 0, 0))
                if member.name in expected:
                    self.assertTrue(member.isreg() and member.mode == 0o644, member.name)
                    self.assertEqual(tar.extractfile(member).read(), expected[member.name], member.name)
                    for parent in Path(member.name).parents:
                        if parent == Path("etc"):
                            break
                        directory = tar.getmember(str(parent))
                        self.assertTrue(directory.isdir() and directory.mode == 0o755, directory.name)
                        self.assertLess(directory.offset, member.offset)
            kargs = tar.getmember("usr/lib/bootc/kargs.d/20-foundation-apparmor.toml")
            self.assertTrue(kargs.isreg() and kargs.mode == 0o644)
            self.assertEqual(tomllib.loads(tar.extractfile(kargs).read().decode()), {"kargs": ["security=apparmor"]})
            verifier = tar.getmember("usr/libexec/foundation-dakota-apparmor-verify")
            self.assertTrue(verifier.isreg() and verifier.mode == 0o755)
            script = tar.extractfile(verifier).read()
            self.assertIn(b"\nprofiles=(ping)\n", script)
            self.assertNotIn(b"profiles=(ping /usr/lib/snapd/snap-confine)", script)
            self.assertIn(b"/usr/bin/snap", script)
            self.assertNotIn(b"/nix/store/", script)

    def test_apparmor_inputs_are_required_and_bound_to_the_reviewed_digest(self):
        staged = self.tmp / "apparmor"
        staged.mkdir()
        for name in native.APPARMOR_FILES:
            source = native.APPARMOR / Path(name).name
            (staged / source.name).write_bytes(source.read_bytes())
        self.enterContext(patch.object(native, "APPARMOR", staged))
        for path in staged.iterdir():
            original = path.read_bytes()
            for invalid in (None, b"", b"/nix/store/dependency", original + b"# edited\n"):
                path.unlink(missing_ok=True)
                if invalid is not None:
                    path.write_bytes(invalid)
                with self.subTest(name=path.name, data=invalid is not None), self.assertRaises(ValueError):
                    native.build(self.archive, self.output, self.pin, "base")
                self.assertFalse(self.output.exists())
            path.unlink()
            path.symlink_to(native.MOUNT)
            with self.assertRaisesRegex(ValueError, "regular Foundation AppArmor"):
                native.build(self.archive, self.output, self.pin, "base")
            path.unlink()
            path.write_bytes(original)

    def test_live_entries_require_one_selector_and_vendor_lockdown(self):
        kargs = tomllib.loads((native.APPARMOR / "20-foundation-apparmor.toml").read_text())
        self.assertEqual(kargs, {"kargs": ["security=apparmor"]})
        path = self.tmp / "live.conf"
        args = "options ro dakota.live rhgb quiet security=apparmor lockdown=integrity"
        for extra in ("", " nomodeset"):
            path.write_text(args + extra + "\n")
            native.check_live_entry(path)
        for invalid in ("", args.replace("security=apparmor", ""), args.replace("lockdown=integrity", ""),
                        args + "\noptions quiet", args + " security=apparmor", args + " lsm=selinux",
                        args + " lockdown=none", args + " apparmor=0", args + " systemd.mask=apparmor.service"):
            with self.subTest(options=invalid), self.assertRaises(ValueError):
                path.write_text(invalid + "\n")
                native.check_live_entry(path)

    def test_changed_layer_cannot_reuse_reviewed_digest(self):
        native.build(self.archive, self.output, self.pin, "base")
        self.files.return_value = {**self.branding, "usr/lib/os-release": b"changed identity"}
        with self.assertRaisesRegex(ValueError, "derivation"):
            native.verify(self.output, self.pin, "base")
        with self.assertRaisesRegex(ValueError, "derivation"):
            native.build(self.archive, self.tmp / "bad", self.pin, "base")

    def test_invalid_branding_or_oci_whiteouts_never_enter_layer(self):
        for path in ("/usr/lib/os-release", "usr/../etc/passwd", "var/lib/logo", "usr/lib/.wh.os-release",
                     "usr/./logo", "usr//logo", "usr/lib", "usr/lib/os-release/child", "usr/lib/logo\0x",
                     "usr/lib/systemd/system/nix.mount", "usr/lib/systemd/system/local-fs.target.wants/nix.mount",
                     "usr/libexec/fwupd/efi/shimx64.efi.signed", "usr/libexec/fwupd/efi/shimx64.efi.signed/child",
                     *native.APPARMOR_FILES, "usr/lib/bootc/kargs.d/99-override.toml",
                     "usr/lib/systemd/system/apparmor.service.d/99-override.conf"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "branding"):
                self.files.return_value = {**self.branding, path: b"invalid"}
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

    def test_both_deployments_require_the_canonical_registry(self):
        for variant in ("base", "update"):
            for image in ("ghcr.io/closure-labs/finite-gnome", "ghcr.io/elsewhere/finite",
                          "ghcr.io/closure-labs/finite:stable", None):
                with self.subTest(variant=variant, image=image), self.assertRaisesRegex(ValueError, "canonical"):
                    native.build(self.archive, self.output, dict(self.pin, nativeImage=image), variant)
                self.assertFalse(self.output.exists())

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
            write(damaged, {**generated, name: data[:-1] + b"!"})
            layout = self.tmp / "damaged"
            for target in (None, layout):
                with self.subTest(name=name, layout=target), self.assertRaises(ValueError):
                    native.verify(damaged, self.pin, "base", layout=target)
                self.assertFalse(layout.exists())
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
