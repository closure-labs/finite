#!/usr/bin/env python3
"""Seed the resolved Nix runtime and library from a trusted main checkout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import NamedTuple
import re
import subprocess
import time

import devenv_cache as cache

UPSTREAM = 'https://cache.nixos.org'
MAX_PATHS = 512
MAX_BYTES = 1024 ** 3
NIX_ARGS = ['--impure', '--no-update-lock-file', '--no-write-lock-file',
            '--file', 'scripts/dakota/provisioning-payload.nix']


class Provider(NamedTuple):
    pin: str | None
    attributes: tuple[str, str]
    names: tuple[str, str]


PROVIDERS = {
    'determinate': Provider(None,
                            ('runtime', 'library'), ('determinate-nix', 'determinate-nix-store')),
    'community': Provider('sources/dakota-community-nix.json',
                          ('communityRuntime', 'communityLibrary'), ('nix', 'nix-store')),
}


def boundary(mode):
    env = os.environ
    if env.get('RUNTIME_PROVIDER') not in PROVIDERS:
        raise ValueError('Unknown runtime provider')
    revision = env.get('GITHUB_SHA', '')
    if (env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or env.get('GITHUB_REF') != 'refs/heads/main'
            or env.get('GITHUB_EVENT_NAME') not in ('push', 'workflow_dispatch', 'schedule')
            or (env.get('GITHUB_EVENT_NAME') == 'schedule' and env['RUNTIME_PROVIDER'] != 'determinate')
            or not re.fullmatch('[0-9a-f]{40}', revision)
            or cache.query(['git', 'rev-parse', '--verify', 'HEAD']) != revision):
        raise ValueError('Runtime publication requires the exact trusted main checkout')
    if mode == 'push':
        if not env.get('FINITE_CACHIX_TOKEN'):
            raise ValueError('Repository secret CACHIX_AUTH_TOKEN is unavailable to the runtime writer')
    elif any(env.get(key) for key in cache.CREDENTIALS):
        raise ValueError('Do not expose credentials during runtime realization or verification')


def identities():
    # Avoid the special outPath key that causes Nix to coerce an attrset to a string.
    provider = PROVIDERS[os.environ['RUNTIME_PROVIDER']]
    cli, library = provider.attributes
    expression = ('p: builtins.map (d: { drvPath = d.drvPath; outputPath = d.outPath; }) '
                  f'[ p.{cli} p.{library} ]')
    selected = cache.decode(cache.query(['nix', 'eval', *NIX_ARGS, '--json', '--apply', expression]))
    if not isinstance(selected, list) or len(selected) != 2:
        raise ValueError('Expected one runtime and its store library')
    pin = cache.ROOT / provider.pin if provider.pin else Path(os.environ['FINITE_DETERMINATE_RELEASE'])
    version = cache.decode(pin.read_text())['version']
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
        raise ValueError('Invalid runtime version')
    for identity, name in zip(selected, provider.names):
        if (not isinstance(identity, dict) or set(identity) != {'drvPath', 'outputPath'}
                or not all(isinstance(path, str) and cache.STORE.fullmatch(path) for path in identity.values())
                or not identity['drvPath'].endswith('.drv')
                or not re.fullmatch('/nix/store/[a-z0-9]{32}-' + name + '-' + re.escape(version), identity['outputPath'])):
            raise ValueError('Unexpected runtime identity')
    if selected[0]['drvPath'] == selected[1]['drvPath']:
        raise ValueError('Duplicate runtime derivation')
    return selected


def realize(selected, *, substitute=False):
    options = (['--max-jobs', '0', '--option', 'builders', '', '--option', 'require-sigs', 'true',
                '--option', 'substituters', f'{cache.CACHE} {UPSTREAM}', '--option', 'netrc-file', '/dev/null']
               if substitute else ['--max-jobs', '1', '--cores', '2'])
    attributes = PROVIDERS[os.environ['RUNTIME_PROVIDER']].attributes
    command = ['nix', 'build', *NIX_ARGS, '--no-link', '--json', *options, *(attr + '^out' for attr in attributes)]
    records = cache.decode(subprocess.check_output(command, cwd=cache.ROOT, env=cache.clean_env(),
                                                    text=True, timeout=900 if substitute else 9000))
    expected = {identity['drvPath']: {'out': identity['outputPath']} for identity in selected}
    if (not isinstance(records, list) or len(records) != len(expected)
            or any(not isinstance(row, dict) or not isinstance(row.get('drvPath'), str) for row in records)
            or {row['drvPath']: row.get('outputs') for row in records} != expected):
        raise ValueError('Realized runtime differs from the evaluated pair')
    # Nix reports CPU usage for locally built derivations. Do not infer compilation
    # from wall time alone, which also includes evaluation and downloads.
    return sum(row['stopTime'] - row['startTime'] for row in records if row.get('cpuUser', 0) > 0
               and type(row.get('stopTime')) is int and type(row.get('startTime')) is int
               and row['stopTime'] > row['startTime'])


def receipt(selected):
    runtime, library = [identity['outputPath'] for identity in selected]
    closure = cache.bounded_closure([runtime], max_paths=MAX_PATHS, max_bytes=MAX_BYTES)
    if library not in closure['paths']:
        raise ValueError('The runtime does not reference the pinned libnixstore')
    document = {'revision': os.environ['GITHUB_SHA'], 'cache': cache.CACHE, 'provider': os.environ['RUNTIME_PROVIDER'],
                'identities': selected, 'closure': closure}
    digest = hashlib.sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()
    return closure, digest


def cached_paths(store, paths):
    """Separate ordinary misses from failures before requesting NAR metadata."""
    if not paths:
        return {}
    options = ['--store', store, '--option', 'netrc-file', '/dev/null',
               '--option', 'narinfo-cache-negative-ttl', '0', '--option', 'narinfo-cache-positive-ttl', '0']
    # Determinate Nix can reject a missing installable before path-info emits JSON.
    lines = cache.query(['nix-store', '--check-validity', '--print-invalid', *options, *sorted(paths)]).splitlines()
    missing = set(lines)
    if len(missing) != len(lines) or not missing <= paths.keys():
        raise ValueError('Invalid remote runtime miss list')
    hits = paths.keys() - missing
    if not hits:
        return {}
    records = cache.decode(cache.query(['nix', 'path-info', '--json', '--json-format', '1', *options, *sorted(hits)]))
    if not isinstance(records, dict) or records.keys() != hits:
        raise ValueError('Invalid remote runtime inventory')
    present = {}
    for path, remote in records.items():
        local = paths[path]
        if (not isinstance(remote, dict) or remote.get('narHash') != local['narHash']
                or type(remote.get('narSize')) is not int or remote['narSize'] != local['narSize']
                or not isinstance(remote.get('references'), list)
                or not all(isinstance(ref, str) for ref in remote['references'])
                or sorted(remote['references']) != local['references']
                or type(remote.get('downloadSize')) is not int or remote['downloadSize'] <= 0):
            raise ValueError('Binary cache metadata conflicts with the local runtime closure')
        present[path] = remote['downloadSize']
    return present


def inventory(selected, closure):
    # Cachix deduplicates closures on the server. Public dependencies can come
    # from cache.nixos.org, but both patched outputs must be on finite-os.
    finite = cached_paths(cache.CACHE, closure['paths'])
    required = {identity['outputPath'] for identity in selected}
    other = {path: row for path, row in closure['paths'].items() if path not in finite and path not in required}
    return finite, cached_paths(UPSTREAM, other)


def verify_signatures(selected):
    # Restrict this verification to the Finite key, even if the runner normally
    # trusts signatures from other caches for fetching dependencies.
    policy = cache.decode(cache.query(['nix', 'eval', '--json', '--file', 'lib/project-policy.nix', 'cache']))
    key = policy['publicKey']
    if policy['url'] != cache.CACHE or not re.fullmatch(r'finite-os\.cachix\.org-1:[A-Za-z0-9+/]{43}=', key):
        raise ValueError('Invalid Finite signing policy')
    cache.query(['nix', 'store', 'verify', '--sigs-needed', '1', '--option', 'trusted-public-keys', key,
                 *(identity['outputPath'] for identity in selected)])


def summary(line):
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as out:
        print(f"**{os.environ['RUNTIME_PROVIDER']}** {line}", file=out)


def push(selected, closure):
    before, public = inventory(selected, closure)
    missing = closure['paths'].keys() - before.keys() - public.keys()
    if not missing:
        summary('Another writer completed the upload. No new paths needed.')
        return
    root = selected[0]['outputPath']
    cache._upload([root], 'env')
    incomplete = 0
    for attempt in range(3):
        if attempt:
            time.sleep(2 ** attempt)
        try:
            after, public = inventory(selected, closure)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if attempt == 2:
                raise
            continue
        if len(after) + len(public) == closure['pathCount']:
            added = after.keys() - before.keys()
            size = sum(after[path] for path in added)
            summary(f'Published {len(added)} paths ({size:,} compressed bytes) and verified every NAR hash.')
            return
        # A successful devenv exit can leave the upload queue undelivered.
        # Allow time for propagation, then retry only on confirmed misses.
        incomplete += 1
        if incomplete == 2 and attempt < 2:
            summary(f'Still missing {closure["pathCount"] - len(after) - len(public)} paths. Retrying the same runtime once.')
            cache._upload([root], 'env')
    raise ValueError('Public caches do not contain the complete matching runtime closure')


def run(mode):
    boundary(mode)
    selected = identities()
    started = time.monotonic()
    if mode == 'verify' and any(Path(row['outputPath']).exists() for row in selected):
        raise ValueError('The substitution check requires a fresh runner')
    if mode != 'push':
        seconds = realize(selected, substitute=mode == 'verify')
    elapsed = time.monotonic() - started
    closure, digest = receipt(selected)
    if mode == 'prepare':
        finite, public = inventory(selected, closure)
        hits = len(finite) + len(public)
        miss = hits != closure['pathCount']
        provider = os.environ['RUNTIME_PROVIDER']
        with Path(os.environ['GITHUB_OUTPUT']).open('a') as out:
            print(f'{provider}-digest={digest}\n{provider}-seconds={seconds}\nmiss={str(miss).lower()}', file=out)
        summary(f"Runtime `{selected[0]['outputPath']}` took {elapsed:.1f} s to realize. "
                f"Cache hits {hits}/{closure['pathCount']} across {closure['bytes']:,} uncompressed bytes "
                f"({len(finite)} Finite, {len(public)} upstream). "
                + ('Upload needed.' if miss else 'Upload skipped (0 bytes).'))
    elif digest != os.environ.get('RUNTIME_DIGEST'):
        raise ValueError('Runtime revision, identity or closure changed since preparation')
    elif mode == 'push':
        push(selected, closure)
    else:
        if seconds:
            raise ValueError('Substitution unexpectedly compiled runtime components')
        verify_signatures(selected)
        measured = int(os.environ['RUNTIME_BUILD_SECONDS'])
        avoided = f'{measured} s for measured components' if measured else 'unmeasured (no timed local builds)'
        summary(f'Clean-runner substitution took {elapsed:.1f} s with compilation disabled. '
                f'Build time avoided was {avoided}.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('prepare', 'push', 'verify'))
    run(parser.parse_args().mode)
