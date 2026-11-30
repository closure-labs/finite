#!/usr/bin/env python3
"""Stage the approved production 7.3.6 ISO and VM receipts without rebuilding media."""
import json
import os
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ci'))
from archive_read import archive_reader, chunks, members
from github_api import get_json

REPO = 'closure-labs/finite'
RUN = 46444256068
REVISION = '1f38154b55f4a6787a0f78e08e64aafed8dfffdf'
IMAGE = 'ghcr.io/closure-labs/finite@sha256:325aa3b355aef4c2a58402e0b09352ff2137f04589626372851dd2b06964d7b1'
ISO_NAME = 'finite-native-installer-finite-native.iso'
ISO_SHA = '3f4ca9d53849fc080b710c7ed926bcca27aa33f77094b3fbd6b0eb756878061e'
ISO_SIZE = 9161549824
KERNEL = '7.3.6-300.fc45.x86_64'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def stage(directory, kind, artifact_id, expected_digest, max_bytes, names):
    artifact = get_json(f'repos/{REPO}/actions/artifacts/{artifact_id}')
    producer = artifact['workflow_run']
    require(artifact['id'] == artifact_id
            and artifact['name'] == f'native-production-{kind}-finite-native-{RUN}-1'
            and artifact['expired'] is False and artifact['digest'] == 'sha256:' + expected_digest
            and producer['id'] == RUN and producer['head_sha'] == REVISION
            and producer['head_branch'] == 'main'
            and 0 < artifact['size_in_bytes'] <= max_bytes, 'Unexpected production artifact identity')
    with archive_reader(artifact, REPO) as archive, zipfile.ZipFile(archive) as zipped:
        entries = dict(members(zipped, max_files=24, max_bytes=max_bytes))
        require(names <= entries.keys(), 'Required production archive files missing')
        if kind == 'iso':
            require(entries.keys() == names and entries[ISO_NAME].file_size == ISO_SIZE,
                    'Production ISO archive inventory or size differs')
        for name in sorted(names):
            with (directory / name).open('xb') as output:
                for data in chunks(zipped, entries[name]):
                    output.write(data)


def main(directory):
    require(os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('GITHUB_REPOSITORY') == REPO
            and os.environ.get('GITHUB_REF') == 'refs/heads/qualification/native-production-btrfs',
            'Expected the dedicated hosted production Btrfs rehearsal branch')
    run = get_json(f'repos/{REPO}/actions/runs/{RUN}')
    require(run['id'] == RUN and run['head_sha'] == REVISION and run['run_attempt'] == 1
            and run['head_branch'] == 'main' and run['event'] == 'workflow_dispatch'
            and run['path'] == '.github/workflows/native-production-validation.yml'
            and run['status'] == 'completed' and run['conclusion'] == 'success'
            and run['repository']['full_name'] == REPO and run['head_repository']['full_name'] == REPO,
            'Production qualification was not the accepted protected-main run')
    directory.mkdir(mode=0o700)
    receipts = directory / 'receipts'
    receipts.mkdir(mode=0o700)
    stage(receipts, 'evidence', 15402625871,
          '0ca51196b01d1e47c5f815d66ff960c60941180bd7e8a130a53cc5005eed472b', 1024**2,
          {'SHA256SUMS', 'installation.json', 'production-acceptance.json',
           'production-input.json', 'finite-native-native-seal.json'})
    acceptance = json.loads((receipts / 'production-acceptance.json').read_bytes())
    expected = {'image': IMAGE, 'isoSha256': ISO_SHA, 'sourceRevision': REVISION,
                'profile': 'finite-native', 'kernelRelease': KERNEL, 'validationOnly': False,
                'freshAccepted': True, 'secureBoot': True, 'encryptedRoot': True,
                'recoveryKeyUnlock': True, 'selinuxEnforcing': True,
                'vcpu': 2, 'memoryMiB': 3072, 'hostReserveMiB': 3072}
    require(all(acceptance.get(key) == value for key, value in expected.items()),
            'Production acceptance does not bind the exact capped 7.3.6 image and ISO')
    stage(directory, 'iso', 15400148870,
          '92b0731e0dae3518abebc501cdfef6d314786a84960a2de8871527f3fac56c73', 10 * 1024**3,
          {ISO_NAME, 'SHA256SUMS', 'installation.json'})
    for name in ('SHA256SUMS', 'installation.json'):
        require((directory / name).read_bytes() == (receipts / name).read_bytes(),
                f'{name} differs between the ISO and protected evidence')
    require(f'{ISO_SHA}  {ISO_NAME}' in (directory / 'SHA256SUMS').read_text().splitlines(),
            'Expected exact ISO SHA-256 is missing from qualified checksums')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
