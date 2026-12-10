"""Test that Type #1 receipts require the intended boot files and VM observations."""
from pathlib import Path
import runpy
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
BOOT_INPUTS = runpy.run_path(str(ROOT / "scripts/dakota/type1-evidence.py"))["boot_inputs"]
VALID_RECEIPT = runpy.run_path(str(ROOT / "scripts/dakota/qualify.py"))["valid_receipt"]


class Type1BootTests(unittest.TestCase):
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

    def test_receipt_requires_enforcing_type1_boot(self):
        verity = "a" * 128
        observed = {
            "schema": 1, "provider": "determinate", "rootVerity": verity,
            "firstBoot": True, "secureBoot": True, "persistentStore": True, "ordinaryUsers": 2,
            "coldSubstitutions": True, "sandboxBuilds": True, "bootloader": "systemd",
            "bootType": "Bls", "missingVerityAllowed": False,
            "runtime": "/nix/store/" + "a" * 32 + "-determinate-nix-3.24.5",
            "bootID": "a" * 36,
        }
        self.assertTrue(VALID_RECEIPT(observed, verity, True))
        for key, value in (("bootType", "Uki"), ("bootloader", None),
                           ("missingVerityAllowed", True), ("secureBoot", False),
                           ("rootVerity", "b" * 128)):
            with self.subTest(key=key):
                self.assertFalse(VALID_RECEIPT({**observed, key: value}, verity, True))


if __name__ == "__main__":
    unittest.main()
