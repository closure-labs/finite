#!/usr/bin/env python3
"""Resolve approved Bluefin bases and reconcile their published channels."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

identity_spec = importlib.util.spec_from_file_location('image_identity', Path(__file__).with_name('image_identity.py'))
identity_module = importlib.util.module_from_spec(identity_spec)
identity_spec.loader.exec_module(identity_module)
image_identity = identity_module.identity

ROOT = Path(__file__).resolve().parents[2]
PROJECT = 'closure-labs/finite'
REPOSITORY = 'ghcr.io/' + PROJECT
PROFILES = {name: recipe for name, recipe in identity_module.PRODUCTS.items()
            if name not in identity_module.NATIVE_PRODUCTS}
NATIVE_PROFILES = {name: identity_module.PRODUCTS[name] for name in sorted(identity_module.NATIVE_PRODUCTS)}
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
CHANNELS = ('stable', 'latest')
TRANSIENT = re.compile(r'too many requests|429|50[0-9]|timeout|timed out|connection reset|connection refused|temporary failure|no such host|server misbehaving|network is unreachable|unexpected EOF|TLS handshake', re.I)


class MissingPublisherSignature(RuntimeError):
    """Cosign found no legacy publisher signature for the exact digest."""


def digest(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError(f'Invalid image digest: {value!r}')
    return value


def recipes(root=ROOT, *, include_native=False):
    import yaml

    result, foundations = {}, {}
    profiles = {**PROFILES, **NATIVE_PROFILES} if include_native else PROFILES
    for profile, (foundation, tags) in profiles.items():
        recipe = yaml.safe_load((root / 'recipes' / f'{profile}.yml').read_text())
        base = f'ghcr.io/ublue-os/{foundation}'
        if (recipe['version'] != 1 or recipe['name'] != 'finite'
                or recipe['base-image'] != base or recipe['alt-tags'] != tags
                or recipe['labels']['io.finite.profile'] != profile):
            raise ValueError(f'Unexpected recipe identity: {profile}')
        architecture = recipe['labels'].get('io.finite.boot-architecture')
        expected = 'native-composefs' if profile in NATIVE_PROFILES else None
        if architecture != expected:
            raise ValueError(f'Unexpected boot architecture: {profile}')
        channel, _, pinned = recipe['image-version'].partition('@')
        if channel not in CHANNELS:
            raise ValueError(f'{profile} must track an approved Bluefin channel with an immutable digest')
        approved = digest(pinned)
        if foundation in foundations and foundations[foundation] != (channel, approved):
            raise ValueError(f'Inconsistent approved digests for {foundation}')
        foundations[foundation] = (channel, approved)
        result[profile] = {'base': base, 'channel': channel, 'digest': approved, 'tags': tags}
    return result


def recipe(profile, root=ROOT):
    """Read a supported recipe without adding it to automatic publication."""
    return recipes(root, include_native=profile in NATIVE_PROFILES)[profile]


def inspect(reference, raw=False, allow_missing=False):
    """Retry only transient reads, at most 134 seconds per registry request."""
    command = ['skopeo', '--command-timeout', '30s', 'inspect', '--override-os', 'linux',
               '--override-arch', 'amd64', '--raw' if raw else '--no-tags', 'docker://' + reference]
    for attempt in range(4):
        try:
            result = subprocess.run(command, capture_output=True, timeout=30, check=False)
            if result.returncode == 0:
                return result.stdout if raw else json.loads(result.stdout)
            message = result.stderr.decode(errors='replace')
            # An auth error or generic HTTP 404 is not evidence of a missing tag.
            if allow_missing and re.search(r'manifest unknown|MANIFEST_UNKNOWN', message):
                return None
            if not TRANSIENT.search(message):
                raise RuntimeError(f'Cannot inspect {reference}: {message.strip()}')
        except subprocess.TimeoutExpired:
            message = 'request timed out'
        if attempt == 3:
            raise RuntimeError(f'Cannot inspect {reference}: retry budget exhausted: {message.strip()}')
        print(f'Retrying registry read for {reference} ({attempt + 1}/3)', file=sys.stderr)
        time.sleep(2 ** (attempt + 1))
    raise AssertionError('unreachable')


def resolve(base, channel='stable'):
    if channel not in CHANNELS:
        raise ValueError(f'Unsupported Bluefin channel: {channel}')
    raw = inspect(base + ':' + channel, raw=True)
    manifest = json.loads(raw)
    resolved = 'sha256:' + hashlib.sha256(raw).hexdigest()
    if 'manifests' in manifest:
        matches = [m for m in manifest['manifests'] if m.get('platform', {}).get('os') == 'linux'
                   and m.get('platform', {}).get('architecture') == 'amd64'
                   and m.get('platform', {}).get('variant', '') in ('', 'v1')]
        if len(matches) != 1:
            raise ValueError(f'{base}: expected exactly one linux/amd64 manifest')
        resolved = digest(matches[0]['digest'])
    info = inspect(base + '@' + resolved)
    if info['Architecture'] != 'amd64' or info['Os'] != 'linux':
        raise ValueError(f'{base}: upstream platform is not linux/amd64')
    return digest(resolved)


def authenticate(base, image_digest, root=ROOT, *, detect_missing=False):
    """Authenticate the publisher separately from registry digest integrity."""
    policy = json.loads((root / 'sources/bluefin-trust.json').read_text())
    if (policy.get('schema') != 1 or policy.get('signatureFormat') != 'legacy'
            or policy.get('key') != 'bluefin.pub'
            or sorted(policy.get('repositories', [])) != ['ghcr.io/ublue-os/bluefin', 'ghcr.io/ublue-os/bluefin-dx']
            or base not in policy['repositories']):
        raise ValueError('Invalid Bluefin publisher trust policy')
    key = root / 'sources' / policy['key']
    if hashlib.sha256(key.read_bytes()).hexdigest() != policy['keySha256']:
        raise ValueError('Bluefin publisher key does not match reviewed fingerprint')
    reference = base + '@' + digest(image_digest)
    command = ['cosign', 'verify', '--new-bundle-format=false', '--key', str(key), reference]
    options = {'check': True, 'stdout': subprocess.DEVNULL, 'timeout': 150}
    if detect_missing:
        options.update(stderr=subprocess.PIPE, text=True)
    try:
        result = subprocess.run(command, **options)
    except subprocess.CalledProcessError as error:
        if detect_missing and error.stderr:
            if error.returncode == 10 and 'Error: no signatures found' in error.stderr.splitlines():
                raise MissingPublisherSignature(f'No publisher signature found for {reference}') from error
            sys.stderr.write(error.stderr)
        raise
    if detect_missing and result.stderr:
        sys.stderr.write(result.stderr)
    return {'image': reference, 'keySha256': policy['keySha256'], 'signatureFormat': 'legacy'}


def verify(root=ROOT, *, include_native=False):
    approved = recipes(root, include_native=include_native)
    bases = {recipe['base']: recipe['digest'] for recipe in approved.values()}
    return {'verified': [authenticate(base, value, root) for base, value in sorted(bases.items())]}


def stable_pilot(root=ROOT):
    """Compare authentic Classic subjects without altering recipe pins or public tags."""
    current = recipes(root, include_native=True)['finite']
    base = current['base']
    proposed = resolve(base, 'stable')
    subjects = {}
    for value in dict.fromkeys((current['digest'], proposed)):
        verified = authenticate(base, value, root)
        metadata = inspect(base + '@' + value)
        if metadata['Architecture'] != 'amd64' or metadata['Os'] != 'linux':
            raise ValueError('Classic pilot requires linux/amd64 subjects')
        labels = metadata.get('Labels') or {}
        subjects[value] = {'digest': value, 'publisher': verified,
                           'version': labels.get('org.opencontainers.image.version'),
                           'revision': labels.get('org.opencontainers.image.revision')}
    return {'profiles': ['finite', 'finite-native'], 'repository': base,
            'approved': {'channel': current['channel'], **subjects[current['digest']]},
            'candidate': {'channel': 'stable', **subjects[proposed]},
            'authorizesPublication': False}


def resolve_bases(bases):
    return {base: resolve(base, channel) for base, channel in sorted(bases.items())}


def update(root=ROOT, *, write=True):
    approved = recipes(root, include_native=True)
    # Complete every registry read before changing any file. Failures cannot
    # acknowledge a partially observed upstream update.
    bases = {r['base']: r['channel'] for r in approved.values()}
    observed = resolve_bases(bases)
    if set(observed) != bases.keys():
        raise ValueError('Observed digests must cover exactly the two approved upstream repositories')
    observed = {base: digest(value) for base, value in observed.items()}
    # Observation may report a pending signature. A local edit always requires
    # both current upstream digests to authenticate before writing any recipe.
    pinned = {recipe['base']: recipe['digest'] for recipe in approved.values()}
    verified, held = [], {}
    for base, value in sorted(observed.items()):
        try:
            proof = authenticate(base, value, root, detect_missing=not write)
        except MissingPublisherSignature:
            if write or pinned[base] == value:
                raise
            proof = authenticate(base, pinned[base], root)
            held[base] = {'observed': value, 'retained': pinned[base]}
            print(f'::warning::{base}@{value} has no publisher signature; retaining {pinned[base]}', file=sys.stderr)
        verified.append(proof)
    changes = []
    for profile, recipe in approved.items():
        if recipe['base'] in held:
            continue
        new = observed[recipe['base']]
        if new != recipe['digest']:
            path = root / 'recipes' / f'{profile}.yml'
            channel = recipe['channel']
            prior = re.escape(channel + '@' + recipe['digest'])
            content, count = re.subn(r'^image-version: ' + prior + r'$',
                                    'image-version: ' + channel + '@' + new, path.read_text(), flags=re.M)
            if count != 1:
                raise ValueError(f'Expected one digest field in {path}')
            changes.append((path, content))
    if write:
        for path, content in changes:
            temporary = path.with_suffix('.yml.tmp')
            temporary.write_text(content)
            temporary.replace(path)
    return {'checked_at': datetime.now(timezone.utc).isoformat(), 'observed': observed, 'verified': verified,
            'held_for_signature': held, 'changed': bool(changes), 'profiles': [p.stem for p, _ in changes]}


def payload_derivation(root):
    """Evaluate the same generic payload contract used by image_identity.identity."""
    return subprocess.check_output(
        ['nix', 'eval', '--impure', '--accept-flake-config', '--no-update-lock-file',
         '--no-write-lock-file', '--file', 'lib/ci-payload.nix', '--raw', 'payload.drvPath'],
        cwd=root, text=True, timeout=300).strip()


def matching_publications(root, *, include_native=False):
    approved = recipes(root, include_native=include_native)
    # All profiles hash this generic payload. Keep recipe/file hashing and
    # registry reads separate; share only this invocation's payload evaluation.
    payload = payload_derivation(root)
    matched = {}
    for profile, recipe in approved.items():
        expected_identity = image_identity(profile, root, payload=payload)
        images = [inspect(REPOSITORY + ':' + tag, allow_missing=True) for tag in recipe['tags']]
        valid = True
        for info in images:
            labels = (info or {}).get('Labels') or {}
            valid = valid and bool(info) and all((
                labels.get('org.opencontainers.image.base.digest') == recipe['digest'],
                labels.get('io.finite.profile') == profile,
                labels.get('io.finite.build-inputs') == expected_identity,
                labels.get('org.opencontainers.image.source') == 'https://github.com/' + PROJECT,
                labels.get('io.finite.boot-architecture') == ('native-composefs' if profile in NATIVE_PROFILES else None),
            ))
        # Detect interrupted promotion of the generic/latest aliases.
        digests = {digest(info['Digest']) for info in images if info}
        matched[profile] = digests.pop() if valid and len(digests) == 1 else None
    return matched


def drifted_profiles(root):
    return sorted(profile for profile, published in matching_publications(root).items() if published is None)


def reconcile(root=ROOT):
    return {'checks': True, 'nix': False, 'profiles': drifted_profiles(root)}


def github(path):
    from github_api import get_metadata
    return get_metadata('repos/' + PROJECT + '/' + path)


def check_proposal(run, jobs):
    link = f"https://github.com/{PROJECT}/actions/runs/{run['id']}"
    proposals = [item for item in jobs if item['name'] == 'Prepare the Finite qualification inputs']
    if len(proposals) != 1:
        raise RuntimeError('Missing or ambiguous Finite proposal job')
    proposal, = proposals
    drafts = [item['conclusion'] for item in jobs if item['name'] == 'Open the Finite qualification draft']
    if (run['conclusion'] != 'success' or proposal['conclusion'] != 'success'
            or drafts not in (['success'], ['skipped'])):
        raise RuntimeError('Finite proposal did not succeed. Inspect ' + link)
    plan = [step['conclusion'] for step in proposal.get('steps') or []
            if step['name'] == 'Check the cutover, active qualification and pending trust reviews']
    if plan != ['success']:
        raise RuntimeError('Missing or failed Finite proposal planning step. Inspect ' + link)
    review = [step['conclusion'] for step in proposal.get('steps') or []
              if step['name'] == 'Report pending Dakota trust review']
    if review == ['success']:
        raise RuntimeError('Dakota stable is waiting for trust review. Inspect ' + link)
    if review != ['skipped']:
        raise RuntimeError('Missing or ambiguous Dakota trust review status. Inspect ' + link)


def freshness(now=None, *, require_daily=False):
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=24)
    runs = github('actions/workflows/update-bluefin.yml/runs?branch=main&per_page=30')['workflow_runs']
    signed = None
    daily = None
    for run in runs:
        if run.get('status') != 'completed':
            continue
        created = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
        if not now - timedelta(hours=36) <= created <= now:
            continue
        scheduled = run.get('event') == 'schedule' and run.get('display_title') == 'Daily Finite candidate'
        expedited = run.get('event') == 'workflow_dispatch' and run.get('display_title') == 'Expedited Finite candidate'
        discovery = run.get('event') == 'schedule' and run.get('display_title') == 'Signed Dakota discovery'
        # The morning health check usually sees today's poll before yesterday's
        # batch. Either one can complete the pair of required observations.
        check_proposal_run = (scheduled and not daily) or (expedited and not signed)
        check_resolution = not signed and (not require_daily or discovery)
        if not (check_proposal_run or check_resolution):
            continue
        jobs = github(f"actions/runs/{run['id']}/jobs?filter=latest&per_page=100")['jobs']
        if check_proposal_run:
            check_proposal(run, jobs)
            if scheduled:
                daily = run['id']
        if check_resolution:
            for job in jobs:
                if job['name'] != 'Resolve Dakota stable' or job['conclusion'] != 'success':
                    continue
                checks = [step['conclusion'] for step in job.get('steps', [])
                          if step['name'] == 'Compare the signed Dakota stable image with Finite GNOME']
                if checks != ['success']:
                    continue
                checked = datetime.fromisoformat(job['completed_at'].replace('Z', '+00:00'))
                if cutoff <= checked <= now:
                    signed = {'dakota_last_success': job['completed_at'], 'dakota_url': job['html_url']}
                    break
        if signed and (daily or not require_daily):
            return signed
    if signed:
        raise RuntimeError('No completed scheduled Finite batch in 36 hours. Inspect Update Dakota upstream.')
    raise RuntimeError('No check verified Dakota stable in the last 24 hours; inspect Update Dakota upstream')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['observe', 'dakota', 'update', 'verify', 'stable-pilot',
                                            'reconcile', 'freshness'])
    parser.add_argument('--include-native', action='store_true', help='verify foundation pins across all four recipes')
    args = parser.parse_args()
    if args.include_native and args.command != 'verify':
        parser.error('--include-native requires verify')
    if args.include_native:
        result = verify(include_native=True)
    elif args.command == 'observe':
        result = update(write=False)
    elif args.command == 'dakota':
        import dakota_upstream
        result = dakota_upstream.observe(ROOT, inspect)
    elif args.command == 'freshness':
        from dakota_proposal import enabled
        result = freshness(require_daily=enabled())
    elif args.command == 'stable-pilot':
        result = stable_pilot()
    else:
        result = globals()[args.command]()
    print(json.dumps(result, indent=2))
    if args.command == 'reconcile':
        return  # Local drift inspection never supplies a workflow selection.
    if path := os.environ.get('GITHUB_OUTPUT'):
        with open(path, 'a') as output:
            for key, value in result.items():
                print(f'{key}={json.dumps(value, separators=(",", ":"))}', file=output)
    if path := os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(path, 'a') as summary:
            if args.command == 'dakota':
                status = 'Qualification needed' if result['changed'] else 'Digest current'
                summary.write(f"### Dakota stable · {status}\n\n"
                              f"Pinned `{result['pinned']['release']}` · "
                              f"Upstream [{result['candidate']['release']}]({result['releaseUrl']})\n\n")
            else:
                summary.write('### Bluefin ' + args.command + '\n\n')
            summary.write('```json\n' + json.dumps(result, indent=2) + '\n```\n')
    if args.command in ('observe', 'update', 'dakota'):
        name = 'dakota-upstream-check.json' if args.command == 'dakota' else 'upstream-check.json'
        evidence = ROOT / '.bluebuild' / name
        evidence.parent.mkdir(exist_ok=True)
        evidence.write_text(json.dumps(result, indent=2) + '\n')
    if args.command == 'verify' and re.fullmatch(r'[0-9a-f]{40}', os.environ.get('GITHUB_SHA', '')):
        # Reuse this successful verification in the security job. The build
        # artifact is consumed from the same trusted workflow, never a PR input.
        evidence = ROOT / '.bluebuild/upstream-verified.json'
        evidence.parent.mkdir(exist_ok=True)
        receipt = {'schema': 1, 'repository': 'closure-labs/finite',
                   'sourceRevision': os.environ['GITHUB_SHA'],
                   'trustPolicySha256': hashlib.sha256((ROOT / 'sources/bluefin-trust.json').read_bytes()).hexdigest(),
                   'verified': result['verified']}
        evidence.write_text(json.dumps(receipt, indent=2) + '\n')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'::error::{error}', file=sys.stderr)
        sys.exit(1)
