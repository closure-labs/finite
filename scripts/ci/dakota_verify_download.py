"""Find the current Finite release or verify its downloaded receipts and ISO."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

import dakota_published_audit as audit
import dakota_release_attestation as attestation
import dakota_release_transport as transport
from dakota_installer_audit import verify_receipts
from dakota_release_candidate import (MAX_EVIDENCE, MAX_PILOT, REPOSITORY, REPOSITORY_ID,
                                      object_json, repository, require)
from dakota_verify_inventory import bounded_file
from release_set import GitHubClient, sha256


def authenticate(client, directory, inline, tag):
    # Verify a private copy of the exact bytes read, independent of the user's
    # download path. No local file is mounted or executed.
    name = transport.publication_asset(tag)
    other = directory / (transport.PUBLICATION_ASSET if name == transport.FINITE_ASSET else transport.FINITE_ASSET)
    require(not other.exists() and not other.is_symlink(), 'Mixed release receipt formats in download directory')
    raw = bounded_file(directory / name, attestation.RECEIPT_LIMIT)
    with tempfile.TemporaryDirectory() as tmp:
        receipt = Path(tmp) / name
        receipt.write_bytes(raw)
        if not inline:
            return attestation.verified_receipt(receipt)
        # Some clients cannot follow temporary storage redirects. Get the
        # inline GitHub bundle by digest and use the same gh signature policy.
        # gh --bundle alone does not check the live numeric repository ID.
        require(repository(client.api('')), 'Unexpected Finite repository identity')
        digest = hashlib.sha256(raw).hexdigest()
        result = client.api(f'attestations/sha256:{digest}?predicate_type=https%3A%2F%2Fslsa.dev%2Fprovenance%2Fv1')
        entries = result.get('attestations') if isinstance(result, dict) else None
        require(isinstance(entries, list) and entries and all(
            isinstance(a, dict) and a.get('repository_id') == REPOSITORY_ID and isinstance(a.get('bundle'), dict)
            for a in entries), 'Missing inline Finite provenance')
        bundle = Path(tmp) / 'provenance.jsonl'
        bundle.write_text(''.join(json.dumps(a['bundle']) + '\n' for a in entries))
        return attestation.verified_receipt(receipt, bundle=bundle)


def selected_release(client, channel):
    return audit.latest_pilot(client) if channel is None else audit.latest_pilot(client, channel)


def verified_release_origin(publication, pin):
    """Do not direct users to a public draft successor before the stable alias moves."""
    ids = publication['producerRun'], publication['producerAttempt'], publication['qualificationPr']
    with tempfile.TemporaryDirectory() as tmp:
        public = audit.origin.isolated_environment(Path(tmp) / 'public')
        if publication['channel'] == 'rc':
            audit.origin.verify_candidate(pin, ids, public)
        else:
            audit.origin.verify_origin(pin, ids, public)


def discover(client, selected, channel):
    if transport.release_channel(selected[1]) in ('rc', 'stable'):
        publication = attestation.read_attested_publication(client, selected[1])
        require(publication and (publication['tag'], publication['releaseId']) == selected[1:],
                'Selected Finite release disappeared or changed')
        verified_release_origin(publication, audit.qualified_pin(client, publication))
        transport.live_publication(client, publication)
        require(selected_release(client, channel) == selected, 'Finite release changed during discovery')


def verify(client, selected, directory, iso=None, inline=False, *, channel=None):
    publication = authenticate(client, directory, inline, selected[1])
    require(publication['schema'] in (2, transport.PUBLICATION_SCHEMA) and
            (publication['tag'], publication['releaseId']) == selected[1:],
            'Receipt is not for the latest release in this channel')
    assets = {asset['name']: asset for asset in publication['assets']}
    data = {}
    for name in transport.SUPPORT_ASSETS:
        raw = bounded_file(directory / name, MAX_EVIDENCE)
        require(len(raw) == assets[name]['size'] and hashlib.sha256(raw).hexdigest() == assets[name]['sha256'],
                'File differs from the attested publication: ' + name)
        data[name] = raw
    pin = audit.qualified_pin(client, publication)
    foundation = audit.qualified_source(client, publication, 'sources/foundation.json')
    qualification = object_json(data['dakota-iso-qualification.json'])
    verify_receipts(publication, pin, foundation, object_json(data['iso-integrity.json']), qualification)
    schemas = (5,) if publication['schema'] == 3 else (4, 5)
    require(all(p['stock']['result']['schema'] in schemas for p in qualification['providers'].values()),
            'Current pilot requires installed AppArmor evidence for both Nix providers')
    if iso is not None:
        require(not iso.is_symlink() and iso.is_file() and iso.stat().st_size == publication['isoSize'] <= MAX_PILOT
                and sha256(iso) == publication['isoSha256'], 'ISO differs from the attested release')
    if publication.get('channel') in ('rc', 'stable'):
        verified_release_origin(publication, pin)
    # Reject a withdrawn or superseded release even if it was valid when
    # downloaded. Check every asset ID, size and digest as well as the tag.
    transport.live_publication(client, publication)
    require(selected_release(client, channel) == selected, 'Latest Finite release changed during verification')
    return publication


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--channel', choices=('stable', 'rc', 'pilot'),
                        help='Require a specific channel. Default preference is stable, then RC, then earlier pilots.')
    parser.add_argument('--receipts', type=Path, help='Directory containing all three JSON receipts and SHA256SUMS')
    parser.add_argument('--iso', type=Path, help='Also verify the complete downloaded or reassembled ISO')
    parser.add_argument('--inline-provenance', action='store_true',
                        help='Ask GitHub for the signed bundle inline if storage redirects are unavailable')
    args = parser.parse_args()
    if os.getenv('GH_HOST', 'github.com') != 'github.com':
        parser.error('Use GitHub.com for Finite public releases')
    if args.receipts is None and (args.iso is not None or args.inline_provenance):
        parser.error('--iso and --inline-provenance require --receipts')
    client = GitHubClient(REPOSITORY)
    try:
        selected = selected_release(client, args.channel)
        if args.receipts is None:
            discover(client, selected, args.channel)
        else:
            result = verify(client, selected, args.receipts, args.iso, args.inline_provenance, channel=args.channel)
            print('Verified current release, provenance and provider receipts.')
            if args.iso is not None:
                print('Verified ISO SHA-256', result['isoSha256'])
            else:
                print('ISO bytes unchecked. Supply --iso before installation.')
        print(f'https://github.com/{REPOSITORY}/releases/tag/{selected[1]}')
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Finite download check failed: {error}\n')


if __name__ == '__main__':
    main()
