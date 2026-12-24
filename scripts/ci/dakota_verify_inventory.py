"""Check an original Actions ZIP against a trusted digest and a previously authenticated pilot receipt."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import zipfile

import archive_read
import dakota_triage as triage
import dakota_vendor_inventory as vendor
from dakota_release_attestation import RECEIPT_LIMIT
from dakota_release_candidate import COMMIT, DIGEST, matches, object_json, require
from dakota_release_transport import PILOT_IMAGE as IMAGE, publication_bytes
from release_set import canonical


REPORT_LIMIT = 128 * 1024**2
FILES = {
    'origin': {'inventory.json': 1024**2, 'sbom.syft.json': REPORT_LIMIT,
               'sbom.spdx.json': REPORT_LIMIT, 'vulnerabilities.json': REPORT_LIMIT},
    'vendor': {'vendor-inventory.json': 1024**2, 'vendor.spdx.json': vendor.MAX_SBOM},
}


def bounded_file(path, limit):
    require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= limit,
            'Expected a bounded regular file')
    with path.open('rb') as source:
        data = source.read(limit + 1)
    require(0 < len(data) <= limit, 'Invalid input size')
    return data


def verified_members(path, digest, limits, *, size=None):
    """Yield only bounded, named members of an independently identified Actions ZIP."""
    require(matches(DIGEST, digest), 'Expected sha256: followed by 64 lowercase hex digits')
    # Parse the same bytes that passed the independently supplied digest.
    raw = bounded_file(path, sum(limits.values()) + 1024**2)
    require(size is None or len(raw) == size, 'Actions ZIP size mismatch')
    require('sha256:' + hashlib.sha256(raw).hexdigest() == digest, 'Actions ZIP digest mismatch')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        require(len(archive.infolist()) == len(limits), 'Unexpected GNOME artifact member count')
        entries = dict(archive_read.members(archive, max_files=len(limits), max_bytes=sum(limits.values())))
        require(entries.keys() == limits.keys(), 'Unexpected GNOME artifact members')
        for name, entry in entries.items():
            require(entry.orig_filename == name and entry.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
                    and 0 < entry.file_size <= limits[name], 'Invalid GNOME artifact member')
            yield name, b''.join(archive_read.chunks(archive, entry))


def evidence(path, digest, kind):
    documents, hashes = {}, {}
    for name, data in verified_members(path, digest, FILES[kind]):
        hashes[name] = hashlib.sha256(data).hexdigest()
        documents[name] = object_json(data)
    return documents, hashes


def verify_spdx(document, digest, packages, image):
    require(document.get('SPDXID') == 'SPDXRef-DOCUMENT' and document.get('spdxVersion') == 'SPDX-2.3'
            and document.get('name') == image and isinstance(document.get('packages'), list)
            and isinstance(document.get('relationships'), list), 'Unexpected GNOME SPDX document')
    roots, indexed = [], {}
    for item in document['packages']:
        require(isinstance(item, dict) and isinstance(item.get('SPDXID'), str), 'Invalid SPDX package')
        if item.get('primaryPackagePurpose') == 'CONTAINER':
            roots.append(item)
            continue
        # Syft appends the package ID to each SPDX package identifier.
        key = item['SPDXID'].rsplit('-', 1)[-1]
        require(item['SPDXID'].startswith('SPDXRef-Package-') and key not in indexed, 'Invalid SPDX package ID')
        indexed[key] = (item.get('name'), item.get('versionInfo', ''))
    require(indexed == {key: (name, version) for key, (_, name, version) in packages.items()},
            'SPDX packages differ from the Syft inventory')
    described = [edge for edge in document['relationships'] if edge.get('relationshipType') == 'DESCRIBES']
    require(len(roots) == 1 and roots[0].get('name') == image and roots[0].get('versionInfo') == digest
            and roots[0].get('checksums') == [{'algorithm': 'SHA256', 'checksumValue': digest[7:]}]
            and described == [{'spdxElementId': 'SPDXRef-DOCUMENT', 'relationshipType': 'DESCRIBES',
                               'relatedSpdxElement': roots[0]['SPDXID']}], 'SPDX describes a different image')


def verify_origin(files, hashes, digest, binding, image):
    receipt = files['inventory.json']
    hashes.pop('inventory.json')
    native = files['sbom.syft.json']
    source = native['source']
    require(source['type'] == 'image' and source['name'] == image and source['version'] == digest
            and source['metadata']['manifestDigest'] == digest, 'Syft source differs from the pilot')
    packages = triage.indexed_packages(native, digest)
    verify_spdx(files['sbom.spdx.json'], digest, packages, image)
    scan = files['vulnerabilities.json']
    # Historical evidence must have had fresh feeds at scan time. This is not
    # a new scan, and later advisories are outside its coverage.
    scanned = datetime.fromisoformat(scan['descriptor']['timestamp'])
    require(scanned.tzinfo is not None and scanned <= datetime.now(timezone.utc) + timedelta(minutes=5),
            'Invalid archived GNOME scan time')
    report = triage.summarize(scan, digest, packages, scanned)
    # Initial schema 2 receipts predate the distribution and CPE breakdown.
    if image == IMAGE and 'distroIdentified' not in receipt['triage']:
        report.pop('distroIdentified')
        for group in ('matches', 'ignoredMatches'):
            report[group].pop('cpeOnly')
    expected = {**binding, 'schema': 2, 'image': image + '@' + digest,
                'packages': len(packages), 'sha256': hashes, 'triage': report}
    require(canonical(receipt) == canonical(expected), 'GNOME inventory receipt differs from its pilot or evidence')
    return {'scope': 'origin-packages', 'packages': len(packages), 'scannedAt': report['scannedAt'],
            'databaseBuilt': report['databaseBuilt'], 'matches': report['matches']['instances']}


def verify_vendor(files, hashes, digest, binding):
    receipt = files['vendor-inventory.json']
    require(matches(re.escape(vendor.VENDOR + '@') + DIGEST, receipt.get('image'))
            and matches(COMMIT, receipt.get('revision')) and matches(DIGEST, receipt.get('manifestDigest')),
            'Invalid Dakota vendor receipt identity')
    graph = vendor.summarize(files['vendor.spdx.json'], receipt['revision'])
    expected = {**binding, 'schema': 1, 'scope': 'buildstream-dependencies', 'authorizesPublication': False,
                'nativeDigest': digest, 'sha256': hashes['vendor.spdx.json'], 'image': receipt['image'],
                'revision': receipt['revision'], 'manifestDigest': receipt['manifestDigest'], **graph}
    require(canonical(receipt) == canonical(expected), 'Dakota build receipt differs from its pilot or evidence')
    return {'scope': expected['scope'], 'elements': graph['elements'], 'sources': graph['sources']}


def critical_summary(scan):
    """Count verified active observations. Related CVEs are review leads, never automatic merges."""
    packages, rows = set(), {}
    for match in scan['matches']:
        advisory = match['vulnerability']
        if advisory['severity'] != 'Critical':
            continue
        name, package = advisory['id'], match['artifact']['id']
        packages.add(package)
        row = rows.setdefault(name, {'instances': 0, 'packages': set(), 'cpeOnly': 0, 'relatedCves': set()})
        row['instances'] += 1
        row['packages'].add(package)
        row['cpeOnly'] += all(detail['type'] == 'cpe-match' for detail in match['matchDetails'])
        row['relatedCves'].update(item['id'] for item in match.get('relatedVulnerabilities') or []
                                  if re.fullmatch(r'CVE-[0-9]{4}-[0-9]{4,}', item['id']))
    return {'instances': sum(row['instances'] for row in rows.values()), 'packages': len(packages),
            'byAdvisory': [{'id': name, 'instances': row['instances'], 'packages': len(row['packages']),
                            'cpeOnly': row['cpeOnly'], 'relatedCves': sorted(row['relatedCves'])}
                           for name, row in sorted(rows.items())]}


def verify(kind, archive, digest, publication, *, critical=False):
    require(not critical or kind == 'origin', 'A critical summary requires an origin inventory')
    raw = bounded_file(publication, RECEIPT_LIMIT)
    pilot = object_json(raw)
    require(publication_bytes(pilot) == raw, 'Expected the canonical authenticated pilot receipt')
    binding = {'release': pilot['tag'], 'qualificationMerge': pilot['qualificationMerge']}
    files, hashes = evidence(archive, digest, kind)
    if kind == 'origin':
        details = verify_origin(files, hashes, pilot['baseManifest'], binding, pilot.get('nativeImage', IMAGE))
    else:
        details = verify_vendor(files, hashes, pilot['baseManifest'], binding)
    if critical:
        details['criticalSummary'] = critical_summary(files['vulnerabilities.json'])
    return {**binding, **details, 'nativeDigest': pilot['baseManifest'], 'artifactDigest': digest,
            'authorizesPublication': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=FILES)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--digest', required=True, help='Independent sha256: digest from the trusted audit run')
    parser.add_argument('--publication', type=Path, required=True, help='Already authenticated Finite publication receipt')
    parser.add_argument('--critical-summary', action='store_true',
                        help='Count active critical matches by advisory and distinct package ID (origin only)')
    args = parser.parse_args()
    try:
        result = verify(args.kind, args.archive, args.digest, args.publication, critical=args.critical_summary)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, zipfile.BadZipFile, RecursionError) as error:
        parser.exit(1, f'GNOME inventory verification failed: {error}\n')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
