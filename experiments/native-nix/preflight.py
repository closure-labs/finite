#!/usr/bin/env python3
"""Check stock Nix transfers in the exact local Fedora pilot image, before sealing."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid

from prepare import PROFILE

ROOT = Path(__file__).resolve().parents[2]
PODMAN = ['podman', '--remote=false']
POLICY = '/usr/lib/finite/fedora-nix-pilot'


@contextmanager
def candidate(archive, revision, rootful):
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Expected a full reviewed source revision')
    raw = subprocess.check_output(['skopeo', 'inspect', '--raw', f'oci-archive:{archive}'], timeout=30)
    image = json.loads(raw)['config']['digest']
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
        raise ValueError('Invalid OCI config digest')
    manifest = 'sha256:' + hashlib.sha256(raw).hexdigest()
    tag = 'localhost/finite-nix-preflight:' + uuid.uuid4().hex
    privilege = ['sudo', '-n', '--'] if rootful else []
    skopeo = shutil.which('skopeo') or 'skopeo'
    podman = [*privilege, *PODMAN]
    subprocess.run([*privilege, skopeo, 'copy', '--preserve-digests', f'oci-archive:{archive}',
                    f'containers-storage:{tag}'], stdout=sys.stderr, check=True, timeout=900)
    try:
        [info] = json.loads(subprocess.check_output([*podman, 'image', 'inspect', tag], timeout=30))
        labels = info['Labels']
        if (info['Id'].removeprefix('sha256:') != image.removeprefix('sha256:') or info['Digest'] != manifest
                or any(labels.get(key) != value for key, value in {
                    'io.finite.profile': PROFILE,
                    'io.finite.boot-architecture': 'native-composefs',
                    'io.finite.validation-only': 'true',
                    'org.opencontainers.image.revision': revision,
                }.items())):
            raise ValueError('The local image does not match the reviewed pilot archive')
        yield podman, image, manifest
    finally:
        subprocess.run([*podman, 'image', 'rm', '--ignore', tag], stdout=sys.stderr, timeout=90)


def container(podman, image, entrypoint, *arguments):
    return [*podman, 'run', '--rm', '--pull=never', '--network', 'none', '--read-only',
            '--read-only-tmpfs=false', '--user', '65534:65534',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--interactive',
            '--tmpfs', '/tmp:rw,nodev,nosuid,noexec,mode=1777,size=256m',
            '--env', 'HOME=/tmp', '--env', 'XDG_CACHE_HOME=/tmp/cache',
            '--env', f'NIX_CONF_DIR={POLICY}', '--env', 'NIX_USER_CONF_FILES=', '--env', 'NIX_CONFIG=',
            '--env', 'NIX_REMOTE=local?root=/tmp/nix-default', '--entrypoint', entrypoint,
            image.removeprefix('sha256:'), *arguments]


def fixture(podman, image, path, *arguments):
    result = subprocess.run(container(podman, image, '/usr/bin/python3', '-', *arguments),
                            input=(ROOT / path).read_text(), capture_output=True, text=True, timeout=240)
    if not result.stdout.strip():
        raise ValueError(f'Pilot fixture emitted no receipt: {path}\n{result.stderr.strip()}')
    return result.returncode, json.loads(result.stdout)


def preflight(archive, revision, *, rpm_evidence=None, rootful=False):
    with candidate(archive, revision, rootful) as (podman, image, manifest):
        if rpm_evidence is not None:
            inventory = subprocess.check_output(container(podman, image, '/bin/bash', '-euo', 'pipefail', '-c', r'''
                package_format="%{NAME} %{EPOCHNUM}:%{VERSION}-%{RELEASE} %{ARCH} %{SOURCERPM}\n"
                rpm -qf --qf "$package_format" /usr/bin/nix /usr/bin/nix-daemon /usr/bin/nix-prefetch-url
                rpm -q --whatprovides --qf "$package_format" "libcurl.so.4()(64bit)"
                sha256sum -- /usr/bin/nix /usr/bin/nix-daemon /usr/bin/nix-prefetch-url
            '''), text=True, timeout=60)
            rpm_evidence.write_text(inventory)
        transfer_status, transfer = fixture(podman, image, 'tests/nix/completed-resume-416.py', '/usr/bin')
        report = {'schema': 1, 'sourceRevision': revision, 'manifestDigest': manifest, 'configDigest': image,
                  'status': 'blocked', 'downloadResume': transfer, 'signedNar': None}
        if transfer_status != 0 or transfer.get('status') != 'pass':
            return report
        signed_status, signed = fixture(podman, image, 'scripts/bluebuild/check-native-nix-nars.py',
                                        '--runtime', '/usr', '--isolated-selftest', '/tmp/nar-store')
        report['signedNar'] = signed
        if signed_status == 0 and signed.get('status') == 'pass':
            report['status'] = 'pass'
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='local OCI archive from the Fedora Nix pilot build')
    parser.add_argument('revision', help='full reviewed revision used to build the archive')
    parser.add_argument('--rpm-evidence', type=Path, help='write the exact image RPM inventory to this file')
    parser.add_argument('--rootful', action='store_true', help='use the disposable runner’s Podman system store')
    args = parser.parse_args()
    try:
        result = preflight(args.archive.resolve(strict=True), args.revision, rpm_evidence=args.rpm_evidence,
                           rootful=args.rootful)
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(2, f'Fedora Nix preflight stopped. {error}\n')
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'pass' else 1


if __name__ == '__main__':
    sys.exit(main())
