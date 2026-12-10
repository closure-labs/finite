"""Validate receipts and guest delivery for Dakota ISO qualification."""
from pathlib import Path
import runpy
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HARNESS = runpy.run_path(str(ROOT / "scripts/dakota/qualify-dakota-iso.py"))


class DakotaIsoTests(unittest.TestCase):
    def test_requires_the_exact_kernel_and_active_shim(self):
        expected = {
            "manifestDigest": "sha256:" + "a" * 64,
            "bootableRootDigest": "b" * 128,
            "certificateDerSha256": "c" * 64,
            "bootFiles": {
                "usr/lib/modules/7.3.6/vmlinuz": "d" * 64,
                "usr/lib/modules/7.3.6/initramfs.img": "e" * 64,
                "usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed": "f" * 64,
            },
        }
        boot = {
            "manifestDigest": expected["manifestDigest"], "rootVerity": expected["bootableRootDigest"],
            "secureBoot": True, "shimValidated": True, "mokEnrolled": True,
            "missingVerityAllowed": False, "bootType": "Bls",
            "bootFiles": {
                "kernelSha256": "d" * 64, "initrdSha256": "e" * 64,
                "loaderSha256": "f" * 64, "certificateDerSha256": "c" * 64,
            },
        }
        HARNESS["validate"](boot, expected)
        with self.assertRaisesRegex(ValueError, "boot file"):
            HARNESS["validate"]({**boot, "bootFiles": {**boot["bootFiles"], "initrdSha256": "0" * 64}}, expected)
        with self.assertRaisesRegex(ValueError, "Secure Boot"):
            HARNESS["validate"]({**boot, "shimValidated": False}, expected)

    def test_guest_programs_are_loaded_as_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            args = HARNESS["credentials"](directory, "echo guest", "/usr/bin/bash %d/finite-dakota-qa tpm",
                                          {"finite-dakota-observer": "echo observer"})
            self.assertEqual(args.count("-fw_cfg"), 5)
            unit = (directory / "systemd.extra-unit.finite-dakota-iso.service").read_text()
            self.assertIn("LoadCredential=finite-dakota-observer\n", unit)
            self.assertIn("ExecStart=/usr/bin/bash %d/finite-dakota-qa tpm\n", unit)
            self.assertEqual((directory / "finite-dakota-observer").read_text(), "echo observer")

    def test_requires_the_stock_recovery_key_format(self):
        key = "-".join(["cbdefghi"] * 8)
        self.assertEqual(HARNESS["private_recovery"]({"recoveryKey": key}), key)
        with self.assertRaisesRegex(ValueError, "valid Dakota recovery"):
            HARNESS["private_recovery"]({"recoveryKey": "placeholder"})


if __name__ == "__main__":
    unittest.main()
