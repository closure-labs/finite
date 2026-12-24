"""Exercise the validation-only Dakota input checkpoint on small fixtures."""
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
CHECKPOINT = runpy.run_path(str(ROOT / "scripts/dakota/prepared-inputs.py"))
CONTEXT = {"GITHUB_REPOSITORY": "closure-labs/finite", "GITHUB_SHA": "1" * 40,
           "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "2"}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PreparedInputs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in CHECKPOINT["FILES"]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        pin = json.loads((ROOT / "sources/dakota.json").read_bytes())
        base = pin["nativeDigest"]
        update = pin["update"]["nativeDigest"]
        self.write_json("pilot/inputs.json", {"schema": 1, "sourceRevision": CONTEXT["GITHUB_SHA"],
                                             "runId": "42", "runAttempt": "2",
                                             "baseManifest": base, "updateManifest": update})
        self.finite = pin["nativeImage"] == "ghcr.io/closure-labs/finite"
        if self.finite:
            (self.root / "base.oci.tar").write_bytes(b"candidate")
        self.write_json("pilot/integrity.json", {"manifestDigest": base, "vendorManifestDigest": pin["digest"],
                                                 "archiveSha256": hashlib.sha256(b"candidate").hexdigest()})
        self.write_json("iso-update-integrity.json", {"manifestDigest": update, "vendorManifestDigest": pin["update"]["digest"],
                                                     "archiveSha256": sha256(self.root / "update.oci.tar")})
        iso = self.root / "pilot/iso/dakota-live.iso"
        self.write_json("pilot/iso/iso-integrity.json", {
            "nixPayloadSha256": sha256(self.root / "nix-provisioning.tar.gz"),
            "foundationRevision": json.loads((ROOT / "sources/foundation.json").read_bytes())["rev"],
            "foundationArchiveSha256": "a" * 64,
            "imageOrigin": pin["nativeImage"] + "@" + pin["nativeDigest"],
            "upstream": {"installerRevision": pin["installerRevision"], "baseDigest": pin["digest"]},
            "validationOnly": True, "manifestDigest": base, "isoSha256": sha256(iso),
            "isoBytes": iso.stat().st_size, "type1IntegritySha256": sha256(self.root / "pilot/integrity.json"),
        })

    def test_forward_archive_matches_input_and_only_appears_on_finite(self):
        archive = self.root / "base.oci.tar"
        archive.write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            self.seal()
        archive.write_bytes(b"candidate")
        inventory = CHECKPOINT["inventory"](self.root, False, finite=True)
        self.assertEqual(inventory[archive.name]["sha256"], sha256(archive))
        with self.assertRaises(ValueError):
            CHECKPOINT["inventory"](self.root, False, finite=False)
        archive.unlink()
        with self.assertRaises(ValueError):
            CHECKPOINT["inventory"](self.root, False, finite=True)

    def test_requires_pinned_native_origin_and_installer_before_sealing(self):
        name = "pilot/iso/iso-integrity.json"
        receipt = json.loads((self.root / name).read_text())
        upstream = receipt["upstream"]
        image = receipt["imageOrigin"].split("@")[0]
        for fields in ({"imageOrigin": image + ":stable"},
                       {"imageOrigin": image + "@" + upstream["baseDigest"]},
                       {"upstream": upstream | {"installerRevision": "0" * 40}},
                       {"upstream": upstream | {"baseDigest": receipt["manifestDigest"]}}):
            with self.subTest(fields=fields):
                self.write_json(name, receipt | fields)
                with self.assertRaises(ValueError):
                    self.seal()

    def test_embedded_nix_must_match_uki_input_before_sealing(self):
        name = "pilot/iso/iso-integrity.json"
        receipt = json.loads((self.root / name).read_text())
        del receipt["nixPayloadSha256"]
        for fields in ({}, {"nixPayloadSha256": "a" * 64}):
            self.write_json(name, receipt | fields)
            with self.assertRaisesRegex(ValueError, "provisioning receipts"):
                self.seal()

    def test_requires_pinned_foundation_and_archive_before_sealing(self):
        name = "pilot/iso/iso-integrity.json"
        receipt = json.loads((self.root / name).read_text())
        for key, value in (("foundationRevision", "0" * 40), ("foundationRevision", None),
                           ("foundationArchiveSha256", None), ("foundationArchiveSha256", False),
                           ("foundationArchiveSha256", "0" * 63), ("foundationArchiveSha256", "z" * 64)):
            bad = dict(receipt)
            if value is None:
                del bad[key]
            else:
                bad[key] = value
            self.write_json(name, bad)
            with self.subTest(field=key, value=value), self.assertRaisesRegex(ValueError, "Foundation"):
                self.seal()

    def test_archive_digest_cannot_change_after_preparation(self):
        self.seal()
        name = "pilot/iso/iso-integrity.json"
        receipt = json.loads((self.root / name).read_text())
        self.write_json(name, receipt | {"foundationArchiveSha256": "b" * 64})
        with self.assertRaisesRegex(ValueError, "differs"):
            self.verify()

    def write_json(self, name, value):
        (self.root / name).write_text(json.dumps(value))

    def seal(self):
        CHECKPOINT["seal"](self.root, CONTEXT)
        self.receipt_sha256 = sha256(self.root / CHECKPOINT["RECEIPT"])

    def verify(self, context=CONTEXT, attempt="2"):
        CHECKPOINT["verify"](self.root, context, attempt, self.receipt_sha256)

    def test_records_exact_validation_inputs(self):
        self.seal()
        self.verify()
        receipt = json.loads((self.root / CHECKPOINT["RECEIPT"]).read_text())
        self.assertIs(receipt["validationOnly"], True)
        expected = CHECKPOINT["FILES"] | ({"base.oci.tar"} if self.finite else set())
        self.assertEqual(set(receipt["files"]), expected)
        self.assertEqual(receipt["files"]["update.oci.tar"], {"sha256": sha256(self.root / "update.oci.tar"),
                                                            "bytes": (self.root / "update.oci.tar").stat().st_size})
        with self.assertRaisesRegex(ValueError, "Unexpected member"):
            CHECKPOINT["seal"](self.root, CONTEXT)

    def test_rejects_a_different_repository_revision_run_or_attempt(self):
        self.seal()
        for key, value in [("GITHUB_REPOSITORY", "other/finite"), ("GITHUB_SHA", "2" * 40),
                           ("GITHUB_RUN_ID", "43"), ("GITHUB_RUN_ATTEMPT", "1")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.verify({**CONTEXT, key: value})

    def test_same_run_retry_keeps_the_producing_attempt(self):
        self.seal()
        retry = {**CONTEXT, "GITHUB_RUN_ATTEMPT": "3"}
        self.verify(retry)
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.verify(retry, attempt="3")
        with self.assertRaisesRegex(ValueError, "producer outputs"):
            self.verify(retry, attempt="4")
        self.assertEqual(sha256(self.root / CHECKPOINT["RECEIPT"]), self.receipt_sha256)

    def test_rejects_receipt_bytes_different_from_the_job_output(self):
        self.seal()
        receipt = self.root / CHECKPOINT["RECEIPT"]
        receipt.write_bytes(receipt.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.verify()

    def test_rejects_inputs_changed_after_preparation(self):
        self.seal()
        for name in ["update.oci.tar", "nix-provisioning.tar.gz", "pilot/iso/dakota-live.iso",
                     "pilot/pilot.pem"]:
            with self.subTest(name=name):
                path = self.root / name
                earlier = path.read_bytes()
                path.write_bytes(earlier[::-1])
                with self.assertRaisesRegex(ValueError, "differ"):
                    self.verify()
                path.write_bytes(earlier)

    def test_rejects_extra_missing_or_linked_members(self):
        self.seal()
        extra = self.root / "guest-recovery.txt"
        extra.write_text("unexpected")
        with self.assertRaisesRegex(ValueError, "Unexpected member"):
            self.verify()
        extra.unlink()
        certificate = self.root / "pilot/pilot.pem"
        certificate.unlink()
        with self.assertRaisesRegex(ValueError, "Missing member"):
            self.verify()
        certificate.symlink_to("pilot.cer")
        with self.assertRaisesRegex(ValueError, "Unexpected member"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
