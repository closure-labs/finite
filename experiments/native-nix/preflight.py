#!/usr/bin/env python3
"""Check stock Nix transfers in the exact local Fedora pilot image, before sealing."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from prepare import PROFILE

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ['docker', '--context', 'default']
POLICY = '/usr/lib/finite/fedora-nix-pilot'


def candidate(archive, revision):
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Expected a full reviewed source revision')
    raw = subprocess.check_output(['skopeo', 'inspect', '--raw', f'oci-archive:{archive}'], timeout=30)
    image = json.loads(raw)['config']['digest']
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
        raise ValueError('Invalid OCI config digest')
    [info] = json.loads(subprocess.check_output([*DOCKER, 'image', 'inspect', image], timeout=30))
    labels = info['Config']['Labels']
    if info['Id'] != image or any(labels.get(key) != value for key, value in {
        'io.finite.profile': PROFILE,
        'io.finite.boot-architecture': 'native-composefs',
        'io.finite.validation-only': 'true',
        'org.opencontainers.image.revision': revision,
    }.items()):
        raise ValueError('The local image does not match the reviewed pilot archive')
    return image, 'sha256:' + hashlib.sha256(raw).hexdigest()


def fixture(image, path, *arguments):
    command = [*DOCKER, 'run', '--rm', '--pull=never', '--network', 'none', '--read-only', '--user', '0:0',
               '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
               '--tmpfs', '/tmp:rw,nodev,nosuid,noexec,mode=1777,size=256m',
               '--env', 'HOME=/tmp', '--env', 'XDG_CACHE_HOME=/tmp/cache',
               '--env', f'NIX_CONF_DIR={POLICY}', '--env', 'NIX_USER_CONF_FILES=', '--env', 'NIX_CONFIG=',
               '--env', 'NIX_REMOTE=local?root=/tmp/nix-default', '--entrypoint', '/usr/bin/python3',
               '--mount', f'type=bind,source={ROOT / path},target=/run/finite-fixture.py,readonly',
               image, '/run/finite-fixture.py', *arguments]
    result = subprocess.run(command, capture_output=True, text=True, timeout=240, check=False)
    if not result.stdout.strip():
        raise ValueError(f'Pilot fixture emitted no receipt: {path}\n{result.stderr.strip()}')
    return result.returncode, json.loads(result.stdout)


def preflight(archive, revision):
    image, manifest = candidate(archive, revision)
    transfer_status, transfer = fixture(image, 'tests/nix/completed-resume-416.py', '/usr/bin')
    report = {'schema': 1, 'sourceRevision': revision, 'manifestDigest': manifest, 'configDigest': image,
              'status': 'blocked', 'downloadResume': transfer, 'signedNar': None}
    if transfer_status != 0 or transfer.get('status') != 'pass':
        return report
    signed_status, signed = fixture(image, 'scripts/bluebuild/check-native-nix-nars.py',
                                    '--runtime', '/usr', '--isolated-selftest', '/tmp/nar-store')
    report['signedNar'] = signed
    if signed_status == 0 and signed.get('status') == 'pass':
        report['status'] = 'pass'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='local OCI archive from the Fedora Nix pilot build')
    parser.add_argument('revision', help='full reviewed revision used to build the archive')
    args = parser.parse_args()
    try:
        result = preflight(args.archive.resolve(strict=True), args.revision)
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(2, f'Fedora Nix preflight stopped. {error}\n')
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'pass' else 1


if __name__ == '__main__':
    sys.exit(main())
