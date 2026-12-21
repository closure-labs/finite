"""Stage and publish an exact, independently qualified Dakota physical pilot."""
import hashlib
from pathlib import Path
import re
import subprocess
import tempfile

from release_set import canonical, sha256


REPOSITORY = 'closure-labs/finite'
PUBLICATION_ASSET = 'finite-gnome-publication.json'
KIND = 'dakota-pilot-publication'
ISO = 'finite-gnome-dakota.iso'
PART_BYTES = 1900 * 1024 * 1024
MAX_ASSET_BYTES = 2_000_000_000
PUBLICATION_SCHEMA = 2
SUPPORT_ASSETS = ('SHA256SUMS', 'dakota-iso-qualification.json', 'iso-integrity.json')
CANDIDATE_INTS = ('producerRun', 'producerAttempt', 'qualificationPr', 'isoSize',
                  'pilotArtifactId', 'evidenceArtifactId')
CANDIDATE_PATTERNS = {
    'sourceRevision': r'[0-9a-f]{40}', 'qualificationMerge': r'[0-9a-f]{40}',
    'isoSha256': r'[0-9a-f]{64}', 'qualificationSha256': r'[0-9a-f]{64}',
    'baseManifest': r'sha256:[0-9a-f]{64}', 'updateManifest': r'sha256:[0-9a-f]{64}',
    'pilotArtifactDigest': r'sha256:[0-9a-f]{64}', 'evidenceArtifactDigest': r'sha256:[0-9a-f]{64}',
    'baseRelease': r'stable-[0-9]{8}',
}
CANDIDATE_KEYS = set(CANDIDATE_INTS) | set(CANDIDATE_PATTERNS)
PUBLISHER_KEYS = {'publisherRun', 'publisherAttempt', 'publisherRevision'}
RESERVATION = re.compile(
    r'(?m)^<!-- finite-dakota-pilot:([0-9a-f]{64}):([1-9][0-9]*):([1-9][0-9]*):([0-9a-f]{40}) -->$'
)
NOTES = '''This signed Dakota ISO includes both Nix providers. The installed system sets up Determinate Nix automatically on first boot. To choose community Nix, run `sudo /etc/finite-nix/select-provider community` in the live session before installation.

The ISO includes Foundation. On first login, Finite creates your editable flake in `~/.config/home-manager`. Connect to the internet for the first desktop session so Home Manager can download your applications and activate the profile. No separate provisioning kit is required.

Use an authorized spare machine for hardware qualification. Start in an empty directory. Follow the [physical pilot instructions](https://github.com/closure-labs/finite/blob/{revision}/docs/dakota-physical-pilot.md) to authenticate the three JSON receipts and `SHA256SUMS` from this release, then choose one download method.

### Download one ISO from GitHub Actions

Sign in to GitHub and download `finite-gnome-dakota-{run}-{attempt}.iso` from the [qualification run](https://github.com/closure-labs/finite/actions/runs/{run}) within seven days of qualification.

```sh
mv finite-gnome-dakota-{run}-{attempt}.iso finite-gnome-dakota.iso
awk '$2 == "finite-gnome-dakota.iso" || $2 == "iso-integrity.json" || $2 == "dakota-iso-qualification.json"' SHA256SUMS |
  sha256sum --check
```

### Download the permanent release parts

Download all numbered ISO parts from this release into the same directory.

```sh
export LC_ALL=C
cat finite-gnome-dakota.iso.part[0-9][0-9] > finite-gnome-dakota.iso
sha256sum --check SHA256SUMS
```

Check the image and embedded payload against the qualification receipt as described in the guide before writing the ISO to test media.
'''


def positive(value):
    return type(value) is int and value > 0


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def validate_candidate(candidate):
    if (not isinstance(candidate, dict) or set(candidate) != CANDIDATE_KEYS
            or any(not positive(candidate[key]) for key in CANDIDATE_INTS)
            or any(not matches(pattern, candidate[key]) for key, pattern in CANDIDATE_PATTERNS.items())
            or candidate['baseManifest'] == candidate['updateManifest']
            or candidate['pilotArtifactId'] == candidate['evidenceArtifactId']
            or candidate['isoSize'] > 100 * PART_BYTES):
        raise ValueError('Invalid Dakota pilot candidate')


def validate_publisher(publisher):
    if (not isinstance(publisher, dict) or set(publisher) != PUBLISHER_KEYS
            or not positive(publisher['publisherRun']) or not positive(publisher['publisherAttempt'])
            or not matches(r'[0-9a-f]{40}', publisher['publisherRevision'])):
        raise ValueError('Invalid Dakota pilot publisher identity')


def release_tag(candidate):
    return f"finite-gnome-pilot-{candidate['producerRun']}-{candidate['producerAttempt']}"


def asset_names(size, *, schema=PUBLICATION_SCHEMA):
    parts = tuple(f'{ISO}.part{index:02}' for index in range((size + PART_BYTES - 1) // PART_BYTES))
    # Hardware reviews and revocations still verify the original immutable
    # inventory for releases that predate the embedded Nix payload.
    legacy = ('nix-provisioning.tar.gz',) if schema == 1 else ()
    return parts, sorted((*parts, *SUPPORT_ASSETS, *legacy))


def validate_publication(payload):
    keys = CANDIDATE_KEYS | PUBLISHER_KEYS | {'schema', 'kind', 'tag', 'releaseId', 'assets'}
    if (not isinstance(payload, dict) or set(payload) != keys or type(payload['schema']) is not int
            or payload['schema'] not in (1, PUBLICATION_SCHEMA)
            or payload['kind'] != KIND or not positive(payload['releaseId'])):
        raise ValueError('Invalid Dakota publication receipt')
    validate_candidate({key: payload[key] for key in CANDIDATE_KEYS})
    validate_publisher({key: payload[key] for key in PUBLISHER_KEYS})
    if payload['tag'] != release_tag(payload) or not isinstance(payload['assets'], list):
        raise ValueError('Dakota publication has an invalid tag or asset list')
    parts, names = asset_names(payload['isoSize'], schema=payload['schema'])
    inventory = payload['assets']
    if (len(inventory) != len(names)
            or any(not isinstance(item, dict) or set(item) != {'name', 'id', 'size', 'sha256'}
                   or not positive(item['id']) or not positive(item['size'])
                   or item['size'] > MAX_ASSET_BYTES or not matches(r'[0-9a-f]{64}', item['sha256'])
                   for item in inventory)
            or [item['name'] for item in inventory] != names
            or len({item['id'] for item in inventory}) != len(inventory)):
        raise ValueError('Dakota publication has an invalid asset inventory')
    by_name = {item['name']: item for item in inventory}
    if (any(by_name[name]['size'] != min(PART_BYTES, payload['isoSize'] - index * PART_BYTES)
            for index, name in enumerate(parts))
            or by_name['dakota-iso-qualification.json']['sha256'] != payload['qualificationSha256']):
        raise ValueError('Dakota publication assets differ from the qualified ISO or receipt')
    return payload


def publication_bytes(payload):
    return canonical(validate_publication(payload)) + b'\n'


def local_inventory(directory, candidate):
    parts, names = asset_names(candidate['isoSize'])
    if directory.is_symlink() or sorted(item.name for item in directory.iterdir()) != names:
        raise ValueError('Dakota pilot staging contains an unexpected asset inventory')
    records, whole = {}, hashlib.sha256()
    for name in names:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('Dakota pilot staging requires regular assets')
        size = path.stat().st_size
        if not 0 < size <= MAX_ASSET_BYTES:
            raise ValueError('Dakota pilot asset exceeds the release size limit or is empty')
        if name in parts:
            part = hashlib.sha256()
            with path.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    part.update(chunk)
                    whole.update(chunk)
            digest = part.hexdigest()
        else:
            digest = sha256(path)
        records[name] = {'name': name, 'size': size, 'sha256': digest}
    if (whole.hexdigest() != candidate['isoSha256']
            or any(records[name]['size'] != min(PART_BYTES, candidate['isoSize'] - index * PART_BYTES)
                   for index, name in enumerate(parts))
            or records['dakota-iso-qualification.json']['sha256'] != candidate['qualificationSha256']):
        raise ValueError('Staged Dakota pilot differs from its qualified input')
    checksums = f"{candidate['isoSha256']}  {ISO}\n" + ''.join(
        f"{item['sha256']}  {name}\n" for name, item in records.items() if name != 'SHA256SUMS')
    with (directory / 'SHA256SUMS').open('rb') as stream:
        if stream.read(len(checksums) + 1) != checksums.encode('ascii'):
            raise ValueError('Staged Dakota pilot checksums do not describe its exact assets')
    return records


def release_identity(item, tag, release_id=None):
    author = item.get('author') if isinstance(item, dict) else None
    if (not isinstance(item, dict) or item.get('tag_name') != tag or not positive(item.get('id'))
            or (release_id is not None and item['id'] != release_id)
            or type(item.get('draft')) is not bool or item.get('prerelease') is not True
            or not isinstance(author, dict) or author.get('login') != 'github-actions[bot]'
            or author.get('id') != 41898282):
        raise ValueError('GitHub release is not the exact Actions Dakota pilot prerelease')
    return item


def require_repository(client):
    if client.repository != REPOSITORY:
        raise ValueError('Dakota pilot releases require closure-labs/finite')


def find_release(client, tag):
    found = None
    for page in range(1, 101):
        batch = client.api(f'releases?per_page=100&page={page}')
        for item in batch:
            if item.get('tag_name') == tag:
                if found is not None:
                    raise ValueError('Duplicate Dakota pilot releases use the reserved tag')
                found = release_identity(item, tag)
        if len(batch) < 100:
            return found
    raise ValueError('Dakota pilot release lookup exceeded its bound')


def reservation_hash(candidate, inventory):
    return hashlib.sha256(canonical({'candidate': candidate, 'assets': list(inventory.values())})).hexdigest()


def release_body(identity, publisher, candidate):
    return NOTES.format(revision=publisher['publisherRevision'], run=candidate['producerRun'],
                        attempt=candidate['producerAttempt']) + (
        f"\n<!-- finite-dakota-pilot:{identity}:{publisher['publisherRun']}:"
        f"{publisher['publisherAttempt']}:{publisher['publisherRevision']} -->\n"
    )


def reservation_publisher(release, identity):
    markers = RESERVATION.findall(release.get('body') or '')
    if len(markers) != 1 or markers[0][0] != identity:
        raise ValueError('Existing Dakota pilot release reservation differs from its exact inputs')
    _, run, attempt, revision = markers[0]
    return {'publisherRun': int(run), 'publisherAttempt': int(attempt), 'publisherRevision': revision}


def starter_asset(item):
    return item['state'] == 'starter' and item['size'] == 0 and item['digest'] is None


def verify_inventory(client, release_id, expected, *, complete=False, staging=False):
    remote = client.assets(release_id)
    if set(remote) - set(expected) or (complete and set(remote) != set(expected)):
        raise ValueError('Remote Dakota pilot asset inventory differs from its reservation')
    if len({item['id'] for item in remote.values()}) != len(remote):
        raise ValueError('Remote Dakota pilot repeats an asset identity')
    for name, item in remote.items():
        wanted = expected[name]
        if staging and 'id' not in wanted and starter_asset(item):
            continue
        if (item['state'] != 'uploaded' or item['size'] != wanted['size'] or item['digest'] != wanted['sha256']
                or ('id' in wanted and item['id'] != wanted['id'])):
            raise ValueError('Remote Dakota pilot asset differs or is incomplete: ' + name)
    return remote


def manifest_record(payload):
    content = publication_bytes(payload)
    return {'name': PUBLICATION_ASSET, 'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()}


def live_publication(client, payload, *, missing=False):
    """Return the exact public immutable release or an allowed release-ID 404."""
    require_repository(client)
    validate_publication(payload)
    release_id, tag = payload['releaseId'], payload['tag']
    item = client.api(f'releases/{release_id}', missing=missing)
    if item is None and missing:
        return None
    release = release_identity(item, tag, release_id)
    if release['draft'] or release.get('immutable') is not True or client.tag_target(tag) != payload['qualificationMerge']:
        raise ValueError('Dakota pilot is not the protected immutable public release')
    expected = {asset['name']: asset for asset in payload['assets']}
    expected[PUBLICATION_ASSET] = manifest_record(payload)
    verify_inventory(client, release_id, expected, complete=True)
    return release


def check_draft(client, release, candidate, identity, publisher):
    release_id, tag = release['id'], release['tag_name']
    current = release_identity(client.api(f'releases/{release_id}'), tag, release_id)
    if (not current['draft'] or current.get('immutable') is not False
            or current.get('target_commitish') != candidate['qualificationMerge']
            or (current.get('body') or '').rstrip('\n') != release_body(identity, publisher, candidate).rstrip('\n')
            or client.tag_target(tag) not in (None, candidate['qualificationMerge'])):
        raise ValueError('Dakota pilot draft identity or reserved tag changed')


def upload_missing(client, release, candidate, identity, publisher, path, expected):
    release_id = release['id']
    for _ in range(2):
        item = verify_inventory(client, release_id, expected, staging=True).get(path.name)
        if item is not None and not starter_asset(item):
            return
        check_draft(client, release, candidate, identity, publisher)
        if item is not None:
            # GitHub can leave an empty `starter` after an upload fails. Only
            # delete the exact ID after rereading its metadata on the owned draft.
            if client.get_asset(item['id']) != item:
                raise ValueError('Dakota pilot upload placeholder changed: ' + path.name)
            client.delete_asset(item['id'])
            if path.name in verify_inventory(client, release_id, expected, staging=True):
                raise ValueError('Dakota pilot upload placeholder was replaced: ' + path.name)
            check_draft(client, release, candidate, identity, publisher)
        failure = None
        try:
            client.upload(release_id, path)
        except (RuntimeError, subprocess.SubprocessError) as error:
            failure = error
        item = verify_inventory(client, release_id, expected, staging=True).get(path.name)
        if item is not None and not starter_asset(item):
            return
        if item is None:
            if failure is not None:
                raise failure
            break
    raise ValueError('GitHub did not retain the uploaded Dakota pilot asset: ' + path.name)


def publish(client, candidate, assets, publisher, receipt):
    """Stage the exact draft and write the canonical receipt before attestation."""
    require_repository(client)
    validate_candidate(candidate)
    validate_publisher(publisher)
    assets, receipt = Path(assets), Path(receipt)
    expected = local_inventory(assets, candidate)
    tag, identity = release_tag(candidate), reservation_hash(candidate, expected)
    release = find_release(client, tag)
    if release is None:
        if client.tag_target(tag) is not None:
            raise ValueError('Dakota pilot tag is already reserved without a release')
        request = {'tag_name': tag, 'target_commitish': candidate['qualificationMerge'],
                   'name': 'Finite GNOME physical pilot ' + candidate['baseRelease'],
                   'draft': True, 'prerelease': True, 'make_latest': 'false',
                   'body': release_body(identity, publisher, candidate)}
        try:
            release = release_identity(client.api('releases', 'POST', request), tag)
        except (RuntimeError, subprocess.SubprocessError):
            release = find_release(client, tag)
            if release is None:
                raise
    publisher = reservation_publisher(release, identity)
    release_id = release['id']
    remote = client.assets(release_id)
    # The receipt may already exist after an interrupted finalization. It can
    # only describe a complete product inventory with the same server IDs.
    if PUBLICATION_ASSET in remote:
        if set(remote) != set(expected) | {PUBLICATION_ASSET}:
            raise ValueError('Dakota pilot receipt exists for an incomplete or unexpected inventory')
    elif release['draft']:
        for name in expected:
            upload_missing(client, release, candidate, identity, publisher, assets / name, expected)
        remote = verify_inventory(client, release_id, expected, complete=True)
    else:
        raise ValueError('Public Dakota pilot has no canonical publication receipt')
    payload = {'schema': PUBLICATION_SCHEMA, 'kind': KIND, **candidate, **publisher, 'tag': tag, 'releaseId': release_id,
               'assets': [{**item, 'id': remote[name]['id']} for name, item in expected.items()]}
    expected = {item['name']: item for item in payload['assets']}
    expected[PUBLICATION_ASSET] = manifest_record(payload)
    if release['draft']:
        check_draft(client, release, candidate, identity, publisher)
        with tempfile.TemporaryDirectory(prefix='finite-dakota-receipt-') as temporary:
            manifest = Path(temporary) / PUBLICATION_ASSET
            manifest.write_bytes(publication_bytes(payload))
            upload_missing(client, release, candidate, identity, publisher, manifest, expected)
        verify_inventory(client, release_id, expected, complete=True)
    else:
        live_publication(client, payload)
    content = publication_bytes(payload)
    try:
        with receipt.open('xb') as output:
            output.write(content)
    except FileExistsError:
        if (receipt.is_symlink() or not receipt.is_file() or receipt.stat().st_size != len(content)
                or receipt.read_bytes() != content):
            raise ValueError('Local Dakota publication receipt differs from the reserved bytes') from None
    return payload


def finalize(client, payload, *, recheck):
    """Make an attested exact draft visible as an immutable non-latest prerelease."""
    require_repository(client)
    validate_publication(payload)
    release_id, tag = payload['releaseId'], payload['tag']
    release = release_identity(client.api(f'releases/{release_id}'), tag, release_id)
    if not release['draft']:
        return live_publication(client, payload)
    if payload['schema'] != PUBLICATION_SCHEMA:
        raise ValueError('Cannot promote a legacy Dakota pilot draft')
    expected = {asset['name']: asset for asset in payload['assets']}
    candidate = {key: payload[key] for key in CANDIDATE_KEYS}
    publisher = {key: payload[key] for key in PUBLISHER_KEYS}
    identity = reservation_hash(candidate, {name: {key: value for key, value in item.items() if key != 'id'}
                                           for name, item in expected.items()})
    # Expensive staging and attestation can outlive the qualification or its
    # protected inputs. Only a new public write needs fresh authorization.
    recheck(payload)
    # Re-read the draft and every asset after the external checks finish.
    check_draft(client, release, candidate, identity, publisher)
    expected[PUBLICATION_ASSET] = manifest_record(payload)
    verify_inventory(client, release_id, expected, complete=True)
    try:
        client.publish(release_id, prerelease=True)
    except (RuntimeError, subprocess.SubprocessError):
        current = release_identity(client.api(f'releases/{release_id}'), tag, release_id)
        if current['draft']:
            raise
    return live_publication(client, payload)
