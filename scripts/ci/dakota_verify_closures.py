"""Compare two installed GNOME Home Manager path lists from one complete Actions attempt, offline."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import zipfile
import zlib

import dakota_provider_evidence as providers
import dakota_release_candidate as candidate
from dakota_release_candidate import COMMIT, MAX_EVIDENCE, REPOSITORY_ID, matches, object_json, require
from dakota_verify_inventory import bounded_file, verified_members
from decision_packets import decode_json
from release_set import canonical


validate_home_store = runpy.run_path(str(candidate.ROOT / 'scripts/dakota/home-store.py'))['validate_home_store']
FINAL = 'dakota-iso-qualification.json'
STOCK = 'stock-qualification.json'
HOME = 'home-closure.json'
HOME_LIMITS = {1: 6 * 1024**2, 2: 24 * 1024**2}
PREFIX = r'/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-'
MEMBERS = {
    'preparation': {name: MAX_EVIDENCE for name in candidate.EVIDENCE_FILES - {FINAL}},
    'qualification': {name: MAX_EVIDENCE for name in candidate.EVIDENCE_FILES},
    **{'stock-' + provider: {STOCK: MAX_EVIDENCE} for provider in providers.PROVIDERS},
    **{'home-closure-' + provider: {HOME: max(HOME_LIMITS.values())} for provider in providers.PROVIDERS},
}


def archives(args):
    rows = decode_json(bounded_file(args.artifacts, MAX_EVIDENCE))
    require(isinstance(rows, list) and len(rows) == len(MEMBERS), 'Expected six GitHub artifact records')
    prefix = 'finite-gnome' if rows[0]['name'].startswith('finite-gnome-') else 'finite'
    names = {f'{prefix}-{key}-{args.run}-{args.attempt}': key for key in MEMBERS}
    files, ids = {}, set()
    run = rows[0]['workflow_run']
    require(type(run['id']) is int and run['id'] == args.run and run['head_sha'] == args.revision
            and type(run['repository_id']) is int and type(run['head_repository_id']) is int
            and run['repository_id'] == run['head_repository_id'] == REPOSITORY_ID,
            'Artifact metadata differs from the expected Finite run or head')
    for row in rows:
        name = row['name']
        require(name in names and type(row['id']) is int and row['id'] > 0 and row['id'] not in ids
                and type(row['size_in_bytes']) is int and row['size_in_bytes'] > 0,
                'Invalid, unexpected or duplicate artifact')
        require(canonical(row['workflow_run']) == canonical(run), 'Artifacts come from different workflow runs')
        ids.add(row['id'])
        key = names.pop(name)
        files[key] = dict(verified_members(args.directory / (name + '.zip'), row['digest'],
                                           MEMBERS[key], size=row['size_in_bytes']))
    return files


def home_paths(raw, stock, record):
    require(canonical(object_json(stock)) == canonical(record), 'Stock receipt differs from final qualification')
    home = object_json(raw)
    schema = home.get('schema')
    require(type(schema) is int and schema in HOME_LIMITS, 'Unsupported Home Manager evidence schema')
    require(len(raw) <= HOME_LIMITS[schema], 'Home Manager evidence exceeds its schema size limit')
    paths, generation = home.pop('paths'), home.pop('generation')
    require(isinstance(paths, list) and 2 <= len(paths) <= 16384
            and all(matches(PREFIX + r'[A-Za-z0-9+._?=-]{1,211}', path) for path in paths)
            and paths == sorted(set(paths)), 'Expected unique sorted Nix store paths')
    require(matches(PREFIX + 'home-manager-generation', generation) and generation in paths,
            'Missing or invalid active Home Manager generation')
    store = None
    if schema == 2:
        store = home.pop('store', None)
        require(validate_home_store(store, generation) == paths,
                'Home Manager paths differ from the verified store inventory')
    expected = {key: record[key] for key in ('provider', 'sourceRevision', 'runId', 'runAttempt')}
    expected.update(schema=schema, scope='installed-vm-home-manager-generation', authorizesPublication=False,
                    isoSha256=record['result']['isoSha256'], bootID=record['result']['desktop']['bootID'],
                    stockQualificationSha256=hashlib.sha256(stock).hexdigest(), pathCount=len(paths))
    require(canonical(home) == canonical(expected), 'Home Manager evidence differs from the stock desktop receipt')
    return generation, set(paths), store


def verify(args):
    require(args.run > 0 and 1 <= args.attempt <= 999 and matches(COMMIT, args.revision),
            'Expected a positive run, attempt and full source commit')
    require(args.foundation == providers.foundation_revision(), 'Foundation revision differs from the trusted checkout')
    files = archives(args)
    prepared, package = files['preparation'], files['qualification']
    require(all(package[k] == v for k, v in prepared.items()), 'Final package differs from preparation')
    pin = object_json((candidate.ROOT / 'sources/dakota.json').read_bytes())
    checkpoint, attempt = candidate.exact_checkpoint(prepared, pin, args)
    require(attempt == args.attempt, 'Only a complete single-attempt qualification is supported')
    inputs = object_json(prepared['inputs.json'])
    receipt = object_json(prepared['prepared-inputs.json'])
    update = object_json(prepared['iso-update-integrity.json'])
    require(type(inputs['schema']) is int and type(receipt['schema']) is int
            and candidate.descriptor(prepared['inputs.json']) == checkpoint['pilot/inputs.json']
            and update['manifestDigest'] == inputs['updateManifest']
            and update['archiveSha256'] == checkpoint['update.oci.tar']['sha256'],
            'Prepared pilot input or update digest mismatch')
    combined = object_json(package[FINAL])
    require(type(combined['schema']) is int, 'Invalid final qualification schema')
    providers.validate(combined, receipt, attempt, historical_closures=True)
    # Validation requires a common stock schema independent of the Home Manager inventory format.
    stock_schema = combined['providers']['community']['stock']['result']['schema']
    require(len({targets['stock']['result']['desktop']['bootID'] for targets in combined['providers'].values()})
            == len(providers.PROVIDERS), 'Providers reused the same desktop boot')
    details, paths, stores = {}, {}, {}
    for provider in providers.PROVIDERS:
        stock = combined['providers'][provider]['stock']
        generation, paths[provider], store = home_paths(files['home-closure-' + provider][HOME],
                                                        files['stock-' + provider][STOCK], stock)
        if store is not None:
            stores[provider] = store
        details[provider] = dict(generation=generation, pathCount=len(paths[provider]),
                                 desktopAppArmor=stock['result']['desktop']['foundation']['apparmor'])
    require(not stores or stores.keys() == paths.keys(), 'Guest inventories must use the same schema')
    common = paths['community'] & paths['determinate']
    for provider, group in paths.items():
        details[provider]['onlyPaths'] = sorted(group - common)
    report = dict(schema=2 if stores else 1, scope='installed-vm-home-manager-path-comparison', authorizesPublication=False,
                  runId=str(args.run), runAttempt=str(attempt), sourceRevision=args.revision,
                  foundationRevision=args.foundation, isoSha256=combined['isoSha256'], kitSha256=combined['kitSha256'],
                  stockSchema=stock_schema, providers=details, commonPathCount=len(common), commonPaths=sorted(common))
    if stores:
        mismatches = {}
        for path in report['commonPaths']:
            left, right = stores['community'][path], stores['determinate'][path]
            if left != right:
                mismatches[path] = [key for key in sorted(left) if left[key] != right[key]]
        report.update(storeComparedPathCount=len(common), storeMismatches=mismatches)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='Original ZIPs named <artifact-name>.zip')
    parser.add_argument('--artifacts', type=Path, required=True, help='Independent GitHub artifact metadata array')
    parser.add_argument('--run', type=int, required=True)
    parser.add_argument('--attempt', type=int, required=True)
    parser.add_argument('--head', dest='revision', required=True)
    parser.add_argument('--foundation', required=True, help='Expected Foundation commit at the qualified head')
    try:
        result = verify(parser.parse_args())
    except (OSError, ValueError, TypeError, AttributeError, KeyError, zipfile.BadZipFile, zlib.error, RecursionError) as error:
        parser.exit(1, f'GNOME closure verification failed: {error}\n')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
