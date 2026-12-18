"""Discover Dakota stable without changing the qualified Finite GNOME inputs."""
from datetime import datetime, timezone
from functools import partial
import hashlib
import json
import re
import subprocess

import github_api

UPSTREAM = 'projectbluefin/dakota'
REPO = f'repos/{UPSTREAM}'
WEB = f'https://github.com/{UPSTREAM}'
IMAGE = f'ghcr.io/{UPSTREAM}'
RELEASE = re.compile(r'stable-[0-9]{8}')
REVISION = re.compile(r'[0-9a-f]{40}')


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


def observe(root, inspect, read=partial(github_api.get_json, public=True)):
    pin = json.loads((root / 'sources/dakota.json').read_text())
    if (pin['image'] != IMAGE or pin['repository'] != WEB or not RELEASE.fullmatch(pin['release'])
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', pin['digest'])
            or not REVISION.fullmatch(pin['revision'])):
        raise ValueError('Unexpected Dakota base pin')
    pinned = {key: pin[key] for key in ('release', 'digest', 'revision', 'osVersion')}
    pinned['workflowRevision'] = pin.get('workflowRevision', pin['revision'])
    tag, revision = stable_release(read)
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
