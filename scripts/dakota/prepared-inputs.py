#!/usr/bin/env python3
"""Bind Dakota validation inputs to their original producer in this run."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci"))
from dakota_provider_evidence import foundation_revision, validate_foundation_media


RECEIPT = "prepared-inputs.json"
FILES = frozenset({
    "iso-update-integrity.json",
    "pilot/inputs.json",
    "pilot/integrity.json",
    "pilot/iso/dakota-live.iso",
    "pilot/iso/dakota-live.json",
    "pilot/iso/dakota-live.repart.json",
    "pilot/iso/iso-integrity.json",
    "nix-provisioning.tar.gz",
    "pilot/pilot.cer",
    "pilot/pilot.pem",
    "update.oci.tar",
})
DIRECTORIES = {"pilot", "pilot/iso"}


def producer(environment):
    repository = environment.get("GITHUB_REPOSITORY", "")
    revision = environment.get("GITHUB_SHA", "")
    run = environment.get("GITHUB_RUN_ID", "")
    attempt = environment.get("GITHUB_RUN_ATTEMPT", "")
    if (repository != "closure-labs/finite" or not re.fullmatch(r"[0-9a-f]{40}", revision)
            or not all(re.fullmatch(r"[1-9][0-9]*", value) for value in (run, attempt))):
        raise ValueError("Expected the native Dakota workflow repository, revision, run, and attempt")
    return {"repository": repository, "sourceRevision": revision, "runId": run, "runAttempt": attempt}


def read_json(path):
    if path.stat().st_size > 65536:
        raise ValueError("Dakota input metadata exceeds its size limit")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("Dakota input metadata must be an object")
    return value


def inventory(root, verifying, *, finite=False):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected a regular Dakota prepared input directory")
    required = FILES | {"base.oci.tar"} if finite else FILES
    allowed = required | {RECEIPT} if verifying else required
    seen = set()
    files = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if not path.is_symlink() and name in DIRECTORIES and path.is_dir():
            continue
        if path.is_symlink() or name not in allowed or not path.is_file():
            raise ValueError("Unexpected member in Dakota prepared inputs")
        seen.add(name)
        if name in required:
            with path.open("rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                if not size:
                    raise ValueError("Empty Dakota prepared input")
                files[name] = {"bytes": size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    if seen != allowed:
        raise ValueError("Missing member in Dakota prepared inputs")
    return files


def describe(root, environment, verifying=False):
    context = producer(environment)
    pin = read_json(Path(__file__).resolve().parents[2] / "sources/dakota.json")
    finite = pin["nativeImage"] == "ghcr.io/closure-labs/finite"
    files = inventory(root, verifying, finite=finite)
    base = read_json(root / "pilot/integrity.json")
    update = read_json(root / "iso-update-integrity.json")
    iso = read_json(root / "pilot/iso/iso-integrity.json")
    validate_foundation_media(iso, foundation_revision())
    base_manifest = base.get("manifestDigest", "")
    update_manifest = update.get("manifestDigest", "")
    if (base_manifest != pin["nativeDigest"] or update_manifest != pin["update"]["nativeDigest"]
            or base.get("vendorManifestDigest") != pin["digest"]
            or update.get("vendorManifestDigest") != pin["update"]["digest"]
            or iso.get("imageOrigin") != pin["nativeImage"] + "@" + pin["nativeDigest"]
            or iso.get("upstream", {}).get("installerRevision") != pin["installerRevision"]
            or iso.get("upstream", {}).get("baseDigest") != pin["digest"]):
        raise ValueError("Dakota installer, source image or native derivation differs from reviewed inputs")
    expected_inputs = {"schema": 1, "baseManifest": base_manifest, "updateManifest": update_manifest,
                       **{name: context[name] for name in ("sourceRevision", "runId", "runAttempt")}}
    kit_hash = files["nix-provisioning.tar.gz"]["sha256"]
    iso_file = files["pilot/iso/dakota-live.iso"]
    if (not all(isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value)
                for value in (base_manifest, update_manifest)) or base_manifest == update_manifest
            or read_json(root / "pilot/inputs.json") != expected_inputs
            or iso.get("isoSha256") != iso_file["sha256"] or iso.get("isoBytes") != iso_file["bytes"]
            or iso.get("manifestDigest") != base_manifest or iso.get("validationOnly") is not True
            or iso.get("type1IntegritySha256") != files["pilot/integrity.json"]["sha256"]
            or (finite and (base.get("archiveSha256") != files["base.oci.tar"]["sha256"]
                            or files["base.oci.tar"]["bytes"] > 8 * 1024**3))
            or update.get("archiveSha256") != files["update.oci.tar"]["sha256"]
            or iso.get("nixPayloadSha256") != kit_hash):
        raise ValueError("Dakota prepared inputs differ from their ISO, update, or provisioning receipts")
    return {"schema": 1, "kind": "finite-dakota-prepared-inputs", "validationOnly": True,
            **context, "baseManifest": base_manifest, "updateManifest": update_manifest, "files": files}


def seal(root, environment):
    receipt = describe(root, environment)
    with (root / RECEIPT).open("x") as destination:
        destination.write(json.dumps(receipt, indent=2, sort_keys=True) + "\n")


def verify(root, environment, attempt, receipt_sha256):
    current = producer(environment)
    if (not re.fullmatch(r"[1-9][0-9]*", attempt) or int(attempt) > int(current["runAttempt"])
            or not re.fullmatch(r"[0-9a-f]{64}", receipt_sha256)):
        raise ValueError("Invalid Dakota prepared input producer outputs")
    receipt = describe(root, {**environment, "GITHUB_RUN_ATTEMPT": attempt}, verifying=True)
    path = root / RECEIPT
    recorded = read_json(path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != receipt_sha256:
        raise ValueError("Dakota prepared input receipt SHA-256 differs from its producer output")
    if recorded.get("validationOnly") is not True or recorded != receipt:
        raise ValueError("The Dakota prepared input receipt differs from its producer run, attempt, or files")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("seal", "verify"))
    parser.add_argument("inputs", type=Path)
    args = parser.parse_args()
    try:
        if args.operation == "seal":
            seal(args.inputs, os.environ)
        else:
            verify(args.inputs, os.environ, os.environ.get("FINITE_DAKOTA_PREPARED_ATTEMPT", ""),
                   os.environ.get("FINITE_DAKOTA_PREPARED_RECEIPT_SHA256", ""))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Dakota prepared inputs: {error}\n")


if __name__ == "__main__":
    main()
