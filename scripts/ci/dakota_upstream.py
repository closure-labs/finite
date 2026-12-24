"""Discover Dakota stable without changing the qualified Finite GNOME inputs."""
from datetime import datetime, timezone
from functools import partial
import hashlib
import json
import os
import re
import subprocess
import tempfile

import github_api

UPSTREAM = 'projectbluefin/dakota'
REPO = f'repos/{UPSTREAM}'
WEB = f'https://github.com/{UPSTREAM}'
IMAGE = f'ghcr.io/{UPSTREAM}'
RELEASE = re.compile(r'stable-[0-9]{8}')
REVISION = re.compile(r'[0-9a-f]{40}')
UPDATER = 'closure-labs/finite/.github/workflows/update-bluefin.yml@refs/heads/main'


def stable_release(read):
    release = read(f'{REPO}/releases/latest')
    tag = release.get('tag_name')
    if (not isinstance(tag, str) or not RELEASE.fullmatch(tag)
            or release.get('draft') is not False or release.get('prerelease') is not False):
        raise ValueError('Unexpected Dakota stable release metadata')
    # target_commitish can name testing even when the tag points to a hotfix.
    revision = read(f'{REPO}/commits/{tag}').get('sha')
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise ValueError('Cannot resolve Dakota stable release tag')
    return tag, revision


def require_updater():
    if (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('GITHUB_WORKFLOW_REF') != UPDATER
            or os.environ.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or os.environ.get('GITHUB_REPOSITORY_ID') != '1293375784'
            or os.environ.get('GITHUB_REF') != 'refs/heads/main' or os.environ.get('GITHUB_REF_PROTECTED') != 'true'
            or os.environ.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch')):
        raise ValueError('Dakota metadata requires the protected main updater')


def workflow_metadata():
    """Only this short-lived step can use the job token, before image verification."""
    token = os.environ.pop('FINITE_DAKOTA_METADATA_TOKEN', '')
    require_updater()
    if not token.strip():
        raise ValueError('Missing Dakota metadata credential')
    with tempfile.TemporaryDirectory() as home:
        def read(endpoint):
            if (endpoint != f'{REPO}/releases/latest'
                    and not re.fullmatch(f'{REPO}/commits/{RELEASE.pattern}', endpoint)):
                raise ValueError('Unexpected Dakota metadata endpoint')
            return github_api.get_json(endpoint, environment={
                'GH_TOKEN': token, 'GH_HOST': 'github.com', 'GH_CONFIG_DIR': home,
                'HOME': home, 'PATH': os.defpath, 'GH_PROMPT_DISABLED': '1', 'GH_NO_UPDATE_NOTIFIER': '1',
            })

        tag, revision = stable_release(read)
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        print('release=' + tag, file=out)
        print('revision=' + revision, file=out)


def release_for_observation():
    if os.environ.pop('FINITE_DAKOTA_METADATA_TOKEN', None) is not None:
        raise ValueError('Dakota inspection must run without metadata credentials')
    tag = os.environ.get('FINITE_DAKOTA_RELEASE')
    revision = os.environ.get('FINITE_DAKOTA_REVISION')
    if tag is None and revision is None and os.environ.get('GITHUB_WORKFLOW_REF') != UPDATER:
        return stable_release(partial(github_api.get_json, public=True))
    require_updater()
    if not RELEASE.fullmatch(tag or '') or not REVISION.fullmatch(revision or ''):
        raise ValueError('Missing or invalid Dakota step metadata')
    return tag, revision


def observe(root, inspect, read=None):
    pin = json.loads((root / 'sources/dakota.json').read_text())
    if (pin['image'] != IMAGE or pin['repository'] != WEB or not RELEASE.fullmatch(pin['release'])
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', pin['digest'])
            or not REVISION.fullmatch(pin['revision'])):
        raise ValueError('Unexpected Dakota base pin')
    pinned = {key: pin[key] for key in ('release', 'digest', 'revision', 'osVersion')}
    pinned['workflowRevision'] = pin.get('workflowRevision', pin['revision'])
    tag, revision = stable_release(read) if read is not None else release_for_observation()
    if tag < pinned['release']:
        raise ValueError(f"Dakota stable regressed from {pinned['release']} to {tag}")

    # Dakota signs a single manifest. Check both aliases before trusting the
    # immutable subject. The dated GitHub release name is not a registry tag.
    def manifest(alias):
        raw = inspect(f'{IMAGE}:{alias}', raw=True)
        return 'sha256:' + hashlib.sha256(raw).hexdigest()

    digest = manifest('stable')
    if digest != manifest(revision):
        raise ValueError(f'Dakota :stable does not match the image for {tag} at {revision}')
    proof = subprocess.check_output(
        ['bash', str(root / 'scripts/dakota/upstream.sh'), 'observe', digest, revision], timeout=300)
    candidate = {'release': tag, 'digest': digest, 'revision': revision, **json.loads(proof)}
    if digest == pin['update']['digest']:
        raise ValueError('Dakota stable points to the offline rollback image')
    if tag == pinned['release'] and candidate != pinned:
        raise ValueError(f'Dakota {tag} changed in place or conflicts with the pin. Inspect {IMAGE}@{digest}')
    changed = digest != pinned['digest']
    if changed:
        print(f"::warning file=sources/dakota.json::Dakota {tag} supersedes {pinned['release']}. "
              f"Qualify Finite GNOME on {IMAGE}@{digest} before promotion.")
    return {'schema': 1, 'observedAt': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'image': IMAGE, 'releaseUrl': f'{WEB}/releases/tag/{tag}', 'pinned': pinned,
            'candidate': candidate, 'changed': changed, 'qualification': 'not-performed'}


if __name__ == '__main__':
    workflow_metadata()
