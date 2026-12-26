"""Check the newest public Finite GNOME pilot against its signed bootc origin."""
import base64
import hashlib
import json
import subprocess
import os
import re
from pathlib import Path
import tempfile

import dakota_installer_audit as installer
import dakota_native_origin as origin
import dakota_release_attestation as attestation
import dakota_triage as triage
import dakota_vendor_inventory as vendor
from dakota_release_candidate import REPOSITORY, object_json, require, stamp
from dakota_release_transport import (PILOT_IMAGE, live_publication, positive, release_channel,
                                      release_identity, version)
from release_set import GitHubClient


PIN_PATH = 'sources/dakota.json'
PIN_LIMIT = 64 * 1024
MAX_PAGES = 10


def latest_pilot(client, channel=None, *, allow_missing=False, preceding=None):
    """GitHub orders releases by creation, which can precede publication by days."""
    releases = {key: [] for key in ('stable', 'rc', 'pilot')}
    require(channel is None or channel in releases, 'Unknown release channel')
    seen, tags = set(), set()
    for page in range(1, MAX_PAGES + 1):
        batch = client.api(f'releases?per_page=100&page={page}')
        require(isinstance(batch, list) and len(batch) <= 100, 'Invalid GitHub release page')
        for item in batch:
            require(isinstance(item, dict) and positive(item.get('id')) and item['id'] not in seen
                    and type(item.get('draft')) is bool and isinstance(item.get('tag_name'), str),
                    'Missing or repeated GitHub release identity')
            seen.add(item['id'])
            tag = item['tag_name']
            if item['draft'] or not (tag.startswith('finite-gnome-pilot-') or re.match(r'v[0-9]{4}\.', tag)):
                continue
            require(attestation.TAG.fullmatch(tag) and tag not in tags, 'Invalid or duplicate Finite GNOME pilot tag')
            tags.add(tag)
            release_identity(item, tag)
            require(item.get('immutable') is True, 'Public Finite GNOME pilot is mutable')
            releases[release_channel(tag)].append((stamp(item.get('published_at')), tag, item['id']))
        if len(batch) < 100:
            break
    else:
        raise ValueError('Cannot establish the latest pilot within the release pagination bound')
    # Explicit requests never fall back to a different channel. Until stable
    # exists, the first cutover RC takes precedence over historical pilots.
    group = channel or next((key for key, values in releases.items() if values), 'pilot')
    selected = releases[group]
    if preceding is not None:
        require(group == 'stable' and selected, 'No published stable to activate')
        selected.sort(reverse=True)
        require(selected[0][1:] == preceding and all(row[0] < selected[0][0]
                and version(row[1]) < version(preceding[0]) for row in selected[1:]),
                'Activation must select the unique newest stable')
        selected = selected[1:]
    if allow_missing and not selected:
        return None
    require(selected, 'No published Finite release for ' + group)
    selected.sort(reverse=True)
    require(len(selected) == 1 or selected[0][0] != selected[1][0], 'Ambiguous latest Finite publication time')
    if group != 'pilot':
        require(version(selected[0][1]) == max(version(tag) for _, tag, _ in selected),
                'Latest Finite publication regresses in version')
    return selected[0]


def qualified_source(client, publication, path):
    # Main may already contain a newer candidate. Only the attested merge
    # identifies the sources used for this particular published image.
    merge = publication['qualificationMerge']
    require(isinstance(merge, str) and attestation.SHA.fullmatch(merge), 'Invalid GNOME qualification merge')
    endpoint = f'contents/{path}?ref={merge}'
    record = client.api(endpoint)
    require(isinstance(record, dict) and record.get('path') == path and record.get('type') == 'file'
            and record.get('url') == f'https://api.github.com/repos/{REPOSITORY}/{endpoint}'
            and record.get('encoding') == 'base64' and positive(record.get('size')) and record['size'] <= PIN_LIMIT
            and isinstance(record.get('content'), str) and len(record['content']) <= 2 * PIN_LIMIT,
            'Invalid Dakota source pin metadata at the qualification merge')
    raw = base64.b64decode(record['content'].replace('\n', ''), validate=True)
    blob = hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw, usedforsecurity=False).hexdigest()
    require(len(raw) == record['size'] and blob == record.get('sha'), 'Dakota source pin differs from its Git blob')
    return object_json(raw)


def qualified_pin(client, publication):
    pin = qualified_source(client, publication, PIN_PATH)
    origin.check_pin(pin)
    require(type(pin.get('schema')) is int and pin['schema'] == 1
            and pin.get('image') == 'ghcr.io/projectbluefin/dakota'
            and pin.get('repository') == 'https://github.com/projectbluefin/dakota'
            and pin.get('release') == publication['baseRelease']
            and pin['nativeImage'] == publication.get('nativeImage', PILOT_IMAGE)
            and pin['nativeDigest'] == publication['baseManifest']
            and isinstance(pin.get('update'), dict)
            and pin['update'].get('nativeDigest') == publication['updateManifest'],
            'Published GNOME release differs from the qualified Dakota source pin')
    return pin


def read_inventory_file(path):
    require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= 128 * 1024**2,
            'Missing, irregular or oversized GNOME inventory')
    raw = path.read_bytes()
    return object_json(raw), hashlib.sha256(raw).hexdigest()


def inventory(pin, publication, public, output):
    """Catalog the signed origin only. No ISO, installed Nix store or release decisions."""
    digest = pin['nativeDigest']
    reference = f'{pin["nativeImage"]}@{digest}'
    output.mkdir(mode=0o700)
    native = output / 'sbom.syft.json'
    spdx = output / 'sbom.spdx.json'
    # Pull by immutable manifest with an isolated home and no GitHub token.
    subprocess.run(['syft', 'scan', 'registry:' + reference, '--scope', 'squashed',
                    '-o', f'syft-json={native}', '-o', f'spdx-json={spdx}'],
                   env={**public, 'SYFT_CHECK_FOR_APP_UPDATE': 'false'}, cwd=public['HOME'],
                   stdin=subprocess.DEVNULL, timeout=1500, check=True)
    document, syft_sha = read_inventory_file(native)
    source, packages = document.get('source'), document.get('artifacts')
    require(isinstance(source, dict) and source.get('type') == 'image'
            and isinstance(source.get('metadata'), dict) and source['metadata'].get('manifestDigest') == digest,
            'Syft source differs from the signed GNOME manifest')
    require(isinstance(packages, list) and packages and all(isinstance(p, dict) for p in packages), 'Empty or malformed GNOME package inventory')
    index = triage.indexed_packages(document, digest)
    count = len(index)
    del document, packages
    exchange, spdx_sha = read_inventory_file(spdx)
    require(isinstance(exchange.get('spdxVersion'), str) and exchange['spdxVersion'].startswith('SPDX-2.')
            and exchange.get('SPDXID') == 'SPDXRef-DOCUMENT' and isinstance(exchange.get('packages'), list)
            and exchange['packages'], 'Invalid GNOME SPDX inventory')
    report, scan_sha = triage.scan_packages(public, native, syft_sha, index, digest)
    receipt = {'schema': 2, 'triage': report, 'image': reference, 'release': publication['tag'],
               'qualificationMerge': publication['qualificationMerge'], 'packages': count,
               'sha256': {native.name: syft_sha, spdx.name: spdx_sha, 'vulnerabilities.json': scan_sha}}
    (output / 'inventory.json').write_text(json.dumps(receipt, indent=2) + '\n')
    return count, report


def audit(client, *, output=None, verify_iso=False, vendor_output=None, tag=None, release_id=None):
    # During the post-publication check the stable alias must still point to
    # the previous release. A scheduled check must verify the stable alias.
    channel = release_channel(tag) if tag is not None else None
    require(channel != 'pilot', 'An exact candidate audit requires a Finite release')
    selected = latest_pilot(client, channel)
    require((tag is None and release_id is None)
            or (positive(release_id) and selected[1:] == (tag, release_id)), 'Requested release is superseded or unbound')
    candidate = tag is not None or release_channel(selected[1]) == 'rc'
    published, tag, release_id = selected
    publication = attestation.read_attested_publication(client, tag)
    require(publication is not None and publication['releaseId'] == release_id and publication['tag'] == tag,
            'Selected Finite GNOME release disappeared or changed')
    pin = qualified_pin(client, publication)
    ids = publication['producerRun'], publication['producerAttempt'], publication['qualificationPr']
    with tempfile.TemporaryDirectory(prefix='finite-gnome-audit-') as directory:
        public = origin.isolated_environment(Path(directory) / 'public')
        if candidate:
            origin.verify_candidate(pin, ids, public)
        else:
            origin.verify_origin(pin, ids, public)
        note = ''
        foundation = None
        if verify_iso:
            foundation = qualified_source(client, publication, 'sources/foundation.json')
            note += installer.verify_installer(publication, pin, foundation, public)
        if vendor_output is not None:
            vendor_output.mkdir(mode=0o700)
            graph = vendor.verify(pin, public, vendor_output, publication)
            note += (f'- Verified the signed Dakota BuildStream inventory at `{graph["manifestDigest"]}` '
                     f'with {graph["elements"]} elements and {graph["sources"]} sources. '
                     'Build inputs can include dependencies absent from the deployed system.\n')
        if output is not None:
            count, report = inventory(pin, publication, public, output)
            matches = report['matches']
            note += (f'- Syft identified {count} packages in the signed origin, '
                    f'{report["unknownVersions"]} with unknown versions.\n'
                    f'- Grype reported {matches["instances"]} matches across {matches["advisoryIds"]} advisory IDs, '
                    f'{matches["bySeverity"]["Critical"]} critical matches and '
                    f'{len(matches["knownExploitedIds"])} known exploited IDs including aliases. '
                    f'Suppressed matches reported separately: {report["ignoredMatches"]["instances"]}.\n'
                    f'- {matches["cpeOnly"]} matches used only product and version matching (CPE). '
                    f'Grype identified a distribution: {report["distroIdentified"]}.\n'
                    '- Partial package coverage only. No full OS, installer or installed Nix coverage. '
                    'This scan grants no security approval.\n')
        # Recheck tag target, complete asset inventory and publication ordering
        # after signature verification, then reread the anonymous registry alias.
        live_publication(client, publication)
        require(latest_pilot(client, channel) == selected, 'Latest Finite release changed during verification')
        alias = 'stable'
        if candidate:
            origin.verify_candidate(pin, ids, public)
            alias = 'candidate-' + pin['nativeDigest'].removeprefix('sha256:')
        elif publication.get('schema') == 3:
            origin.verify_origin(pin, ids, public)
        else:
            origin.verify_public_manifest('stable', pin['nativeDigest'], public)
    summary = (f'### Finite published integrity verified\n\n'
               f'[{tag}](https://github.com/{REPOSITORY}/releases/tag/{tag}) published {published.isoformat()}\n\n'
               f'- Qualification [run {ids[0]}, attempt {ids[1]}](https://github.com/{REPOSITORY}/actions/runs/{ids[0]}/attempts/{ids[1]}) '
               f'from PR #{ids[2]} at `{publication["qualificationMerge"]}`\n'
               f'- Attested release receipt and immutable GitHub asset inventory verified\n'
               f'- Anonymous `{pin["nativeImage"]}:{alias}` and qualification signature verified at `{pin["nativeDigest"]}`\n'
               f'- Dakota `{pin["release"]}` with signed vendor digest `{pin["digest"]}`\n'
               f'- Qualified update manifest `{publication["updateManifest"]}`\n' + note)
    return summary, pin, foundation


def main():
    workflow = f'{REPOSITORY}/.github/workflows/dakota-published-audit.yml@refs/heads/main'
    require(os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('GITHUB_REPOSITORY') == REPOSITORY
            and os.environ.get('GITHUB_REF') == 'refs/heads/main' and os.environ.get('GITHUB_REF_PROTECTED') == 'true'
            and os.environ.get('GITHUB_EVENT_NAME') in ('workflow_dispatch', 'schedule')
            and os.environ.get('GITHUB_WORKFLOW_REF') == workflow, 'GNOME integrity audit requires protected main')
    requested = os.environ.get('GNOME_INVENTORY', 'false')
    require(requested in ('true', 'false'), 'Invalid inventory request')
    daily = os.environ['GITHUB_EVENT_NAME'] == 'schedule'
    output = Path(os.environ['RUNNER_TEMP']) / 'gnome-inventory' if daily or requested == 'true' else None
    upstream = os.environ.get('GNOME_VENDOR_INVENTORY', 'false')
    require(upstream == 'false' or (upstream == 'true' and not daily), 'Vendor inventory requires manual dispatch')
    vendor_output = Path(os.environ['RUNNER_TEMP']) / 'gnome-vendor' if upstream == 'true' else None
    verify_iso = os.environ.get('GNOME_VERIFY_ISO', 'false')
    require(verify_iso == 'false' or (verify_iso == 'true' and os.environ['GITHUB_EVENT_NAME'] == 'workflow_dispatch'),
            'Installer verification requires an explicit manual request')
    tag = os.environ.get('FINITE_AUDIT_TAG') or None
    identifier = os.environ.get('FINITE_AUDIT_RELEASE_ID') or None
    require(not daily or (tag is None and identifier is None), 'A scheduled inventory cannot target a candidate')
    require((tag is None and identifier is None)
            or (tag and identifier and re.fullmatch(r'[1-9][0-9]{0,19}', identifier)),
            'Candidate verification requires an exact release tag and numeric release ID')
    summary, _, _ = audit(GitHubClient(REPOSITORY), output=output, verify_iso=verify_iso == 'true',
                          vendor_output=vendor_output, tag=tag, release_id=int(identifier) if identifier else None)
    print(summary)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as output:
        output.write(summary)


if __name__ == '__main__':
    main()
