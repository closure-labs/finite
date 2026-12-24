"""Check the pinned vendor bootc separately from the host composefs verifier."""
import os
import subprocess

import vendor_oci as oci


def check_importer(rootfs, reviewed, measured):
    if measured != reviewed['bootcSha256']:
        raise ValueError('Reviewed bootc hash differs from the signed image')
    # Only execute explicitly selected bytes. The rootless container gets the
    # unpacked vendor tree, no workspace mounts, host proxy or network.
    result = subprocess.run([
        'podman', 'run', '--rm', '--network=none', '--http-proxy=false',
        '--cap-drop=all', '--read-only', '--security-opt=no-new-privileges',
        '--rootfs', str(rootfs), '/usr/bin/bootc', '--version',
    ], stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
        env={name: os.environ[name] for name in ('HOME', 'PATH', 'XDG_RUNTIME_DIR', 'USER') if name in os.environ})
    if result.returncode or result.stdout.strip() != reviewed['bootcVersion'].encode():
        raise ValueError('Isolated Dakota bootc version check failed')


def check_root(rootfs, pin, lock):
    """Require the exact qualified vendor root and a regular importer before running it."""
    if (lock["sourceImage"] != pin["image"] or lock["sourceDigest"] != pin["digest"]
            or lock["sourceRevision"] != pin["revision"] or lock["kernelRelease"] != pin["kernelRelease"]
            or lock["architecture"] != "x86_64"
            or lock["bootFiles"]["usr/lib/dakota/secure-boot/dakota-secure-boot.der"]
            != pin["bootCertificateDerSha256"]):
        raise ValueError("Dakota importer lock does not describe this base")
    path = rootfs / "usr/bin/bootc"
    if path.resolve() != path or not path.is_file():
        raise ValueError("Expected a regular Dakota importer")
    check_importer(rootfs, lock, oci.sha256(path))
