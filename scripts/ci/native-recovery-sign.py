#!/usr/bin/env python3
"""Authorize a registry signature for the exact qualified native recovery image."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

from archive_read import single_archive_reader
from decision_controller import api, authority, collection, extract_artifact, native_result
from security_decisions import canonical_hash, load_json, normalize_findings

REPO = 'closure-labs/finite'
WORKFLOW = '.github/workflows/native-recovery-sign.yml'
PROFILE = 'finite-native'
IMAGE = 'ghcr.io/closure-labs/finite@sha256:c6b9de59d408f1f99c275139abda9a9bc3fb864ebb1e8de991ed9c9a6c4dbf60'
REVISION = 'ecacfb0c6f56b2c4f2f8de518fc3f2ecada995b8'
ISO = '5bab6496e7e516f58a473660f6cd9c77876cda26c9994498a55529403cf7228f'
KERNEL_RELEASE = '7.3.6-300.fc45.x86_64'
UKI = 'f8ff25c1b3dfbdd372b572973ea0629566090152a01a51245750b1ccca9f68d0'
QUALIFICATION_RUN = 46727572831
QUALIFICATION_ARTIFACT = 15543891954
QUALIFICATION_ARCHIVE = 'sha256:79aa1fa86105e3997a7eab2b669cbc8cfea26a48dd801e0ee4ea059d9eff0c76'
REQUEST = 'automation/github/native-recovery-signing.json'
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')


def git(*arguments):
    return subprocess.check_output(['git', *arguments], text=True, timeout=30)


def trusted_checkout(*, current=False):
    revision = os.environ.get('GITHUB_SHA', '')
    if (os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('GITHUB_REPOSITORY') != REPO
            or os.environ.get('GITHUB_REF') != 'refs/heads/main'
            or os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or os.environ.get('GITHUB_WORKFLOW_REF') != f'{REPO}/{WORKFLOW}@refs/heads/main'
            or not SHA.fullmatch(revision) or git('rev-parse', 'HEAD').strip() != revision):
        raise ValueError('Recovery signing requires a trusted main dispatch')
    if current and api(f'repos/{REPO}/git/ref/heads/main')['object']['sha'] != revision:
        raise ValueError('Main changed before recovery signing authorization')


def artifact(run_id, path, name, artifact_id=None, digest=None):
    """Bind one completed main dispatch and its exact native artifact."""
    run = api(f'repos/{REPO}/actions/runs/{run_id}')
    if (run['id'] != run_id or run['path'] != path or run['event'] != 'workflow_dispatch'
            or run['head_branch'] != 'main' or run['repository']['full_name'] != REPO
            or run['head_repository']['full_name'] != REPO or run['status'] != 'completed'
            or run['conclusion'] != 'success' or not SHA.fullmatch(run['head_sha'])
            or type(run['run_attempt']) is not int or run['run_attempt'] < 1):
        raise ValueError('Untrusted or incomplete recovery evidence producer')
    git('merge-base', '--is-ancestor', run['head_sha'], 'HEAD')
    matches = [entry for entry in collection(f'repos/{REPO}/actions/runs/{run_id}/artifacts', 'artifacts')
               if entry['name'] == f'{name}-{run_id}-{run["run_attempt"]}']
    if len(matches) != 1:
        raise ValueError('Expected one exact recovery evidence archive')
    selected = matches[0]
    if (selected['expired'] is not False or selected['workflow_run']['id'] != run_id
            or selected['workflow_run']['head_sha'] != run['head_sha']
            or (artifact_id is not None and selected['id'] != artifact_id)
            or (digest is not None and selected['digest'] != digest)):
        raise ValueError('Recovery archive differs from the approved run, attempt or checksum')
    return run, selected


def qualification():
    run, evidence = artifact(QUALIFICATION_RUN, '.github/workflows/native-production-validation.yml',
                             'native-production-evidence-finite-native',
                             QUALIFICATION_ARTIFACT, QUALIFICATION_ARCHIVE)
    if run['head_sha'] != REVISION:
        raise ValueError('Recovery image source differs from the qualified native revision')
    with single_archive_reader(evidence, REPO, max_bytes=1024**2, timeout=120) as archive:
        with zipfile.ZipFile(archive) as zipped:
            entry = zipped.getinfo('production-acceptance.json')
            if not 0 < entry.file_size <= 64 * 1024:
                raise ValueError('Native acceptance receipt is out of bounds')
            result = json.loads(zipped.read(entry))
    expected = {'profile': PROFILE, 'image': IMAGE, 'isoSha256': ISO, 'sourceRevision': REVISION,
                'kernelRelease': KERNEL_RELEASE, 'installedUkiSha256': UKI, 'unlockPromptDelaySeconds': 55,
                'validationOnly': False, 'freshAccepted': True, 'secureBoot': True,
                'encryptedRoot': True, 'recoveryKeyUnlock': True, 'selinuxEnforcing': True,
                'vcpu': 2, 'memoryMiB': 3072, 'hostReserveMiB': 3072,
                'bootCertificateDerSha256': load_json(Path('sources/boot-signing.json'))['certificateDerSha256']}
    if any(result.get(key) != value for key, value in expected.items()):
        raise ValueError('Native acceptance does not match the reviewed recovery image, ISO, UKI or certificate')
    require_graphical_boots(result)


def require_graphical_boots(result):
    boots = result.get('graphicalUnlockBoots')
    expected = {'installedUkiSha256': UKI, 'bootableRootDigest': result['bootableRootDigest'],
                'kernelRelease': KERNEL_RELEASE, 'secureBoot': True, 'encryptedRoot': True,
                'selinuxEnforcing': True, 'displayManagerActive': True}
    if (not isinstance(boots, dict) or set(boots) != {'graphical', 'details'}
            or any(not isinstance(boot, dict) or any(boot.get(key) != value for key, value in expected.items())
                   for boot in boots.values())):
        raise ValueError('Native acceptance is missing both unlock paths for the exact graphical UKI')
    boot_ids = [result.get('bootId'), *(boot.get('bootId') for boot in boots.values())]
    if any(not isinstance(boot_id, str) or not boot_id for boot_id in boot_ids) or len(set(boot_ids)) != 3:
        raise ValueError('Native acceptance must identify three distinct completed boots')


def findings(directory):
    result = native_result(directory, profile=PROFILE)
    if result['image'] != IMAGE or result['approvedBaseline']['sourceRevision'] != REVISION:
        raise ValueError('Scan image or source differs from the exact qualified native image')
    coverage = result['coverage']
    detected, release = coverage['original'], coverage['releasePackage']
    print(f'Distribution: {detected["id"]} {detected["versionID"]} maps to {coverage["effective"]}, '
          f'confirmed by {release["name"]}-{release["version"]}', file=sys.stderr)
    return normalize_findings(result, PROFILE)


def reviewed_request():
    request_path = Path(REQUEST)
    if request_path.is_symlink() or not request_path.is_file() or request_path.stat().st_size > 16384:
        raise ValueError('Missing governed native recovery signing request')
    request = load_json(request_path)
    if (set(request) != {'schema', 'image', 'isoSha256', 'scanRun', 'scanArtifact', 'scanDigest', 'findingsSha256'}
            or request['schema'] != 1 or request['image'] != IMAGE or request['isoSha256'] != ISO
            or any(type(request[key]) is not int or request[key] <= 0 for key in ('scanRun', 'scanArtifact'))
            or not DIGEST.fullmatch(request['scanDigest']) or not DIGEST.fullmatch(request['findingsSha256'])):
        raise ValueError('Signing request does not identify the exact recovery image and reviewed findings')
    merge = git('log', '-1', '--format=%H', '--first-parent', '--', REQUEST).strip()
    if not SHA.fullmatch(merge):
        raise ValueError('Missing reviewed recovery request merge commit')
    candidates = collection(f'repos/{REPO}/commits/{merge}/pulls')
    matches = [pr for pr in candidates if pr.get('merge_commit_sha') == merge
               and pr.get('merged_at') and pr['base']['ref'] == 'main'
               and pr['base']['repo']['full_name'] == REPO and pr['head']['repo']['full_name'] == REPO]
    if len(matches) != 1:
        raise ValueError('Recovery signing request must enter main through one reviewed PR')
    pr = matches[0]
    head = pr['head']['sha']
    if (not SHA.fullmatch(head) or authority.document_at(api, REPO, REQUEST, head) != request):
        raise ValueError('Recovery signing request differs from the reviewed PR head')
    authority.approval(api, REPO, pr['number'], head)
    return request


def authorize():
    request = reviewed_request()
    _, evidence = artifact(request['scanRun'], WORKFLOW, 'native-recovery-scan',
                           request['scanArtifact'], request['scanDigest'])
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary) / 'scan'
        extract_artifact(evidence, directory)
        actual = 'sha256:' + canonical_hash(findings(directory))
        if request['findingsSha256'] != actual:
            raise ValueError('Fresh native scan re-evaluation differs from the reviewed findings')
    trusted_checkout(current=True)
    print('Authorized the exact qualified digest after fresh scan and authenticated human review')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('qualification', 'findings', 'authorize'))
    parser.add_argument('--directory', type=Path)
    args = parser.parse_args()
    trusted_checkout(current=args.operation == 'authorize')
    if args.operation == 'findings':
        if args.directory is None:
            parser.error('findings requires --directory')
        normalized = findings(args.directory)
        print(json.dumps({'image': IMAGE, 'isoSha256': ISO, 'findingsSha256': 'sha256:' + canonical_hash(normalized),
                          'findings': normalized}, indent=2))
    else:
        qualification()
        if args.operation == 'authorize':
            authorize()
        with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
            print('image=' + IMAGE, file=output)


if __name__ == '__main__':
    main()
