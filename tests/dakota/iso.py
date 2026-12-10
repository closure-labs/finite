"""Validate receipts and guest delivery for Dakota ISO qualification."""
import base64
from pathlib import Path
import runpy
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

    def test_guest_programs_and_long_systemd_ids_round_trip_through_smbios(self):
        scripts = ROOT / "scripts/dakota"
        program = (scripts / "qualify-iso-phase.sh").read_bytes()
        observer = (scripts / "qualify-dakota-iso-guest.sh").read_bytes()
        args = HARNESS["credentials"](program.decode(), "/usr/bin/bash %d/finite-dakota-qa tpm",
                                      {"finite-dakota-observer": observer.decode()})
        self.assertEqual(args[::2], ["-smbios"] * 5)
        prefix = "type=11,value=io.systemd.credential.binary:"
        credentials = {}
        for value in args[1::2]:
            self.assertTrue(value.startswith(prefix))
            name, encoded = value.removeprefix(prefix).split("=", 1)
            credentials[name] = base64.b64decode(encoded, validate=True)
        unit_id = "systemd.extra-unit.finite-dakota-iso.service"
        self.assertGreater(len(f"opt/io.systemd.credentials/{unit_id}"), 55)
        self.assertIn(b"LoadCredential=finite-dakota-observer\n", credentials[unit_id])
        self.assertIn(b"ExecStart=/usr/bin/bash %d/finite-dakota-qa tpm\n", credentials[unit_id])
        for target in ("graphical", "multi-user"):
            self.assertEqual(credentials[f"systemd.unit-dropin.{target}.target"],
                             b"[Unit]\nWants=finite-dakota-iso.service\n")
        self.assertEqual(credentials["finite-dakota-qa"], program)
        self.assertEqual(credentials["finite-dakota-observer"], observer)

    def test_requires_the_stock_recovery_key_format(self):
        key = "-".join(["cbdefghi"] * 8)
        self.assertEqual(HARNESS["private_recovery"]({"recoveryKey": key}), key)
        with self.assertRaisesRegex(ValueError, "valid Dakota recovery"):
            HARNESS["private_recovery"]({"recoveryKey": "placeholder"})


if __name__ == "__main__":
    unittest.main()
