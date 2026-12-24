"""Verify the host bootc used for both Dakota Type 1 imports."""
import json
from pathlib import Path
import platform
import shutil
import subprocess

import vendor_oci as oci


def checked_bootc():
    """Match the publication lock before executing even the version probe."""
    path = Path(__file__).resolve().parents[2] / "sources/native-composefs-verifier.json"
    lock = json.loads(path.read_bytes())
    selected = shutil.which("bootc")
    if not selected or platform.machine() != lock["architecture"] or lock["architecture"] != "x86_64":
        raise ValueError("Missing host bootc or unexpected importer architecture")
    bootc = Path(selected).resolve(strict=True)
    if not bootc.is_file() or oci.sha256(bootc) != lock["bootcSha256"]:
        raise ValueError("Host bootc differs from the primary publication hash")
    version = subprocess.check_output([bootc, "--version"], text=True,
                                      stdin=subprocess.DEVNULL, timeout=30).strip()
    if version != lock["bootcVersion"] or oci.sha256(bootc) != lock["bootcSha256"]:
        raise ValueError("Host bootc changed or reported an unexpected version")
    return bootc, lock["bootcSha256"], version


if __name__ == "__main__":
    checked_bootc()
