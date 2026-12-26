"""Exercise the validation-only Dakota input checkpoint on small fixtures."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
CHECKPOINT = runpy.run_path(str(ROOT / "scripts/dakota/prepared-inputs.py"))
CONTEXT = {"GITHUB_REPOSITORY": "closure-labs/finite", "GITHUB_SHA": "1" * 40,
           "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "2"}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class HostedPreparation(unittest.TestCase):
    # Run the hosted script with disposable inputs. Each pair must rendezvous
    # before proceeding, so serial execution fails without timing the build.
    command = """
        git() { echo "$GITHUB_SHA"; }
        nix() { echo "$PWD"; }
        openssl() { touch "$7"; }
        find() {
            # Cleanup must also drain workers on a foreground error.
            [[ ! -f kit.started || -f kit.finished ]]
            [[ ! -f scan.started || -f scan.finished ]]
            command find "$@"
        }
        meet() {
            touch "$1.started"
            for ((i=0; i<200; i++)); do
                if [[ -f $2.started ]]; then return; fi
                sleep 0.01
            done
            return 90
        }
        finish() {
            touch "$1.finished"
            [[ $FAIL != "$1" ]] || return 17
        }
        bash() {
            case "$1" in
                */prepare-kit.sh) meet kit fetch-base; mkdir "$2"; finish kit ;;
                */upstream.sh)
                    [[ -f importer.finished ]]
                    if [[ $2 == base ]]; then meet fetch-base kit; else meet fetch-update scan; fi
                    echo "$2" > "$4"
                    finish "fetch-$2" ;;
                */build-camera.sh) finish camera ;;
                */build-dakota-iso.sh) finish iso ;;
                *) return 91 ;;
            esac
        }
        python3() {
            case "$1" in
                */host_importer.py) finish importer ;;
                */native_layer.py) cp "$5" "$7" ;;
                */type1-evidence.py)
                    [[ $(<"$5") == "$3" ]]
                    echo '{}' > "$7"
                    echo certificate > "$9"
                    if [[ $FAIL == mismatch && $3 == update ]]; then echo changed > "$9"; fi
                    finish "$3" ;;
                */dakota_security.py)
                    [[ -f base.finished && $(<"$4") == base ]]
                    meet scan fetch-update
                    finish scan ;;
                -IB) finish webcam ;;
                */prepared-inputs.py) [[ $2 == seal ]]; touch "$3/prepared-inputs.json"; finish seal ;;
                *) return 92 ;;
            esac
        }
        source "$1" prepare
    """

    def test_overlaps_only_independent_work_and_checks_each_exit(self):
        for failure in ("", "importer", "kit", "fetch-base", "base", "fetch-update", "update", "scan", "mismatch"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                env = dict(os.environ | CONTEXT, RUNNER_TEMP=directory, GITHUB_OUTPUT=str(root / "outputs"),
                           GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="push", FAIL=failure,
                           GITHUB_REF="refs/heads/fix/dakota-qualification/test")
                result = subprocess.run(["bash", "-c", self.command, "test", ROOT / "scripts/dakota/qualify-hosted.sh"],
                                        env=env, cwd=root, timeout=10, capture_output=True, text=True)
                expected = {"": 0, "mismatch": 1}.get(failure, 17)
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertFalse(list(root.glob("finite-dakota.*")))
                for stage in ("webcam", "camera", "iso", "seal"):
                    self.assertEqual((root / f"{stage}.finished").exists(), not failure, stage)
                self.assertEqual((root / "finite-dakota-prepared").exists(), not failure)
                self.assertEqual((root / "kit.finished").exists(), failure != "importer")
                self.assertEqual((root / "scan.finished").exists(),
                                 failure not in ("importer", "kit", "fetch-base", "base"))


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

    def test_both_stock_archives_are_required_for_forward_switches(self):
        archive = self.root / "base.oci.tar"
        archive.write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            self.seal()
        archive.write_bytes(b"candidate")
        archive.unlink()
        with self.assertRaisesRegex(ValueError, "Missing member"):
            self.seal()

    def test_publication_limits_apply_before_the_vm_trials(self):
        for name, limit in (("pilot/iso/dakota-live.iso", CHECKPOINT["MAX_PILOT"]),
                            ("update.oci.tar", CHECKPOINT["MAX_PILOT"]),
                            ("nix-provisioning.tar.gz", CHECKPOINT["MAX_KIT"]),
                            ("pilot/iso/dakota-live.json", CHECKPOINT["MAX_EVIDENCE"])):
            path = self.root / name
            original = path.read_bytes()
            with path.open("wb") as stream:
                stream.truncate(limit + 1)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "oversized"):
                self.seal()
            path.write_bytes(original)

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
        # Stock jobs consume the ISO and both OCI archives.
        (self.root / CHECKPOINT["KIT"]).unlink()

    def verify(self, context=CONTEXT, attempt="2"):
        CHECKPOINT["verify"](self.root, context, attempt, self.receipt_sha256, "stock")

    def test_workflow_distributes_only_authenticated_inputs_for_each_job(self):
        CHECKPOINT["seal"](self.root, CONTEXT)
        workflow = yaml.safe_load((ROOT / ".github/workflows/dakota-pilot.yml").read_text())["jobs"]
        prepare = workflow["prepare"]
        uploads = {step["id"]: step["with"] for step in prepare["steps"]
                   if "id" in step and "actions/upload-artifact@" in step.get("uses", "")}
        env = dict(os.environ | CONTEXT, FINITE_DAKOTA_PREPARED_ATTEMPT="2", GITHUB_RUN_ATTEMPT="3",
                   FINITE_DAKOTA_PREPARED_RECEIPT_SHA256=sha256(self.root / CHECKPOINT["RECEIPT"]))
        for role in ("stock", "uki", "package"):
            with self.subTest(role=role), tempfile.TemporaryDirectory() as directory:
                folder = Path(directory)
                download, = [step["with"] for step in workflow[role]["steps"] if "artifact-ids" in step.get("with", {})]
                self.assertIs(download["merge-multiple"], True)
                self.assertEqual(download["digest-mismatch"], "error")
                for reference in download["artifact-ids"].split(","):
                    key = reference.removeprefix("${{ needs.prepare.outputs.").removesuffix(" }}")
                    upload = uploads[prepare["outputs"][key].split(".")[1]]
                    self.assertEqual(upload["retention-days"], 3)
                    for pattern in upload["path"].splitlines():
                        for source in self.root.glob(pattern.removeprefix("${{ runner.temp }}/finite-dakota-prepared/")):
                            dest = folder / source.relative_to(self.root)
                            (shutil.copytree if source.is_dir() else shutil.copyfile)(source, dest)
                command = [sys.executable, ROOT / "scripts/dakota/prepared-inputs.py", "verify-" + role, folder]
                result = subprocess.run(command, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                kit = folder / CHECKPOINT["KIT"]
                image = folder / "pilot/iso/dakota-live.iso"
                self.assertEqual(kit.exists(), role == "uki")
                self.assertEqual(image.exists(), role != "uki")
                self.assertEqual(bool(list(folder.glob("*.oci.tar"))), role == "stock")
                if role == "uki":
                    self.assertEqual(result.stdout.strip(), sha256(kit))
                target = kit if role == "uki" else image
                target.write_bytes(b"modified")
                self.assertNotEqual(subprocess.run(command, env=env, capture_output=True).returncode, 0)

    def test_records_exact_validation_inputs(self):
        self.seal()
        self.verify()
        receipt = json.loads((self.root / CHECKPOINT["RECEIPT"]).read_text())
        self.assertIs(receipt["validationOnly"], True)
        self.assertEqual(set(receipt["files"]), CHECKPOINT["FILES"])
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
        for name in ["update.oci.tar", "base.oci.tar", "pilot/iso/dakota-live.iso",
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
