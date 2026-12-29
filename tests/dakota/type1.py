"""Test that Type #1 receipts require the intended boot files and VM observations."""
import io
import json
from pathlib import Path
import runpy
import tarfile
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = runpy.run_path(str(ROOT / "scripts/dakota/type1-evidence.py"))
BOOT_INPUTS = EVIDENCE["boot_inputs"]
OCI = EVIDENCE["oci"]

from native_oci import CONFIG, descriptor, encoded


class Type1BootTests(unittest.TestCase):
    def test_importer_only_receives_the_verified_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "candidate.tar"
            archive.touch()

            def derive(path, pin, variant, *, layout):
                self.assertEqual((path, variant, layout.name, layout.parent.parent), (archive, "base", "oci", root))
                layout.mkdir()
                return pin["nativeDigest"]

            calls = []

            def run(command, check):
                self.assertTrue(check)
                calls.append(command)
                if command[-1] == "candidate":
                    self.assertEqual(command[-2], f"oci:{command[5].parent / 'oci'}:candidate")
                    self.assertTrue((command[5].parent / "oci").is_dir())
                    raise OSError("import failed")

            with patch.object(EVIDENCE["native_layer"], "verify", side_effect=derive) as verified, \
                    patch.object(OCI, "extract_layout", side_effect=AssertionError), \
                    patch.object(EVIDENCE["host_importer"], "checked_bootc", return_value=("bootc", "sha", "version")), \
                    patch.object(EVIDENCE["subprocess"], "run", side_effect=run):
                with self.assertRaisesRegex(OSError, "import failed"):
                    EVIDENCE["verify"](archive, root / "receipt", root / "cert", root, "base")
                verified.assert_called_once()
                self.assertEqual(len(calls), 2)
                verified.side_effect = ValueError("invalid archive")
                with self.assertRaisesRegex(ValueError, "invalid archive"):
                    EVIDENCE["verify"](archive, root / "receipt", root / "cert", root, "base")
                self.assertEqual(len(calls), 2)
            self.assertEqual(list(root.iterdir()), [archive])

    def test_repository_cleanup_joins_before_boot_checks_and_falls_back_under_pressure(self):
        for parallel, failure in ((True, None), (True, 'unpack'), (True, 'cleanup'), (False, None)):
            with self.subTest(parallel=parallel, failure=failure), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                barrier = Barrier(2, timeout=5)
                finished = []

                def operation(name):
                    if parallel:
                        barrier.wait()
                    finished.append(name)
                    if name == failure:
                        raise OSError(name)

                def cleanup(repo):
                    self.assertEqual(repo, work / 'repo')
                    operation('cleanup')

                def unpack(command, check):
                    self.assertTrue(check)
                    self.assertEqual(command, ['umoci', 'raw', 'unpack', '--rootless', '--image',
                                               f'{work / "oci"}:candidate', work / 'bundle/rootfs'])
                    if not parallel:
                        self.assertEqual(finished, ['cleanup'])
                    operation('unpack')

                with patch.object(EVIDENCE['native_oci'], 'can_overlap', return_value=parallel), \
                        patch.object(EVIDENCE['shutil'], 'rmtree', side_effect=cleanup), \
                        patch.object(EVIDENCE['subprocess'], 'run', side_effect=unpack):
                    if failure:
                        with self.assertRaisesRegex(OSError, failure):
                            EVIDENCE['unpack_after_import'](work, 'base')
                    else:
                        self.assertEqual(EVIDENCE['unpack_after_import'](work, 'base'), work / 'bundle/rootfs')
                self.assertCountEqual(finished, ['cleanup', 'unpack'])

    def test_camera_root_stays_in_private_scratch_and_only_comes_from_base(self):
        keep = EVIDENCE["keep_camera_root"]
        with tempfile.TemporaryDirectory() as temp:
            scratch = Path(temp).resolve() / "scratch"
            unpacked = scratch / "bundle/rootfs"
            unpacked.mkdir(parents=True)
            destination = scratch / "camera-root"
            outside = scratch.parent / "outside"
            outside.mkdir()
            linked = scratch / "link"
            linked.symlink_to(unpacked)
            for invalid in (outside, linked):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    keep(invalid, scratch)
            destination.symlink_to(outside)
            with self.assertRaises(ValueError):
                keep(unpacked, scratch)
            destination.unlink()
            with self.assertRaisesRegex(ValueError, "verified base"):
                EVIDENCE["verify"](None, None, None, scratch, "update", retain_camera_root=True)
            inode = unpacked.stat().st_ino
            keep(unpacked, scratch)
            self.assertFalse(unpacked.exists())
            self.assertEqual(destination.stat().st_ino, inode)

    def test_qualify_only_the_exact_base_importer_in_isolation(self):
        verifier = EVIDENCE["verified_importer"]
        pin = json.loads((ROOT / "sources/dakota.json").read_text())
        lock = json.loads((ROOT / "sources/dakota-uki-verifier.json").read_text())
        with tempfile.TemporaryDirectory() as temp, patch.object(verifier.subprocess, "run") as run:
            root = Path(temp).resolve()
            path = root / "usr/bin/bootc"
            path.parent.mkdir(parents=True)
            binary = root / "other"
            binary.write_bytes(b"fixture")
            path.symlink_to(binary)
            with self.assertRaisesRegex(ValueError, "regular"):
                verifier.check_root(root, pin, lock)
            path.unlink()
            binary.rename(path)
            with self.assertRaisesRegex(ValueError, "hash"):
                verifier.check_root(root, pin, lock)
            lock["bootcSha256"] = OCI.sha256(path)
            for key in ("sourceImage", "sourceDigest", "sourceRevision", "architecture", "kernelRelease"):
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "lock"):
                    verifier.check_root(root, pin, {**lock, key: "changed"})
            run.assert_not_called()
            run.return_value.returncode = 0
            run.return_value.stdout = b"bootc 0.0.0"
            with self.assertRaisesRegex(ValueError, "version"):
                verifier.check_root(root, pin, lock)
            run.return_value.stdout = lock["bootcVersion"].encode()
            verifier.check_root(root, pin, lock)
            command = run.call_args.args[0]
            self.assertEqual(command[-4:], ["--rootfs", str(root), "/usr/bin/bootc", "--version"])
            self.assertTrue({"--network=none", "--read-only", "--cap-drop=all",
                             "--security-opt=no-new-privileges"} <= set(command))

    def test_fwupd_requires_the_unpacked_dakota_shim(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shim = root / "usr/lib/dakota/secure-boot/shimx64.efi"
            link = root / "usr/libexec/fwupd/efi/shimx64.efi.signed"
            shim.parent.mkdir(parents=True)
            link.parent.mkdir(parents=True)
            check = EVIDENCE["check_fwupd_shim"]
            link.symlink_to("../../../lib/dakota/secure-boot/shimx64.efi")
            with self.assertRaisesRegex(ValueError, "fwupd shim"):
                check(root)
            shim.write_bytes(b"vendor shim")
            check(root)
            link.unlink()
            link.with_name("fwupdx64.efi.signed").write_bytes(b"updater")
            link.symlink_to("fwupdx64.efi.signed")
            with self.assertRaisesRegex(ValueError, "fwupd shim"):
                check(root)

    def test_boot_inputs_reject_a_uki_or_missing_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            files = [
                "usr/lib/modules/7.3.6/vmlinuz",
                "usr/lib/modules/7.3.6/initramfs.img",
                "usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed",
                "usr/libexec/fwupd/efi/fwupdx64.efi.signed",
                "usr/lib/dakota/secure-boot/dakota-secure-boot.der",
            ]
            for file in files:
                path = root / file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            self.assertEqual(BOOT_INPUTS(root), tuple(root / file for file in files))
            uki = root / "boot/EFI/Linux/wrong.efi"
            uki.parent.mkdir(parents=True)
            uki.touch()
            with self.assertRaisesRegex(ValueError, "no UKI"):
                BOOT_INPUTS(root)
            uki.unlink()
            for file in files[1:]:
                (root / file).unlink()
                with self.subTest(missing=file), self.assertRaisesRegex(ValueError, "regular file"):
                    BOOT_INPUTS(root)
                (root / file).touch()

    def test_host_importer_uses_only_the_primary_publication_pin_before_execution(self):
        verifier = EVIDENCE["host_importer"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "bootc"
            path.write_bytes(b"host fixture")
            pin = dict(bootcVersion="bootc test", architecture="x86_64", bootcSha256=OCI.sha256(path))
            with (patch.object(verifier.json, "loads", return_value=pin),
                  patch.object(verifier.shutil, "which", return_value=str(path)) as which,
                  patch.object(verifier.platform, "machine", return_value="x86_64") as arch,
                  patch.object(verifier.subprocess, "check_output") as version):
                which.return_value = None
                with self.assertRaisesRegex(ValueError, "Missing"):
                    verifier.checked_bootc()
                which.return_value = str(path)
                arch.return_value = "aarch64"
                with self.assertRaisesRegex(ValueError, "architecture"):
                    verifier.checked_bootc()
                arch.return_value = "x86_64"
                path.write_bytes(b"another build")
                pin["additionalBootcSha256"] = [OCI.sha256(path)]
                with self.assertRaisesRegex(ValueError, "primary"):
                    verifier.checked_bootc()
                version.assert_not_called()
                path.write_bytes(b"host fixture")
                version.return_value = "bootc other"
                with self.assertRaisesRegex(ValueError, "version"):
                    verifier.checked_bootc()
                version.return_value = "bootc test\n"
                self.assertEqual(verifier.checked_bootc(), (path, pin["bootcSha256"], "bootc test"))
                self.assertEqual(version.call_args.args[0], [path, "--version"])

    def test_stock_manifest_may_omit_the_body_media_type(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "stock.oci.tar"
            config = encoded({"rootfs": {"type": "layers", "diff_ids": []}})
            config_descriptor = descriptor(config, CONFIG)
            manifest = encoded({"schemaVersion": 2, "config": config_descriptor, "layers": []})
            manifest_descriptor = descriptor(manifest, OCI.MANIFEST)
            manifest_path = "blobs/sha256/" + manifest_descriptor["digest"][7:]
            with tarfile.open(archive, "w") as output:
                for name, data in {
                    "oci-layout": encoded({"imageLayoutVersion": "1.0.0"}),
                    "index.json": encoded({"manifests": [manifest_descriptor]}),
                    manifest_path: manifest,
                    "blobs/sha256/" + config_descriptor["digest"][7:]: config,
                }.items():
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    output.addfile(member, io.BytesIO(data))
            with self.assertRaisesRegex(ValueError, "Unsupported OCI image manifest"):
                OCI.NativeImage(archive)
            exported = root / "layout"
            OCI.extract_layout(archive, exported)
            self.assertEqual((exported / manifest_path).read_bytes(), manifest)
            self.assertIn(manifest_descriptor["digest"].encode(), (exported / "index.json").read_bytes())


if __name__ == "__main__":
    unittest.main()
