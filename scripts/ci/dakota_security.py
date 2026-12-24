"""Admission checks for the canonical Finite OCI. Never authorize a historical pilot."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

import dakota_release_candidate as candidate
import dakota_triage as triage
from dakota_release_candidate import ROOT, matches, object_json, require

IMAGE = 'ghcr.io/closure-labs/finite'
POLICY = 'sources/dakota-security.json'
MAX_FILE = 128 * 1024**2
CATALOG = 'sbom.syft.json'
SCAN = 'vulnerabilities.json'
RECEIPT = 'security.json'


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def scope(pin, foundation):
    require(pin['nativeImage'] == IMAGE and matches(candidate.COMMIT, foundation)
            and all(matches(candidate.DIGEST, pin[k]) for k in ('nativeDigest', 'digest'))
            and pin['digest'] != pin['nativeDigest'], 'Invalid canonical Finite security inputs')
    return sha(canonical({'dakota': pin, 'foundation': foundation}))


def dispositions(policy, now):
    require(policy.keys() == {'schema', 'dispositions'} and type(policy['schema']) is int
            and policy['schema'] == 1 and isinstance(policy['dispositions'], list), 'Invalid security policy')
    reviewed = set()
    for item in policy['dispositions']:
        require(item.keys() == {'status', 'evidenceSha256', 'analysis', 'expiresAt', 'justification'}
                and item['status'] == 'not_affected' and triage.text(item['analysis'])
                and item['justification'] in ('vulnerable_code_not_present', 'vulnerable_code_not_in_execute_path',
                                              'vulnerable_code_cannot_be_controlled_by_adversary',
                                              'inline_mitigations_already_exist')
                and matches(candidate.SHA, item['evidenceSha256']) and item['evidenceSha256'] not in reviewed
                and now < candidate.stamp(item['expiresAt']) <= now + timedelta(days=30),
                'Invalid, duplicate or expired Finite not-affected review')
        reviewed.add(item['evidenceSha256'])
    return reviewed


def file_hashes(document):
    result = {}
    for file in document.get('files', []):
        location = file['location']
        key = location['layerID'], location['path']
        digests = [d['value'] for d in (file.get('digests') or []) if d['algorithm'] == 'sha256']
        require(key not in result and len(digests) <= 1, 'Ambiguous Syft file evidence')
        result[key] = digests[0] if digests else None
    return result


def fingerprint(inputs, package, match, files):
    # A package ID or an advisory ID alone never establishes applicability.
    locations = package.get('locations')
    if not locations or not package.get('metadata'):
        return None
    hashes = []
    for location in locations:
        layer, path = location['layerID'], location['path']
        digest = files.get((layer, path))
        if not matches(candidate.DIGEST, layer) or not triage.text(path) or not matches(candidate.SHA, digest):
            return None
        hashes.append(digest)
    # EPSS and aggregate risk are volatile rankings. A change in actual
    # advisory evidence (including aliases, severity or KEV) invalidates review.
    def advisory(entry):
        return {k: v for k, v in entry.items() if k not in ('epss', 'risk')}

    identity = dict(match, vulnerability=advisory(match['vulnerability']),
                    relatedVulnerabilities=[advisory(item) for item in match.get('relatedVulnerabilities') or []])
    return sha(canonical({'inputs': inputs, 'component': package, 'fileSha256': hashes, 'match': identity}))


def assess(sbom, scan, pin, foundation, policy, now):
    inputs = scope(pin, foundation)
    require(isinstance(sbom['artifacts'], list) and isinstance(scan['matches'], list), 'Invalid Finite inventory')
    digest = pin['nativeDigest']
    require(sbom['source']['type'] == 'image' and sbom['source']['metadata']['manifestDigest'] == digest,
            'Syft source differs from the canonical Finite origin')
    index = triage.indexed_packages(sbom, digest)
    descriptor = scan['descriptor']
    triage.fresh(descriptor['timestamp'], now, 24)
    scanned = datetime.fromisoformat(descriptor['timestamp'])
    report = triage.summarize(scan, digest, index, scanned)
    db = descriptor['db']
    triage.fresh(db['status']['built'], now, 48)
    for provider in ('github', 'govulndb', 'nvd', 'kev'):
        triage.fresh(db['providers'][provider]['captured'], now, 48)

    reviewed = dispositions(policy, now)
    packages = {item['id']: item for item in sbom['artifacts']}
    files = file_hashes(sbom)
    component_inputs = {'pins': inputs, 'syft': sbom['descriptor'].get('version'), 'grype': descriptor['version']}
    evidence = []
    critical = exploited = 0
    for match in scan['matches'] + scan.get('ignoredMatches', []):
        entries = [match['vulnerability'], *(match.get('relatedVulnerabilities') or [])]
        for entry in entries:
            kev = entry.get('knownExploited')
            require(kev is None or isinstance(kev, list) and all(isinstance(k, dict) for k in kev),
                    'Malformed known exploited evidence')
            require(entry.get('severity') in ('Unknown', 'Negligible', 'Low', 'Medium', 'High', 'Critical'),
                    'Invalid advisory severity')
        urgent = any(entry['severity'] == 'Critical' for entry in entries)
        known = any(entry.get('knownExploited') for entry in entries)
        if urgent or known:
            critical += urgent
            exploited += known
            evidence.append(fingerprint(component_inputs, packages[match['artifact']['id']], match, files))
    blocked = sum(key not in reviewed for key in evidence)
    return {'schema': 1, 'inputsSha256': inputs, 'scannedAt': report['scannedAt'],
            'packages': len(index), 'critical': critical, 'knownExploited': exploited,
            'blocked': blocked, 'evidenceSha256': evidence}


def check(result):
    print(f"Finite origin: {result['packages']} packages, {result['critical']} critical, "
          f"{result['knownExploited']} known exploited, {result['blocked']} unresolved matches.")
    require(not result['blocked'], 'Unresolved critical or known exploited Finite findings block delivery')


def verify_upload(job, artifacts, producer, attempt, pin, foundation, policy, now):
    start, end = candidate.step_window(job, 'Prepare verified Dakota validation inputs')
    window = candidate.step_window(job, 'Retain Finite security evidence')
    require(end <= window[0] <= window[1] <= candidate.step_window(job, 'Retain prepared Dakota validation inputs')[0],
            'Invalid Finite security upload order')
    name = f'finite-security-{producer.run}-{attempt}'
    limit = 2 * MAX_FILE + candidate.MAX_EVIDENCE
    artifact = candidate.native_artifact(artifacts, producer, name, window, limit)
    with candidate.archive(artifact, limit, 180, {CATALOG, SCAN, RECEIPT}) as bundle:
        zipped, files = bundle
        receipt = object_json(candidate.small(bundle, RECEIPT))
        documents = {}
        for key in (CATALOG, SCAN):
            require(files[key].file_size <= MAX_FILE, 'Oversized Finite scan')
            raw = b''.join(candidate.archive_read.chunks(zipped, files[key]))
            require(sha(raw) == receipt['sha256'][key], 'Security file digest mismatch')
            documents[key] = object_json(raw)
    result = assess(documents[CATALOG], documents[SCAN], pin, foundation, policy, now)
    scanned = datetime.fromisoformat(result['scannedAt'])
    require(start <= scanned <= end + timedelta(seconds=1)
            and canonical(receipt) == canonical(dict(result, revision=producer.revision, run=producer.run,
                                                      attempt=attempt, sha256=receipt['sha256']))
            and receipt['sha256'].keys() == {CATALOG, SCAN}, 'Security evidence differs from this preparation')
    check(result)


def local_policy():
    path = ROOT / POLICY
    return object_json(path.read_bytes()) if path.exists() else {'schema': 1, 'dispositions': []}


def execute(args):
    import dakota_native_origin as origin
    from dakota_published_audit import read_inventory_file

    pin = object_json((ROOT / 'sources/dakota.json').read_bytes())
    foundation = candidate.providers.foundation_revision()
    scope(pin, foundation)
    output = args.output.absolute()
    with tempfile.TemporaryDirectory(prefix='finite-scan-') as scratch:
        public = origin.isolated_environment(Path(scratch) / 'public')
        if args.action == 'signed':
            ids = args.run, args.attempt, args.pr
            require(all(n > 0 for n in ids) and args.attempt <= 999, 'Invalid qualification identity')
            origin.verify_candidate(pin, ids, public)
            target = 'registry:' + IMAGE + '@' + pin['nativeDigest']
            identity = dict(run=args.run, attempt=args.attempt, pr=args.pr)
        else:
            archive = args.archive.absolute()
            require(origin.native_layer.verify(archive, pin, 'base') == pin['nativeDigest'],
                    'Unqualified Finite origin')
            target = 'oci-archive:' + str(archive)
            identity = dict(revision=os.environ['GITHUB_SHA'], run=int(os.environ['GITHUB_RUN_ID']),
                            attempt=int(os.environ['GITHUB_RUN_ATTEMPT']))
        output.mkdir(mode=0o700)
        native = output / CATALOG
        subprocess.run(['syft', 'scan', target, '--scope', 'squashed', '-o', f'syft-json={native}'],
                       env={**public, 'SYFT_CHECK_FOR_APP_UPDATE': 'false'}, cwd=public['HOME'],
                       stdin=subprocess.DEVNULL, timeout=1500, check=True)
        sbom, catalog_sha = read_inventory_file(native)
        index = triage.indexed_packages(sbom, pin['nativeDigest'])
        _, scan_sha = triage.scan_packages(public, native, catalog_sha, index, pin['nativeDigest'])
        scan, observed = read_inventory_file(output / SCAN)
        require(observed == scan_sha, 'Grype output changed')
        result = assess(sbom, scan, pin, foundation, local_policy(), datetime.now(timezone.utc))
        receipt = dict(result, **identity, sha256={CATALOG: catalog_sha, SCAN: scan_sha})
        (output / RECEIPT).write_bytes(canonical(receipt) + b'\n')
        check(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    for action in ('prepare', 'signed'):
        command = actions.add_parser(action)
        command.add_argument('--output', type=Path, required=True)
        if action == 'prepare':
            command.add_argument('--archive', type=Path, required=True)
        else:
            for field in ('run', 'attempt', 'pr'):
                command.add_argument('--' + field, type=int, required=True)
    execute(parser.parse_args())


if __name__ == '__main__':
    main()
