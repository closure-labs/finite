"""Inventory old GitHub releases and GHCR versions. Never authorize or execute withdrawal."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import re

from dakota_release_candidate import DIGEST, REPOSITORY, ROOT, matches, object_json, repository, require, stamp
from github_api import GitHubReadError, get_json
from image_identity import PRODUCTS
from release_set import canonical, validate_payload
from release_versions import CHANNELS, release_version

REPO = 'repos/' + REPOSITORY
PACKAGES = 'orgs/closure-labs/packages/container/'
API = 'https://api.github.com/'
PROFILES = ('finite', 'finite-dev', 'finite-native', 'finite-native-dev')
LEGACY = {'finite', 'latest', 'finite-dev', 'finite-native', 'finite-native-dev', 'finite-vintage', 'finite-vintage-dev'}
# The old pilot has its own package. The same name in the shared package
# denotes the replacement and must never be classified by its prefix.
ALIASES = {'finite': LEGACY, 'finite-gnome': {'stable'}}
PAGE = 100
PREREQUISITES = [
    'independent-hardware-pass-for-the-attested-finite-rc',
    'same-iso-and-manifest-in-an-immutable-stable-release',
    'verified-public-stable-origin-and-github-latest',
    'fresh-scheduled-main-inventory-of-that-published-replacement',
    'administrator-review-of-all-live-references-and-explicit-withdrawal-authority',
]


def positive(value):
    return type(value) is int and value > 0


def collection(read, endpoint):
    rows = []
    for page in range(1, 101):
        batch = read(f'{endpoint}?per_page={PAGE}&page={page}')
        require(isinstance(batch, list) and len(batch) <= PAGE and all(isinstance(row, dict) for row in batch),
                'Malformed inventory page')
        rows.extend(batch)
        if len(batch) < PAGE:
            return rows
    raise ValueError('Incomplete paginated inventory')


def references(root):
    # Proposals are references to investigate, never evidence of approval.
    pin = object_json((root / 'sources/dakota.json').read_bytes())
    protected = defaultdict(set)
    for kind, digest in [('pinned-base', pin['nativeDigest']), ('pinned-update', pin['update']['nativeDigest'])]:
        require(matches(DIGEST, digest), 'Invalid pinned origin')
        protected[digest].add(kind)
    for path in sorted((root / 'automation/decisions/releases').glob('*.json')):
        proposal = object_json(path.read_bytes())
        require(proposal.get('kind') == 'release-set' and proposal.get('schema') == 1
                and hashlib.sha256(canonical(proposal)).hexdigest() == path.stem, 'Unexpected release proposal')
        for row in validate_payload(proposal['payload'])['channels'].values():
            protected[row['imageDigest']].add(row['tag'])
    return protected


def release_kind(tag):
    if any(tag.startswith(c + '-') and release_version(tag[len(c) + 1:]) for c in CHANNELS):
        return 'vintage'
    if re.fullmatch(r'finite-gnome-pilot-[1-9][0-9]*-[1-9][0-9]*', tag):
        return 'gnome-pilot'
    if re.fullmatch(r'finite-finite(?:-dev)?(?:-next)?-0[.]8[.]0', tag):
        return 'prior-channel-layout'
    if re.fullmatch(r'v0[.][0-9]+[.][0-9]+', tag):
        return 'early-release'
    return 'protected-or-unclassified'


def release_identity(row):
    number, tag = row['id'], row['tag_name']
    require(positive(number) and row['url'] == f'{API}{REPO}/releases/{number}'
            and matches(r'[A-Za-z0-9_][A-Za-z0-9_./+-]{0,254}', tag),
            'Invalid GitHub release identity')
    return number, tag


def releases(read):
    latest = read(REPO + '/releases/latest', missing=True)
    current = release_identity(latest) if latest is not None else None
    rows, seen, tags = [], set(), set()
    for row in collection(read, REPO + '/releases'):
        number, tag = release_identity(row)
        require(number not in seen and tag not in tags and type(row['draft']) is bool
                and type(row['prerelease']) is bool, 'Ambiguous GitHub releases')
        seen.add(number)
        tags.add(tag)
        holds = []
        if row['draft'] or not row.get('published_at'):
            holds.append('not-published')
        else:
            stamp(row['published_at'])
        if row.get('immutable') is not True:
            holds.append('immutability-unverified')
        if current == (number, tag):
            holds.append('github-latest')
        kind = release_kind(tag)
        if kind == 'protected-or-unclassified':
            holds.append('outside-legacy-release-scope')
        elif kind in ('prior-channel-layout', 'early-release'):
            holds.append('manual-historical-classification')
        rows.append(dict(id=number, tag=tag, kind=kind, immutable=row.get('immutable') is True, draft=row['draft'],
                         publishedAt=row.get('published_at'), prerelease=row['prerelease'], holds=holds))
    again = read(REPO + '/releases/latest', missing=True)
    require(current == (release_identity(again) if again is not None else None)
            and (not current or any((row['id'], row['tag']) == current for row in rows)),
            'GitHub Latest changed during inventory')
    return {'latest': current and dict(id=current[0], tag=current[1]), 'releases': sorted(rows, key=lambda r: r['id'])}


def package_identity(info, package):
    require(info['name'] == package and info['package_type'] == 'container'
            and info['owner']['login'] == 'closure-labs' and repository(info['repository'])
            and positive(info['id']) and type(info['version_count']) is int and info['version_count'] >= 0,
            'Unverified package ownership or version count')
    return info['id'], info['version_count']


def versions(read, package, protected):
    endpoint = PACKAGES + package
    identity = package_identity(read(endpoint), package)
    listing = collection(read, endpoint + '/versions')
    require(len(listing) == identity[1] and package_identity(read(endpoint), package) == identity,
            'Package version inventory changed or incomplete')
    ids, digests, tags = set(), set(), {}
    groups = []
    for item in listing:
        number, digest = item['id'], item['name']
        metadata = item['metadata']
        names = metadata['container']['tags']
        require(positive(number) and number not in ids and item['url'] == f'{API}{endpoint}/versions/{number}'
                and matches(DIGEST, digest) and digest not in digests and metadata['package_type'] == 'container'
                and isinstance(names, list), 'Ambiguous package version identity')
        ids.add(number)
        digests.add(digest)
        for name in names:
            require(matches(r'[A-Za-z0-9_][A-Za-z0-9._-]{0,127}', name) and name not in tags,
                    'Ambiguous GHCR tag mapping')
            tags[name] = number
        legacy = ALIASES[package].intersection(names)
        others = sorted(set(names) - legacy)
        references_ = sorted(protected.get(digest, ()))
        holds = []
        if not names:
            holds.append('untagged-or-referenced-manifest')
        if others:
            holds.append('protected-or-unrecognized-tags')
        if references_:
            holds.append('referenced-digest')
        if legacy:
            holds.append('manual-reference-review')
        groups.append(dict(versionId=number, digest=digest, legacyTags=sorted(legacy), otherTags=others,
                           references=references_, holds=holds))
    # Legacy Cosign tags are separate versions. Hold the referenced image as
    # well. Untagged OCI referrers require an independent registry audit.
    for group in groups:
        prefix = group['digest'].replace(':', '-') + '.'
        if any(prefix + suffix in tags for suffix in ('sig', 'att', 'sbom')):
            group['holds'].append('signature-or-attestation-reference')
    return dict(packageId=identity[0], tagToVersionId=dict(sorted(tags.items())),
                missingAliases=sorted(ALIASES[package] - tags.keys()), versions=sorted(groups, key=lambda g: g['versionId']))


def inventory(read=get_json, root=ROOT):
    result = dict(schema=1, repository=REPOSITORY, status='held', authorizesWithdrawal=False,
                  independentChecksRequired=PREREQUISITES, packages={}, gaps=[])
    require(repository(read(REPO)), 'Unexpected Finite repository')
    require(LEGACY == {tag for name in PROFILES for tag in PRODUCTS[name][1]}, 'Legacy alias contract changed')
    protected = references(root)
    try:
        result['github'] = releases(read)
        if not result['github']['latest']:
            result['gaps'].append('github-latest-unavailable')
    except GitHubReadError:
        result['gaps'].append('github-release-access-unavailable')
    except (AttributeError, KeyError, TypeError, ValueError):
        result['gaps'].append('github-releases-ambiguous-or-incomplete')
    for package in ALIASES:
        try:
            current = versions(read, package, protected)
        except GitHubReadError:
            result['gaps'].append(package + ':package-administrator-read-required')
        except (AttributeError, KeyError, TypeError, ValueError):
            result['gaps'].append(package + ':ambiguous-or-incomplete-package-versions')
        else:
            result['packages'][package] = current
            if current['missingAliases']:
                result['gaps'].append(package + ':missing-aliases-require-investigation')
    result['observedAt'] = datetime.now(timezone.utc).isoformat()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        result = inventory()
    except (GitHubReadError, OSError, AttributeError, KeyError, TypeError, ValueError):
        parser.exit(2, 'Inventory unavailable. Confirm repository read access and local release references.\n')
    print(json.dumps(result, indent=2))
    # Never behave as a green workflow gate, even on a complete inventory.
    return 2 if result['gaps'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
