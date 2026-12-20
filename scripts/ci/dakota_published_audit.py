"""Check the newest public Finite GNOME pilot against its signed bootc origin."""
import base64
import hashlib
import os
from pathlib import Path
import tempfile

import dakota_native_origin as origin
import dakota_release_attestation as attestation
from dakota_release_candidate import REPOSITORY, object_json, require, stamp
from dakota_release_transport import live_publication, positive, release_identity
from release_set import GitHubClient


PIN_PATH = 'sources/dakota.json'
PIN_LIMIT = 64 * 1024
MAX_PAGES = 10


def latest_pilot(client):
    """GitHub orders releases by creation, which can precede publication by days."""
    pilots, seen, tags = [], set(), set()
    for page in range(1, MAX_PAGES + 1):
        batch = client.api(f'releases?per_page=100&page={page}')
        require(isinstance(batch, list) and len(batch) <= 100, 'Invalid GitHub release page')
        for item in batch:
            require(isinstance(item, dict) and positive(item.get('id')) and item['id'] not in seen
                    and type(item.get('draft')) is bool and isinstance(item.get('tag_name'), str),
                    'Missing or repeated GitHub release identity')
            seen.add(item['id'])
            tag = item['tag_name']
            if item['draft'] or not tag.startswith('finite-gnome-pilot-'):
                continue
            require(attestation.TAG.fullmatch(tag) and tag not in tags, 'Invalid or duplicate Finite GNOME pilot tag')
            tags.add(tag)
            release_identity(item, tag)
            require(item.get('immutable') is True, 'Public Finite GNOME pilot is mutable')
            pilots.append((stamp(item.get('published_at')), tag, item['id']))
        if len(batch) < 100:
            break
    else:
        raise ValueError('Cannot establish the latest pilot within the release pagination bound')
    require(pilots, 'No published Finite GNOME pilot')
    pilots.sort(reverse=True)
    require(len(pilots) == 1 or pilots[0][0] != pilots[1][0], 'Ambiguous latest Finite GNOME publication time')
    return pilots[0]


def qualified_pin(client, publication):
    # Main may already contain a newer candidate. Only the attested merge
    # identifies the sources used for this particular published image.
    merge = publication['qualificationMerge']
    require(isinstance(merge, str) and attestation.SHA.fullmatch(merge), 'Invalid GNOME qualification merge')
    endpoint = f'contents/{PIN_PATH}?ref={merge}'
    record = client.api(endpoint)
    require(isinstance(record, dict) and record.get('path') == PIN_PATH and record.get('type') == 'file'
            and record.get('url') == f'https://api.github.com/repos/{REPOSITORY}/{endpoint}'
            and record.get('encoding') == 'base64' and positive(record.get('size')) and record['size'] <= PIN_LIMIT
            and isinstance(record.get('content'), str) and len(record['content']) <= 2 * PIN_LIMIT,
            'Invalid Dakota source pin metadata at the qualification merge')
    raw = base64.b64decode(record['content'].replace('\n', ''), validate=True)
    blob = hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest()
    require(len(raw) == record['size'] and blob == record.get('sha'), 'Dakota source pin differs from its Git blob')
    pin = object_json(raw)
    origin.check_pin(pin)
    require(type(pin.get('schema')) is int and pin['schema'] == 1
            and pin.get('image') == 'ghcr.io/projectbluefin/dakota'
            and pin.get('repository') == 'https://github.com/projectbluefin/dakota'
            and pin.get('release') == publication['baseRelease']
            and pin['nativeDigest'] == publication['baseManifest']
            and isinstance(pin.get('update'), dict)
            and pin['update'].get('nativeDigest') == publication['updateManifest'],
            'Published GNOME release differs from the qualified Dakota source pin')
    return pin


def audit(client):
    selected = latest_pilot(client)
    published, tag, release_id = selected
    publication = attestation.read_attested_publication(client, tag)
    require(publication is not None and publication['releaseId'] == release_id and publication['tag'] == tag,
            'Selected Finite GNOME release disappeared or changed')
    pin = qualified_pin(client, publication)
    ids = publication['producerRun'], publication['producerAttempt'], publication['qualificationPr']
    with tempfile.TemporaryDirectory(prefix='finite-gnome-audit-') as directory:
        public = origin.isolated_environment(Path(directory) / 'public')
        origin.verify_origin(pin, ids, public)
        # Recheck tag target, complete asset inventory and publication ordering
        # after signature verification, then reread the anonymous registry alias.
        live_publication(client, publication)
        require(latest_pilot(client) == selected, 'Latest Finite GNOME pilot changed during verification')
        origin.verify_public_manifest('stable', pin['nativeDigest'], public)
    return (f'### Finite GNOME published integrity verified\n\n'
            f'[{tag}](https://github.com/{REPOSITORY}/releases/tag/{tag}) published {published.isoformat()}\n\n'
            f'- Qualification [run {ids[0]}, attempt {ids[1]}](https://github.com/{REPOSITORY}/actions/runs/{ids[0]}/attempts/{ids[1]}) '
            f'from PR #{ids[2]} at `{publication["qualificationMerge"]}`\n'
            f'- Attested release receipt and immutable GitHub asset inventory verified\n'
            f'- Anonymous `{origin.IMAGE}:stable` and qualification signature verified at `{pin["nativeDigest"]}`\n'
            f'- Dakota `{pin["release"]}` with signed vendor digest `{pin["digest"]}`\n'
            f'- Qualified update manifest `{publication["updateManifest"]}`\n')


def main():
    workflow = f'{REPOSITORY}/.github/workflows/dakota-published-audit.yml@refs/heads/main'
    require(os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('GITHUB_REPOSITORY') == REPOSITORY
            and os.environ.get('GITHUB_REF') == 'refs/heads/main' and os.environ.get('GITHUB_REF_PROTECTED') == 'true'
            and os.environ.get('GITHUB_EVENT_NAME') in ('workflow_dispatch', 'schedule')
            and os.environ.get('GITHUB_WORKFLOW_REF') == workflow, 'GNOME integrity audit requires protected main')
    summary = audit(GitHubClient(REPOSITORY))
    print(summary)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as output:
        output.write(summary)


if __name__ == '__main__':
    main()
