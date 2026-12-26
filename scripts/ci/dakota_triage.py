"""Read-only vulnerability triage for packages identified in a signed GNOME origin."""
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import subprocess

from dakota_release_candidate import object_json, require


def text(value):
    return isinstance(value, str) and bool(value.strip())


def indexed_packages(sbom, digest):
    # Syft embeds the original registry bytes. Check these against the signed
    # manifest before using the catalog, without assuming a Fedora RPM database.
    metadata = sbom['source']['metadata']
    manifest = base64.b64decode(metadata['manifest'], validate=True)
    require('sha256:' + hashlib.sha256(manifest).hexdigest() == digest, 'Incorrect embedded GNOME manifest')
    config = object_json(manifest)['config']
    raw = base64.b64decode(metadata['config'], validate=True)
    require(len(raw) == config['size'] and 'sha256:' + hashlib.sha256(raw).hexdigest()
            == config['digest'] == metadata['imageID'], 'Incorrect GNOME image configuration')
    require(sbom['descriptor']['name'] == 'syft'
            and sbom['descriptor']['configuration']['search']['scope'] == 'squashed',
            'Expected the merged GNOME filesystem')
    packages = {}
    for item in sbom['artifacts']:
        key = item.get('id')
        require(text(key) and key not in packages and text(item['type']) and text(item['name'])
                and isinstance(item['version'], str), 'Invalid GNOME package identity')
        packages[key] = (item['type'], item['name'], item['version'])
    require(packages, 'No GNOME package identities')
    return packages


def fresh(timestamp, now, hours):
    require(text(timestamp), 'Missing GNOME scan timestamp')
    parsed = datetime.fromisoformat(timestamp)
    require(parsed.tzinfo is not None and -timedelta(minutes=5) <= now - parsed <= timedelta(hours=hours),
            'Stale or invalid GNOME scan timestamp')
    return parsed + timedelta(hours=hours)


def feed_deadline(db, now):
    return min(fresh(stamp, now, 48) for stamp in (
        db['status']['built'], *(db['providers'][provider]['captured'] for provider in ('github', 'govulndb', 'nvd', 'kev'))))


def summarize(scan, digest, packages, now):
    source, descriptor = scan['source'], scan['descriptor']
    require(source['type'] == 'image' and source['target']['manifestDigest'] == digest,
            'Grype source differs from the signed GNOME manifest')
    db = descriptor['db']
    require(descriptor['name'] == 'grype' and text(descriptor['version']) and db['status']['valid'] is True,
            'Invalid GNOME scanner or database')
    fresh(descriptor['timestamp'], now, 1)
    feed_deadline(db, now)

    distro = scan.get('distro')
    require(distro is None or isinstance(distro, dict), 'Invalid Grype distribution')
    result = {'distroIdentified': bool(distro and text(distro.get('name'))), 'scanner': descriptor['version'], 'scannedAt': descriptor['timestamp'],
              'databaseBuilt': db['status']['built'], 'packagesByType': Counter(p[0] for p in packages.values()),
              'unknownVersions': sum(v.upper() in ('', 'UNKNOWN') for _, _, v in packages.values())}
    for field, matches in (('matches', scan['matches']), ('ignoredMatches', scan.get('ignoredMatches', []))):
        require(isinstance(matches, list), 'Invalid Grype match list')
        advisories, severities, exploited = set(), Counter(), set()
        cpe_only = 0
        for match in matches:
            package, advisory = match['artifact'], match['vulnerability']
            require(packages.get(package['id']) == (package['type'], package['name'], package['version']),
                    'Grype package differs from the GNOME catalog')
            require(text(advisory['id']) and advisory['severity'] in
                    ('Unknown', 'Negligible', 'Low', 'Medium', 'High', 'Critical'), 'Invalid Grype advisory')
            details = match.get('matchDetails')
            require(isinstance(details, list) and details and all(
                isinstance(d, dict) and text(d.get('type')) for d in details), 'Missing Grype match details')
            cpe_only += all(d['type'] == 'cpe-match' for d in details)
            advisories.add(advisory['id'])
            severities[advisory['severity']] += 1
            aliases = match.get('relatedVulnerabilities')
            if aliases is None:
                aliases = []
            require(isinstance(aliases, list) and all(isinstance(a, dict) and text(a.get('id')) for a in aliases),
                    'Invalid Grype aliases')
            for entry in (advisory, *aliases):
                if entry.get('knownExploited'):
                    exploited.add(entry['id'])
        result[field] = {'instances': len(matches), 'advisoryIds': len(advisories),
                         'cpeOnly': cpe_only, 'bySeverity': severities, 'knownExploitedIds': sorted(exploited)}
    return result


def read_inventory_file(path):
    require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= 128 * 1024**2,
            'Missing, irregular or oversized GNOME inventory')
    raw = path.read_bytes()
    return object_json(raw), hashlib.sha256(raw).hexdigest()


def scan_image(public, target, native, digest, *, spdx=None):
    """Catalog the verified image and refresh Grype together in this scan's isolated home."""
    env = {**public, 'GRYPE_CHECK_FOR_APP_UPDATE': 'false'}
    options = dict(cwd=public['HOME'], stdin=subprocess.DEVNULL, timeout=600, check=True)
    outputs = ['-o', f'syft-json={native}']
    if spdx is not None:
        outputs.extend(['-o', f'spdx-json={spdx}'])
    with ThreadPoolExecutor(max_workers=1) as worker:
        refresh = worker.submit(subprocess.run, ['grype', 'db', 'update'], env=env, **options)
        subprocess.run(['syft', 'scan', target, '--scope', 'squashed', *outputs],
                       env={**public, 'SYFT_CHECK_FOR_APP_UPDATE': 'false'}, cwd=public['HOME'],
                       stdin=subprocess.DEVNULL, timeout=1500, check=True)
        refresh.result()

    document, expected_sha = read_inventory_file(native)
    source, artifacts = document.get('source'), document.get('artifacts')
    require(isinstance(source, dict) and source.get('type') == 'image'
            and isinstance(source.get('metadata'), dict) and source['metadata'].get('manifestDigest') == digest,
            'Syft source differs from the signed GNOME manifest')
    require(isinstance(artifacts, list) and artifacts and all(isinstance(p, dict) for p in artifacts),
            'Empty or malformed GNOME package inventory')
    packages = indexed_packages(document, digest)
    hashes = {native.name: expected_sha}
    if spdx is not None:
        exchange, hashes[spdx.name] = read_inventory_file(spdx)
        require(isinstance(exchange.get('spdxVersion'), str) and exchange['spdxVersion'].startswith('SPDX-2.')
                and exchange.get('SPDXID') == 'SPDXRef-DOCUMENT' and isinstance(exchange.get('packages'), list)
                and exchange['packages'], 'Invalid GNOME SPDX inventory')
        del exchange

    path = native.with_name('vulnerabilities.json')
    with path.open('xb') as stream:
        subprocess.run(['grype', 'sbom:' + str(native), '--show-suppressed', '-o', 'json'],
                       env={**env, 'GRYPE_DB_AUTO_UPDATE': 'false'}, stdout=stream, **options)
    with native.open('rb') as stream:
        require(hashlib.file_digest(stream, 'sha256').hexdigest() == expected_sha, 'GNOME SBOM changed during scan')
    require(0 < path.stat().st_size <= 128 * 1024**2, 'Missing or oversized GNOME scan')
    raw = path.read_bytes()
    result = summarize(object_json(raw), digest, packages, datetime.now(timezone.utc))
    hashes[path.name] = hashlib.sha256(raw).hexdigest()
    return document, result, hashes
