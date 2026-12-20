#!/usr/bin/env python3
"""Resolve approved Bluefin bases and reconcile their published channels."""
import argparse
from concurrent.futures import ThreadPoolExecutor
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

import yaml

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
NATIVE_STABLE = 'finite-native'
NATIVE_DEV = 'finite-native-dev'
ACTIVE_STATUSES = ('in_progress', 'queued', 'requested', 'waiting', 'pending')
BUILD_EVENTS = ('push', 'schedule', 'workflow_dispatch')
REVISION = re.compile(r'[0-9a-f]{40}')
TARGETS = {name: name for name in identity_module.PRODUCTS}
TARGETS.update({tag: profile for profile, tag in identity_module.VINTAGE_TAGS.items()})
TARGET_TITLE = re.compile(r'Build Finite \[target:(' + '|'.join(TARGETS) + r')\]')
UNRESOLVED_TITLE = re.compile(r'Build Finite(?: \[decision:[0-9a-f]{64}\])?')
LEGACY_JOB = re.compile(r'Publish \((finite|finite-dev)\) / ')
LEGACY_SKIPPED = 'Publish (${{ matrix.profile }})'
NATIVE_SKIPPED = 'Native production / root'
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


def update(root=ROOT, observed=None, *, write=True, recheck=False, hold_unsigned=False):
    approved = recipes(root, include_native=True)
    # Complete every registry read before changing any file. Failures cannot
    # acknowledge a partially observed upstream update.
    bases = {r['base']: r['channel'] for r in approved.values()}
    if observed is None:
        observed = resolve_bases(bases)
    if set(observed) != bases.keys():
        raise ValueError('Observed digests must cover exactly the two approved upstream repositories')
    observed = {base: digest(value) for base, value in observed.items()}
    if recheck and observed != resolve_bases(bases):
        raise ValueError('Bluefin inputs changed while their proposal was pending; observe again')
    # Verify every digest selected for a recipe, including relayed observations.
    # A vendor can push an alias before signing it. Keep the authenticated pin
    # for that family while allowing the other signed family to advance.
    pinned = {recipe['base']: recipe['digest'] for recipe in approved.values()}
    verified, held = [], {}
    for base, value in sorted(observed.items()):
        try:
            proof = (authenticate(base, value, root, detect_missing=True) if hold_unsigned
                     else authenticate(base, value, root))
        except MissingPublisherSignature:
            if not hold_unsigned or pinned[base] == value:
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
        # Also recover interrupted promotion of the generic/latest aliases.
        digests = {digest(info['Digest']) for info in images if info}
        matched[profile] = digests.pop() if valid and len(digests) == 1 else None
    return matched


def drifted_profiles(root):
    return sorted(profile for profile, published in matching_publications(root).items() if published is None)


def signed_publication(published, root):
    """Verify the immutable digest observed behind the matching public aliases."""
    reference = REPOSITORY + '@' + digest(published)
    try:
        subprocess.run(['cosign', 'verify', '--new-bundle-format=false', '--key', str(root / 'cosign.pub'), reference],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def reconcile(root=ROOT):
    return {'checks': True, 'nix': False, 'profiles': drifted_profiles(root)}


def merge_impact(reconciled, impact):
    """Preserve diff-selected validation while recovering unpublished inputs."""
    if (set(impact) != {'checks', 'nix', 'profiles'}
            or not isinstance(impact['checks'], bool)
            or not isinstance(impact['nix'], bool)
            or not isinstance(impact['profiles'], list)
            or any(profile not in PROFILES for profile in impact['profiles'])):
        raise ValueError('Invalid impact selection')
    profiles = sorted(set(reconciled['profiles']) | set(impact['profiles']))
    return {'checks': impact['checks'] or bool(profiles),
            'nix': impact['nix'], 'profiles': profiles}


def github(path):
    from github_api import get_metadata
    return get_metadata('repos/' + PROJECT + '/' + path)


def complete_inventory(path, collection):
    response = github(path)
    items = response[collection]
    if not isinstance(items, list) or type(response.get('total_count')) is not int or len(items) != response['total_count']:
        raise ValueError(f'Incomplete {collection} inventory for Bluefin recovery')
    return items


def native_developer_job(name, event):
    # Push and schedule select only Native Dev. An older explicit dispatch or
    # a decision request can name stable, so require its developer job label.
    return name.startswith('Native production / ') and (event in ('push', 'schedule') or ' developer ' in name)


def active_publication_profiles(revision, pending):
    """Correlate active work and defer a second dispatch until selection is visible."""
    active, selecting, seen = set(), set(), set()
    # Individual status filters keep completed history out of the inventory.
    for status in ACTIVE_STATUSES:
        path = f'actions/workflows/build.yml/runs?branch=main&head_sha={revision}&status={status}&per_page=100'
        for run in complete_inventory(path, 'workflow_runs'):
            if (run.get('status') not in ACTIVE_STATUSES or run.get('event') not in BUILD_EVENTS
                    or run.get('head_sha') != revision or run.get('head_branch') != 'main'
                    or run.get('path') != '.github/workflows/build.yml'
                    or run.get('head_repository', {}).get('full_name') != PROJECT):
                continue
            run_id, attempt = run['id'], run['run_attempt']
            if type(run_id) is not int or run_id < 1 or type(attempt) is not int or attempt < 1:
                raise ValueError('Invalid active Build Finite run identity')
            if (run_id, attempt) in seen:
                continue
            seen.add((run_id, attempt))
            target = TARGET_TITLE.fullmatch(run.get('display_title', ''))
            if run['event'] == 'workflow_dispatch' and target:
                active.add(TARGETS[target[1]])
                continue
            endpoint = f'actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100'
            jobs = complete_inventory(endpoint, 'jobs')
            if UNRESOLVED_TITLE.fullmatch(run.get('display_title', '')):
                # Reusable and matrix jobs can be absent until dependencies
                # finish. GitHub emits skipped placeholder jobs once a lane
                # has been ruled out. Defer only for a lane still unresolved.
                if not any(LEGACY_JOB.match(job['name']) or
                           (job['name'] == LEGACY_SKIPPED and job.get('conclusion') == 'skipped') for job in jobs):
                    selecting.update(pending & PROFILES.keys())
                native_selected = any(native_developer_job(job['name'], run['event']) or
                                      (job['name'] == NATIVE_SKIPPED and job.get('conclusion') == 'skipped')
                                      for job in jobs)
                if NATIVE_DEV in pending and not native_selected:
                    selecting.add(NATIVE_DEV)
            for job in jobs:
                if job['status'] not in ACTIVE_STATUSES:
                    continue
                name = job['name']
                if match := LEGACY_JOB.match(name):
                    active.add(match[1])
                elif native_developer_job(name, run['event']):
                    active.add(NATIVE_DEV)
        if pending <= active:
            break
    return active, selecting - active


def main_revision():
    reference = github('git/ref/heads/main')
    commit = reference.get('object', {})
    if (reference.get('ref') != 'refs/heads/main' or commit.get('type') != 'commit'
            or not REVISION.fullmatch(commit.get('sha', ''))):
        raise ValueError('Invalid protected main reference for Bluefin recovery')
    return commit['sha']


def apply_observation(observed, root=ROOT, env=os.environ):
    revision = env.get('GITHUB_SHA', '')
    if (env.get('GITHUB_REPOSITORY') != PROJECT or env.get('GITHUB_REF') != 'refs/heads/main'
            or not REVISION.fullmatch(revision) or main_revision() != revision):
        raise ValueError('Protected main changed since the Bluefin observation; observe again')
    result = update(root, observed, recheck=True, hold_unsigned=True)
    if main_revision() != revision:
        raise ValueError('Protected main changed while rechecking the Bluefin observation; observe again')
    return result


def recover(root=ROOT):
    revision = os.environ.get('GITHUB_SHA', '')
    if (os.environ.get('GITHUB_REPOSITORY') != PROJECT or os.environ.get('GITHUB_REF') != 'refs/heads/main'
            or not REVISION.fullmatch(revision)):
        raise ValueError('Bluefin recovery requires a protected main revision')
    matched = matching_publications(root, include_native=True)
    drift = {profile for profile, published in matched.items() if published is None}
    subjects = sorted({published for published in matched.values() if published is not None})
    with ThreadPoolExecutor(max_workers=4) as executor:
        signed = dict(zip(subjects, executor.map(signed_publication, subjects, [root] * len(subjects)), strict=True))
    states = {}
    for profile, published in sorted(matched.items()):
        if published is not None:
            states[profile] = 'signed-current' if signed[published] else 'signature-unverified'
            if not signed[published]:
                print(f'::warning::Cannot authenticate observed public {profile} at {published}', file=sys.stderr)
    pending = drift - {NATIVE_STABLE}
    if NATIVE_STABLE in drift:
        states[NATIVE_STABLE] = 'awaiting-protected-qualification'
    if pending:
        active, selecting = active_publication_profiles(revision, pending)
        for profile in sorted(pending):
            if profile in active:
                states[profile] = 'publication-active'
            elif profile in selecting:
                states[profile] = 'publication-selection-pending'
            elif main_revision() != revision:
                states[profile] = 'superseded'
            else:
                subprocess.run(['gh', 'workflow', 'run', 'build.yml', '--repo', PROJECT, '--ref', 'main',
                                '-f', f'target={profile}', '-f', 'manual_recovery=true', '-f', f'recovery_revision={revision}'],
                               check=True, timeout=90)
                states[profile] = 'dispatched'
    return {'sourceRevision': revision, 'channels': states}


def freshness(now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=24)
    # Each resolver can succeed in a different run, regardless of proposal status.
    classic = 'Resolve Bluefin upstream'
    dakota = 'Resolve Dakota stable'
    verified = {}
    runs = github('actions/workflows/update-bluefin.yml/runs?branch=main&per_page=30')['workflow_runs']
    for run in runs:
        if datetime.fromisoformat(run['created_at'].replace('Z', '+00:00')) < cutoff - timedelta(hours=1):
            continue
        jobs = github(f"actions/runs/{run['id']}/jobs?filter=latest&per_page=100")['jobs']
        for job in jobs:
            name = job['name']
            if name not in (classic, dakota) or name in verified or job['conclusion'] != 'success':
                continue
            if name == classic:
                steps = {step['name']: step['conclusion'] for step in job['steps']}
                # Older runs used the strict resolver and had no separate
                # confirmation step. New runs can succeed with a family held.
                complete = steps.get('Confirm both configured Bluefin signatures',
                                     steps.get('Resolve configured Bluefin linux/amd64 digests'))
                if complete != 'success':
                    continue
            checked = datetime.fromisoformat(job['completed_at'].replace('Z', '+00:00'))
            if cutoff <= checked <= now:
                verified[name] = job
        if classic in verified and dakota in verified:
            return {'last_success': verified[classic]['completed_at'], 'url': verified[classic]['html_url'],
                    'dakota_last_success': verified[dakota]['completed_at'], 'dakota_url': verified[dakota]['html_url']}
    missing = [label for name, label in ((classic, 'both configured Bluefin signatures'), (dakota, 'Dakota stable'))
               if name not in verified]
    raise RuntimeError('No check verified ' + ' and '.join(missing)
                       + ' in the last 24 hours; inspect Update Bluefin upstream')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['observe', 'dakota', 'update', 'apply', 'verify', 'stable-pilot',
                                            'reconcile', 'recover', 'freshness'])
    parser.add_argument('--include-native', action='store_true', help='verify foundation pins across all four recipes')
    args = parser.parse_args()
    if args.include_native and args.command != 'verify':
        parser.error('--include-native requires verify')
    if args.include_native:
        result = verify(include_native=True)
    elif args.command == 'apply':
        result = apply_observation(json.loads(os.environ['OBSERVED_DIGESTS']))
    elif args.command == 'observe':
        result = update(write=False, hold_unsigned=True)
    elif args.command == 'dakota':
        import dakota_upstream
        result = dakota_upstream.observe(ROOT, inspect)
    elif args.command == 'stable-pilot':
        result = stable_pilot()
    else:
        result = globals()[args.command]()
    if args.command == 'reconcile' and (impact := json.loads(os.environ.get('IMPACT', '{}'))):
        # Native impact is consumed by the native qualifier. This reconciler
        # repairs the independently promoted OSTree channels.
        impact.pop('native_profiles', None)
        result = merge_impact(result, {key: json.loads(value) for key, value in impact.items()})
    print(json.dumps(result, indent=2))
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
