#!/usr/bin/env python3
"""Publish only the reviewed, standalone Dakota camera library from protected main."""
import argparse
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import re
import subprocess
import time

import devenv_cache as cache

shared = import_module('runtime-cache')
WORKFLOW = 'closure-labs/finite/.github/workflows/libcamera-cache.yml@refs/heads/main'
NIX = ['--impure', '--no-update-lock-file', '--no-write-lock-file',
       '--file', 'scripts/dakota/xps9350-webcam/ci-libcamera.nix']
NAME = 'finite-dakota-libcamera-0.8.0-stop29065'
LIBRARY = 'libcamera.so.0.8'
# Patched output checked against Dakota in #770 and #870, across two nixpkgs pins.
# A changed binary needs review before upload. Qualification can still build it.
SHA256 = 'cfb5c4a3840201b1b989858e9f025dfab6c4278588895f369742c5f372e846f7'
MAX_BYTES = 64 * 1024**2


def boundary(mode):
    env = os.environ
    sha = env.get('GITHUB_SHA', '')
    if (env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or env.get('GITHUB_REF') != 'refs/heads/main' or env.get('GITHUB_REF_PROTECTED') != 'true'
            or env.get('GITHUB_EVENT_NAME') not in ('push', 'workflow_dispatch')
            or env.get('GITHUB_WORKFLOW_REF') != WORKFLOW or not re.fullmatch('[0-9a-f]{40}', sha)
            or cache.query(['git', 'rev-parse', '--verify', 'HEAD']) != sha):
        raise ValueError('Expected the exact protected Finite libcamera cache workflow on main')
    allowed = {'FINITE_CACHIX_TOKEN'} if mode == 'push' else set()
    if {name for name in cache.CREDENTIALS if env.get(name)} != allowed:
        raise ValueError('Only the upload step may receive the required cache credential')


def identity():
    item = cache.decode(cache.query(['nix', 'eval', *NIX, '--json', '--apply',
                                     'd: { drvPath = d.drvPath; outputPath = d.outPath; }']))
    path = '/nix/store/[a-z0-9]{32}-' + re.escape(NAME)
    if (not isinstance(item, dict) or item.keys() != {'drvPath', 'outputPath'}
            or not all(isinstance(value, str) for value in item.values())
            or not re.fullmatch(path, item['outputPath']) or not re.fullmatch(path + r'\.drv', item['drvPath'])):
        raise ValueError('Expected only the reviewed libcamera derivation and output')
    return item


def missing(root):
    # Different weekly derivations can legitimately share one output path.
    result = cache.query(['nix-store', '--check-validity', '--print-invalid', '--store', cache.CACHE,
                          '--option', 'netrc-file', '/dev/null', '--option', 'narinfo-cache-negative-ttl', '0',
                          '--option', 'narinfo-cache-positive-ttl', '0', root])
    if result not in ('', root):
        raise ValueError('Unexpected libcamera cache response')
    return result == root


def realize(item, *, substitute):
    if Path(item['outputPath']).exists():
        raise ValueError('Expected a fresh runner for libcamera')
    # A miss must build the library from source with upstream dependencies.
    # A hit must come from Finite, with no local or remote builds.
    options = ['--option', 'require-sigs', 'true', '--option', 'netrc-file', '/dev/null',
               '--option', 'substituters', cache.CACHE if substitute else shared.UPSTREAM]
    if substitute:
        options += ['--max-jobs', '0', '--option', 'builders', '']
    else:
        options += ['--max-jobs', '1', '--cores', '2']
    command = ['nix', 'build', *NIX, '--no-link', '--json', *options]
    rows = cache.decode(subprocess.check_output(command, cwd=cache.ROOT, env=cache.clean_env(),
                                                text=True, timeout=1200))
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get('drvPath') != item['drvPath'] or rows[0].get('outputs') != {'out': item['outputPath']}
            or (substitute and rows[0].get('cpuUser', 0))):
        raise ValueError('Unexpected libcamera realization')
    if substitute:
        shared.verify_signatures([item])


def check_library(directory):
    library = directory / LIBRARY
    if (directory.resolve(strict=True) != directory
            or list(directory.iterdir()) != [library] or library.is_symlink() or not library.is_file()
            or not 0 < library.stat().st_size <= MAX_BYTES):
        raise ValueError('Expected one standalone regular libcamera file without references')
    with library.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if digest != SHA256:
        raise ValueError('Patched libcamera bytes changed. Review a fresh qualified build before updating SHA256.')
    return digest


def receipt(item):
    root = item['outputPath']
    closure = cache.bounded_closure([root], max_paths=1, max_bytes=MAX_BYTES, allowed={root})
    if closure['paths'][root]['references']:
        raise ValueError('The camera library must have no store references')
    digest = check_library(Path(root))
    record = dict(revision=os.environ['GITHUB_SHA'], cache=cache.CACHE, library=item, sha256=digest, closure=closure)
    return closure, hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def run(mode):
    boundary(mode)
    item = identity()
    root = item['outputPath']
    start = time.monotonic()
    if mode != 'push':
        substitute = mode == 'verify' or not missing(root)
        realize(item, substitute=substitute)
    seconds = time.monotonic() - start
    closure, digest = receipt(item)
    if mode == 'prepare':
        with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
            print(f'digest={digest}\nmiss={str(not substitute).lower()}', file=output)
        action = 'Substituted' if substitute else 'Built'
        shared.summary(f"{action} `{root}` in {seconds:.1f}s. {closure['bytes']:,} NAR bytes.")
    elif digest != os.environ.get('LIBCAMERA_DIGEST'):
        raise ValueError('Libcamera revision, derivation or closure changed after preparation')
    elif mode == 'push':
        shared.push([item], closure)
    else:
        shared.summary(f'Verified signed substitution and reviewed libcamera hash in {seconds:.1f}s.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('prepare', 'push', 'verify'))
    run(parser.parse_args().mode)
