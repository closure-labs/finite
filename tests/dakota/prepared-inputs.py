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
        nix() {
            if [[ $* == *scripts/dakota/home-tools.nix* ]]; then
                [[ -f kit.finished && $* == *"--out-link $work/foundation-home-tools"* ]]
                # Simulate a cold Home build that outlasts both archive tasks.
                if [[ $FAIL != fetch-base ]]; then
                    meet foundation base finished
                    meet foundation fetch-update finished
                fi
                finish foundation
            elif [[ $* == *scanner-tools ]]; then
                [[ -f foundation.finished && -f base.finished && -f fetch-update.finished ]] || return 90
                finish scanner || return
                echo "$PWD"
            else
                echo "$PWD"
            fi
        }
        openssl() { touch "$7"; finish certificate; }
        modinfo() {
            case "$2" in
                name) echo intel_cvs ;;
                sig_hashalgo) echo sha512 ;;
                signer) echo 'Finite IPU7 camera 1234' ;;
                *) return 93 ;;
            esac
        }
        find() {
            if [[ $1 == "$work/camera-root" ]]; then
                # Verification must be able to run through the private build.
                [[ -f library.finished && ! -f update.finished ]]
                meet release-root update
            else
                # Final cleanup must drain workers even on a foreground error.
                [[ ! -f kit.started || -f kit.finished ]]
                [[ ! -f foundation.started || -f foundation.finished ]]
                [[ ! -f fetch-update.started || -f fetch-update.finished ]]
                [[ ! -f update.started || -f update.finished ]]
            fi
            command find "$@"
        }
        meet() {
            touch "$1.started"
            for ((i=0; i<200; i++)); do
                if [[ -f $2.${3:-started} ]]; then return; fi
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
                */prepare-kit.sh) meet kit fetch-base; mkdir -p "$2/xps9350-webcam"; finish kit ;;
                */upstream.sh)
                    [[ -f importer.finished && ! -e $4 ]]
                    if [[ $2 == base ]]; then meet fetch-base kit; else meet fetch-update base; fi
                    echo "$2" > "$4"
                    finish "fetch-$2" ;;
                */ci-kernel.sh)
                    [[ -f $2/from-base && -f base.finished && -f scan.finished ]]
                    [[ $3 == "$work/camera-build" && $(stat -c %a "$3") == 700 ]]
                    touch "$3/intel_cvs.ko" "$3/sign-file"
                    finish kernel ;;
                */ci-libcamera.sh)
                    [[ -f $2/from-base && -f $3/intel_cvs.ko && -f kernel.finished ]]
                    touch "$3/libcamera.so.0.8"
                    finish library ;;
                */build-dakota-iso.sh)
                    [[ ! -e $work/camera-root && ! -e $work/camera-build && -f signed-test.finished ]]
                    [[ $FINITE_NAMI_SNAPSHOT == "$work/foundation-home-tools/share/finite/nami-catalog" ]]
                    finish iso ;;
                *) return 91 ;;
            esac
        }
        python3() {
            case "$1" in
                */host_importer.py) finish importer ;;
                */native_layer.py) cp "$5" "$7" ;;
                */type1-evidence.py)
                    [[ $(<"$5") == "$3" ]]
                    if [[ $3 == base ]]; then
                        meet base fetch-update
                        [[ ${12} == --retain-camera-root ]]
                        mkdir "${11}/camera-root"
                        touch "${11}/camera-root/from-base"
                    else
                        [[ $# == 11 && -f base.finished && -f fetch-update.finished && -f scanner.finished ]]
                        meet update scan
                        if [[ $FAIL != scan && $FAIL != kernel && $FAIL != library ]]; then
                            meet update release-root
                        fi
                    fi
                    echo '{}' > "$7"
                    echo certificate > "$9"
                    if [[ $FAIL == mismatch && $3 == update ]]; then echo changed > "$9"; fi
                    finish "$3" ;;
                */dakota_security.py)
                    [[ -f scanner.finished && -f base.finished && $(<"$4") == base ]]
                    meet scan update
                    finish scan ;;
                -IB)
                    case "$2" in
                        */camera-signing.py)
                            [[ $3 == sign && $4 == "$work/camera-build" && ! -e $work/camera-root ]]
                            [[ -f update.finished && -f certificate.finished && -f library.finished ]]
                            touch "$4/finite-ipu7.der"
                            finish camera ;;
                        */webcam-signing.py)
                            [[ -f camera.finished && -f $3/intel_cvs.ko && -f $3/finite-ipu7.der ]]
                            [[ -f $3/libcamera.so.0.8 && ! -e $3/sign-file ]]
                            finish signed-test ;;
                        */webcam-kernel.py|*/webcam-mok.py) finish webcam ;;
                        *) return 94 ;;
                    esac ;;
                */prepared-inputs.py) [[ $2 == seal ]]; touch "$3/prepared-inputs.json"; finish seal ;;
                *) return 92 ;;
            esac
        }
        source "$1" prepare
    """

    def test_standalone_camera_build_still_signs_and_installs_only_kit_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            image = root / "base.tar"
            image.touch()
            tree = root / "base"
            tree.mkdir()
            driver = ROOT / "scripts/dakota/xps9350-webcam/build-camera.sh"
            shutil.copyfile(driver, root / "build-camera.sh")
            (root / "ci-kernel.sh").write_text('touch "$2/intel_cvs.ko" "$2/sign-file"')
            (root / "ci-libcamera.sh").write_text('touch "$2/libcamera.so.0.8"')
            (root / "camera-signing.py").write_text(
                "from pathlib import Path\nimport sys\n"
                "assert sys.argv[1] == 'sign'\n"
                "stage = Path(sys.argv[2])\n"
                "assert (stage/'sign-file').is_file() and (stage/'libcamera.so.0.8').is_file()\n"
                "(stage/'finite-ipu7.der').touch()\n")
            command = """
                modinfo() {
                    case "$2" in
                        name) echo intel_cvs ;;
                        sig_hashalgo) echo sha512 ;;
                        signer) echo 'Finite IPU7 camera 1234' ;;
                    esac
                }
                export -f modinfo
                bash build-camera.sh "$@"
            """
            for args in ((image,), ("--verified-root", tree)):
                kit = root / f"kit-{len(args)}"
                kit.mkdir()
                result = subprocess.run(["bash", "-c", command, "test", *args, kit], cwd=root,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual({file.name for file in kit.iterdir()},
                                 {"intel_cvs.ko", "libcamera.so.0.8", "finite-ipu7.der"})

    def test_overlaps_only_independent_work_and_checks_each_exit(self):
        for failure in ("", "importer", "kit", "foundation", "fetch-base", "base", "fetch-update", "scanner", "update",
                        "scan", "mismatch", "kernel", "library", "camera", "signed-test"):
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
                unsigned = failure in ("", "update", "mismatch", "kernel", "library", "camera", "signed-test")
                signed = failure in ("", "camera", "signed-test")
                for stage, ran in (("webcam", unsigned), ("kernel", unsigned),
                                   ("library", unsigned and failure != "kernel"),
                                   ("certificate", signed), ("camera", signed),
                                   ("signed-test", signed and failure != "camera"),
                                   ("iso", not failure), ("seal", not failure)):
                    self.assertEqual((root / f"{stage}.finished").exists(), ran, stage)
                self.assertEqual((root / "finite-dakota-prepared").exists(), not failure)
                self.assertEqual((root / "kit.finished").exists(), failure != "importer")
                scanner = failure not in ("importer", "kit", "foundation", "fetch-base", "base", "fetch-update")
                self.assertEqual((root / "scanner.finished").exists(), scanner)
                self.assertEqual((root / "scan.finished").exists(), scanner and failure != "scanner")


class PreparedInputs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "finite-dakota-prepared"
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
        # Small but real OCI tar members, including one repeated layer.
        for name, receipt in (("base.oci.tar", "pilot/integrity.json"),
                              ("update.oci.tar", "iso-update-integrity.json")):
            StockArchives.archive(self.root / name, [b"shared" * 1024, name.encode()])
            info = json.loads((self.root / receipt).read_bytes())
            self.write_json(receipt, dict(info, archiveSha256=sha256(self.root / name)))
        media = "pilot/iso/iso-integrity.json"
        info = json.loads((self.root / media).read_bytes())
        self.write_json(media, dict(info, type1IntegritySha256=sha256(self.root / "pilot/integrity.json")))
        CHECKPOINT["seal"](self.root, CONTEXT)
        workflow = yaml.safe_load((ROOT / ".github/workflows/dakota-pilot.yml").read_text())["jobs"]
        prepare = workflow["prepare"]
        uploads = {step["id"]: step["with"] for step in prepare["steps"]
                   if "id" in step and "actions/upload-artifact@" in step.get("uses", "")}
        original = sha256(self.root / CHECKPOINT["ISO"])
        env = dict(os.environ | CONTEXT, FINITE_DAKOTA_PREPARED_ATTEMPT="2", GITHUB_RUN_ATTEMPT="3",
                   FINITE_DAKOTA_ISO_SHA256=original,
                   FINITE_DAKOTA_PREPARED_RECEIPT_SHA256=sha256(self.root / CHECKPOINT["RECEIPT"]))
        pack, = [step["run"] for step in prepare["steps"] if "prepared-inputs.py pack" in step.get("run", "")]
        subprocess.run(["bash", "-ec", pack], cwd=ROOT,
                       env=dict(os.environ | CONTEXT, RUNNER_TEMP=str(self.root.parent)), check=True)
        self.assertFalse((self.root / CHECKPOINT["ISO"]).exists())
        for role in ("stock", "uki", "package"):
            with self.subTest(role=role), tempfile.TemporaryDirectory() as directory:
                folder = Path(directory)
                download, = [step["with"] for step in workflow[role]["steps"] if "artifact-ids" in step.get("with", {})]
                self.assertIs(download["merge-multiple"], True)
                self.assertEqual(download["digest-mismatch"], "error")
                for reference in download["artifact-ids"].split(","):
                    key = reference.removeprefix("${{ needs.prepare.outputs.").removesuffix(" }}")
                    upload = uploads[prepare["outputs"][key].split(".")[1]]
                    if key == "iso-id":
                        self.assertEqual(role, "stock")
                        self.assertIs(upload["archive"], False)
                        self.assertEqual(upload["retention-days"], 7)
                        path = upload["path"].replace("${{ runner.temp }}", str(self.root.parent))
                        path = path.replace("${{ github.run_id }}", "42").replace("${{ github.run_attempt }}", "2")
                        shutil.copyfile(path, folder / Path(path).name)
                        continue
                    self.assertEqual(upload["retention-days"], 3)
                    for pattern in upload["path"].splitlines():
                        for source in self.root.glob(pattern.removeprefix("${{ runner.temp }}/finite-dakota-prepared/")):
                            dest = folder / source.relative_to(self.root)
                            (shutil.copytree if source.is_dir() else shutil.copyfile)(source, dest)
                command = [sys.executable, ROOT / "scripts/dakota/prepared-inputs.py", "verify-" + role, folder]
                if role == "stock":
                    raw = folder / "finite-42-2.iso"
                    self.assertEqual(sha256(raw), original)
                    self.assertTrue((folder / "update.oci.delta").is_file())
                    self.assertFalse((folder / "update.oci.tar").exists())
                    raw.rename(folder / "finite-42-3.iso")
                    self.assertNotEqual(subprocess.run(command, env=env, capture_output=True).returncode, 0)
                    (folder / "finite-42-3.iso").rename(raw)
                if role == "package":
                    for bad in ("", "a" * 64):
                        invalid = dict(env, FINITE_DAKOTA_ISO_SHA256=bad)
                        self.assertNotEqual(subprocess.run(command, env=invalid, capture_output=True).returncode, 0)
                result = subprocess.run(command, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                kit = folder / CHECKPOINT["KIT"]
                image = folder / CHECKPOINT["ISO"]
                self.assertEqual(kit.exists(), role == "uki")
                self.assertEqual(image.exists(), role == "stock")
                self.assertEqual(bool(list(folder.glob("*.oci.tar"))), role == "stock")
                if role == "uki":
                    self.assertEqual(result.stdout.strip(), sha256(kit))
                if role == "stock":
                    self.assertEqual(sha256(folder / "update.oci.tar"), sha256(self.root / "update.oci.tar"))
                    self.assertEqual(sha256(image), original)
                target = {"uki": kit, "stock": image, "package": folder / media}[role]
                target.write_bytes(b"modified")
                with self.assertRaisesRegex(ValueError, "differs"):
                    CHECKPOINT["verify"](folder, env, "2", env["FINITE_DAKOTA_PREPARED_RECEIPT_SHA256"], role)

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


class StockArchives(unittest.TestCase):
    transport = CHECKPOINT["stock_archives"]

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = self.root / "base.oci.tar"
        self.update = self.root / "update.oci.tar"
        self.delta = self.root / "update.oci.delta"

    @staticmethod
    def archive(path, contents):
        import io
        import tarfile
        with tarfile.open(path, "w") as tar:
            for index, data in enumerate(contents):
                member = tarfile.TarInfo("blobs/sha256/" + hashlib.sha256(data).hexdigest())
                member.size, member.mtime = len(data), index
                tar.addfile(member, io.BytesIO(data))

    def test_round_trip_preserves_headers_padding_and_reordered_blobs(self):
        a, b = b"a" * 4097, b"b" * (1024**2 + 7)
        self.archive(self.base, [a, b])
        for shared in ([], [b, a]):
            with self.subTest(blobs=len(shared)):
                self.archive(self.update, [b"unique", *shared, b"tail"])
                original = self.update.read_bytes()
                self.transport.pack(self.root)
                self.assertEqual(self.update.read_bytes(), original)
                overhead = self.transport.HEADER.size + len(shared) * self.transport.RANGE.size
                self.assertEqual(self.delta.stat().st_size, len(original) + overhead - sum(map(len, shared)))
                self.update.unlink()
                self.transport.restore(self.root)
                self.assertEqual(self.update.read_bytes(), original)
                self.assertFalse(self.delta.exists())

    def test_rejects_bad_header_ranges_and_literal_lengths_without_publishing(self):
        t = self.transport
        self.base.write_bytes(b"abcdefgh")
        header = t.HEADER.pack(t.MAGIC, 8, 8, 0)
        cases = [header[:-1], header + b"short", header + b"too much!", b"X" + header[1:] + bytes(8),
                 t.HEADER.pack(t.MAGIC, 7, 8, 0) + bytes(8), t.HEADER.pack(t.MAGIC, 8, t.MAX_PILOT + 1, 0),
                 t.HEADER.pack(t.MAGIC, 8, 8, t.MAX_RANGES + 1), t.HEADER.pack(t.MAGIC, 8, 8, 1)]
        for spans in ([(0, 0, 0)], [(0, 7, 2)], [(7, 0, 2)], [(2, 0, 3), (4, 3, 2)],
                      [(0, 2, 3), (3, 4, 2)], [(4, 0, 2), (0, 2, 2)]):
            cases.append(t.HEADER.pack(t.MAGIC, 8, 8, len(spans)) + b"".join(t.RANGE.pack(*s) for s in spans)
                         + bytes(8 - sum(s[2] for s in spans)))
        for index, data in enumerate(cases):
            with self.subTest(case=index):
                self.delta.write_bytes(data)
                with self.assertRaises(ValueError):
                    t.restore(self.root)
                self.assertEqual(self.delta.read_bytes(), data)
                self.assertFalse(self.update.exists())

    def test_refuses_existing_outputs_links_and_oversized_inputs(self):
        self.archive(self.base, [b"a"])
        self.archive(self.update, [b"b"])
        self.transport.pack(self.root)
        for operation in (self.transport.pack, self.transport.restore):
            with self.assertRaises(FileExistsError):
                operation(self.root)
        self.assertTrue(self.delta.exists())
        self.update.unlink()
        self.update.symlink_to(self.base)
        with self.assertRaises(FileExistsError):
            self.transport.restore(self.root)
        self.update.unlink()
        self.base.unlink()
        self.base.symlink_to(self.delta)
        with self.assertRaises(OSError):
            self.transport.restore(self.root)
        self.base.unlink()
        self.base.hardlink_to(self.delta)
        with self.assertRaisesRegex(ValueError, "regular"):
            self.transport.restore(self.root)
        self.base.unlink()
        self.base.write_bytes(b"a")
        with self.delta.open("wb") as stream:
            stream.truncate(self.transport.MAX_PILOT + 1)
        with self.assertRaisesRegex(ValueError, "bounded"):
            self.transport.restore(self.root)


if __name__ == "__main__":
    unittest.main()
