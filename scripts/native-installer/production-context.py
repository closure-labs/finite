#!/usr/bin/env python3
"""Record the exact installer, VM inputs and predecessor used to qualify Native."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import runpy
import shutil
import subprocess
import sys

import yaml

from native_predecessor import stable_predecessor


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import vm_tools

REPOSITORY = 'ghcr.io/closure-labs/finite'
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
HASH = re.compile(r'[0-9a-f]{64}')
IMAGE_ID = re.compile(r'(?:sha256:)?[0-9a-f]{64}')
SOURCE_INPUTS = (
    'scripts/native-installer', 'scripts/workstation/systemd-boot-preflight.py',
    'scripts/bluebuild/native_oci.py', 'scripts/bluebuild/verify-native-oci.py',
    'scripts/ci/vm_tools.py', 'scripts/ci/vm-host.py', 'scripts/ci/nix-resources.py',
    'lib/ci-tools.nix', 'lib/vm-tools.nix', 'lib/native-bootc.nix',
    '.github/actions/setup-nix', '.github/actions/setup-cosign',
    'sources/native-installer.json', 'sources/native-bootc.json',
    'sources/native-composefs-verifier.json', 'sources/native-stable-predecessor.json',
    'sources/native-migration-legacy.json', 'sources/boot-signing.json',
    'files/system/usr/share/finite/secure-boot', 'cosign.pub', 'flake.lock',
)
FIRMWARE = ('OVMF_CODE_4M.secboot.fd', 'OVMF_VARS_4M.ms.fd')
HOST_TOOLS = ('bash', 'cosign', 'jq', 'mkfs.ext4', 'nix', 'sudo', 'tesseract')
PRIVILEGED_TOOLS = ('podman', 'skopeo')


def source_inputs(root):
    files = subprocess.check_output(['git', 'ls-files', '-z', '--', *SOURCE_INPUTS],
                                    cwd=root, timeout=30).decode().split('\0')
    inputs = {}
    for name in filter(None, files):
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f'Missing or linked Native qualification input: {name}')
        inputs[name] = {'sha256': vm_tools.digest(path), 'executable': bool(path.stat().st_mode & 0o111)}
    if any(not any(name == source or name.startswith(source + '/') for name in inputs) for source in SOURCE_INPUTS):
        raise ValueError('Native qualification source input inventory is incomplete')
    workflow = yaml.load((root / '.github/workflows/build.yml').read_text(), Loader=yaml.BaseLoader)
    job = {'env': workflow.get('env', {}), 'defaults': workflow.get('defaults', {}),
           'job': workflow['jobs']['native-exact-media']}
    encoded = json.dumps(job, sort_keys=True, separators=(',', ':')).encode()
    inputs['.github/workflows/build.yml#native-exact-media'] = {'sha256': hashlib.sha256(encoded).hexdigest()}
    return inputs


def executable_identity(name, executable):
    if not executable or not Path(executable).is_absolute() or any(char.isspace() for char in executable):
        raise ValueError(f'Missing or ambiguous Native qualification runtime: {name}')
    path = Path(executable).resolve(strict=True)
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f'Native qualification runtime is not executable: {name}')
    return {'path': str(path), 'sha256': vm_tools.digest(path)}


def privileged_executable(name):
    # ISO assembly invokes these through sudo's command search path.
    return subprocess.check_output(['sudo', '-n', '--', '/bin/sh', '-c', 'command -v "$1"', 'sh', name],
                                   text=True, timeout=30).strip()


def host_context():
    host = runpy.run_path(str(ROOT / 'scripts/ci/vm-host.py'))
    kvm = host['probe']()
    if kvm['usable'] is not True:
        raise ValueError('Native qualification runtime could not confirm usable KVM')
    return {'kernel': platform.release(), 'architecture': platform.machine(),
            'runnerImage': {name: os.environ.get(name) for name in ('ImageOS', 'ImageVersion')},
            'capacity': host['capacity'](), 'kvm': kvm}


def runtime_inputs():
    tools = vm_tools.identity()
    firmware = Path(os.environ['FINITE_VM_FIRMWARE_DIR'])
    host = {name: executable_identity(name, shutil.which(name)) for name in HOST_TOOLS}
    privileged = {name: executable_identity(name, privileged_executable(name)) for name in PRIVILEGED_TOOLS}
    return {'vmTools': tools, 'hostExecutables': host, 'privilegedExecutables': privileged,
            'host': host_context(),
            'firmware': {name: vm_tools.digest(firmware / name) for name in FIRMWARE}}


def read(path):
    if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= 4 * 1024**2:
        raise ValueError(f'Missing, linked or oversized Native qualification file: {path.name}')
    return json.loads(path.read_bytes())


def capture(evidence, publication, previous, root=ROOT):
    record = read(publication)
    proof = read(evidence / 'production-input.json')
    acceptance = read(evidence / 'production-acceptance.json')
    installation_path = evidence / 'installation.json'
    installation = read(installation_path)
    profile, image = proof['profile'], proof['image']
    published = record['publishedDigest']
    digest = image.removeprefix(REPOSITORY + '@')
    iso = acceptance['isoSha256']
    iso_name = f'finite-native-installer-{profile}.iso'
    manifest_sha = vm_tools.digest(installation_path)
    source = proof['sourceRevision']
    if (profile not in ('finite-native', 'finite-native-dev') or profile != record['profile']
            or image != REPOSITORY + '@' + digest or not DIGEST.fullmatch(digest)
            or source != record['sourceRevision']
            or proof['schema'] != 1 or acceptance['schema'] != 1 or installation['schema'] != 1
            or acceptance['image'] != image or acceptance['profile'] != profile
            or acceptance['sourceRevision'] != source or installation['finiteRevision'] != source
            or acceptance['validationOnly'] is not False or installation['validationOnly'] is not False
            or acceptance['freshAccepted'] is not True or acceptance['recoveryKeyUnlock'] is not True
            or set(acceptance['graphicalUnlockBoots']) != {'graphical', 'details'}
            or installation['payload'] != image or installation['payloadTag'] != f'{REPOSITORY}:{profile}'
            or not IMAGE_ID.fullmatch(installation['installerImageId']) or not HASH.fullmatch(iso)
            or (published and not DIGEST.fullmatch(published)) or (previous and not DIGEST.fullmatch(previous))):
        raise ValueError('Native context requires the exact completed production installer and VM')
    expected_predecessor = stable_predecessor(published, digest, root) if profile == 'finite-native' else published
    if previous != expected_predecessor:
        raise ValueError('Native context requires the exact qualified predecessor and rollback')
    checksums = evidence / 'SHA256SUMS'
    if (not checksums.is_file() or checksums.is_symlink() or checksums.stat().st_size > 1024
            or checksums.read_text() != f'{iso}  {iso_name}\n{manifest_sha}  installation.json\n'):
        raise ValueError('Native ISO and installation manifest differ from qualified checksums')
    receipt_files = ['production-input.json', 'production-acceptance.json', 'installation.json']
    if previous and previous != digest:
        lifecycle_name = 'production-lifecycle.json'
        lifecycle = read(evidence / lifecycle_name)
        if (lifecycle['image'] != image or lifecycle['predecessor']['image'] != f'{REPOSITORY}@{previous}'
                or lifecycle['switchAccepted'] is not True or lifecycle['rollbackAccepted'] is not True):
            raise ValueError('Native context requires the exact qualified predecessor and rollback')
        receipt_files.append(lifecycle_name)
    if profile == 'finite-native':
        migration_name = 'migration-acceptance.json'
        migration = read(evidence / migration_name)
        if (migration['image'] != image or migration['rescueIsoSha256'] != iso
                or migration['installationManifestSha256'] != manifest_sha):
            raise ValueError('Native context requires migration with the same qualified ISO')
        receipt_files.append(migration_name)
    return {'schema': 2, 'authorizesReuse': False, 'profile': profile, 'image': image, 'sourceRevision': source,
            'publishedPredecessor': published, 'qualifiedPredecessor': previous,
            'producer': {'run': proof['producerRun'], 'attempt': proof['producerAttempt'], 'artifact': proof['artifact']},
            'installer': {'iso': iso_name, 'isoSha256': iso, 'installationSha256': manifest_sha,
                          'imageId': installation['installerImageId'], 'builder': installation['imageBuilder']},
            'bootCertificateDerSha256': proof['bootCertificateDerSha256'],
            'receipts': {name: vm_tools.digest(evidence / name) for name in receipt_files},
            'sourceInputs': source_inputs(root), 'runtimeInputs': runtime_inputs()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence', type=Path)
    parser.add_argument('publication', type=Path)
    parser.add_argument('predecessor')
    args = parser.parse_args()
    value = capture(args.evidence, args.publication, args.predecessor)
    with (args.evidence / 'production-qualification-context.json').open('x') as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Native qualification context stopped: {error}')
