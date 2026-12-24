"""Test that Type #1 receipts require the intended boot files and VM observations."""
import io
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = runpy.run_path(str(ROOT / "scripts/dakota/type1-evidence.py"))
BOOT_INPUTS = EVIDENCE["boot_inputs"]
OCI = EVIDENCE["oci"]

from native_oci import CONFIG, descriptor, encoded


class Type1BootTests(unittest.TestCase):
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

                def changed(*args, **kwargs):
                    path.write_bytes(b"changed in use")
                    return "bootc test"

                version.side_effect = changed
                with self.assertRaisesRegex(ValueError, "changed"):
                    verifier.checked_bootc()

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
