"""Test that Type #1 receipts require the intended boot files and VM observations."""
import io
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = runpy.run_path(str(ROOT / "scripts/dakota/type1-evidence.py"))
BOOT_INPUTS = EVIDENCE["boot_inputs"]
OCI = EVIDENCE["oci"]

from native_oci import CONFIG, descriptor, encoded


class Type1BootTests(unittest.TestCase):
    def test_unpacked_password_manager_files_require_exact_modes_contents_and_paths(self):
        check = EVIDENCE["native_layer"].check_password_manager
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            files = {"usr/libexec/finite/password-manager-setup": 0o755, "usr/lib/tmpfiles.d/finite-state.conf": 0o644}
            for name, mode in files.items():
                target = root / name
                target.parent.mkdir(parents=True)
                target.write_bytes((ROOT / "files/system" / name).read_bytes())
                target.chmod(mode)
            check(root)
            for name, mode in files.items():
                with self.subTest(name=name):
                    target = root / name
                    original = target.read_bytes()
                    target.chmod(mode | 0o002)
                    with self.assertRaisesRegex(ValueError, "password-manager"):
                        check(root)
                    target.chmod(mode)
                    target.write_bytes(b"changed")
                    with self.assertRaisesRegex(ValueError, "password-manager"):
                        check(root)
                    target.unlink()
                    target.symlink_to(ROOT / "files/system" / name)
                    with self.assertRaisesRegex(ValueError, "password-manager"):
                        check(root)
                    target.unlink()
                    target.write_bytes(original)
                    target.chmod(mode)

    def test_boot_inputs_reject_a_uki_or_missing_initramfs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            files = [
                "usr/lib/modules/7.3.6/vmlinuz",
                "usr/lib/modules/7.3.6/initramfs.img",
                "usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed",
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
            (root / files[1]).unlink()
            with self.assertRaisesRegex(ValueError, "regular file"):
                BOOT_INPUTS(root)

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
