#!/usr/bin/env python3
"""Seed only the locked host bootc importer used by Finite qualification."""
import argparse
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import devenv_cache as cache

shared = import_module('runtime-cache')
WORKFLOW = 'closure-labs/finite/.github/workflows/bootc-cache.yml@refs/heads/main'
NIX = ['--no-update-lock-file', '--no-write-lock-file', '--file', 'lib/ci-tools.nix']
MAX_PATHS = 512
MAX_BYTES = 1024 ** 3


def boundary(mode):
    env = os.environ
    sha = env.get('GITHUB_SHA', '')
    if (env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or env.get('GITHUB_REF') != 'refs/heads/main' or env.get('GITHUB_REF_PROTECTED') != 'true'
            or env.get('GITHUB_EVENT_NAME') not in ('push', 'workflow_dispatch')
            or env.get('GITHUB_WORKFLOW_REF') != WORKFLOW or not re.fullmatch('[0-9a-f]{40}', sha)
            or cache.query(['git', 'rev-parse', '--verify', 'HEAD']) != sha):
        raise ValueError('Expected the exact protected Finite bootc cache workflow on main')
    allowed = {'FINITE_CACHIX_TOKEN'} if mode == 'push' else set()
    if {name for name in cache.CREDENTIALS if env.get(name)} != allowed:
        raise ValueError('Only the upload step may receive the required cache credential')


def identity():
    version = cache.decode((cache.ROOT / 'sources/native-bootc.json').read_text())['version']
    lock = cache.decode((cache.ROOT / 'sources/native-composefs-verifier.json').read_text())
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version) or lock['bootcVersion'] != 'bootc ' + version:
        raise ValueError('Importer version differs from the publication lock')
    item = cache.decode(cache.query(['nix', 'eval', *NIX, 'native-bootc', '--json', '--apply',
                                    'd: { drvPath = d.drvPath; outputPath = d.outPath; }']))
    root = '/nix/store/[a-z0-9]{32}-finite-native-bootc-importer-' + re.escape(version)
    if (not isinstance(item, dict) or item.keys() != {'drvPath', 'outputPath'}
            or not all(isinstance(path, str) for path in item.values())
            or not re.fullmatch(root, item['outputPath']) or not re.fullmatch(root + r'\.drv', item['drvPath'])):
        raise ValueError('Expected only the pinned host importer')
    return item, lock


def realize(item, substitute):
    options = ['--option', 'require-sigs', 'true', '--option', 'netrc-file', '/dev/null']
    if substitute:
        if Path(item['outputPath']).exists():
            raise ValueError('Substitution requires a fresh runner')
        options += ['--max-jobs', '0', '--option', 'builders', '',
                    '--option', 'substituters', f'{cache.CACHE} {shared.UPSTREAM}']
    else:
        options += ['--max-jobs', '1', '--cores', '2']
    command = ['nix', 'build', *NIX, 'native-bootc^out', '--no-link', '--json', *options]
    rows = cache.decode(subprocess.check_output(command, cwd=cache.ROOT, env=cache.clean_env(),
                                                text=True, timeout=1200 if substitute else 3600))
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get('drvPath') != item['drvPath'] or rows[0].get('outputs') != {'out': item['outputPath']}
            or (substitute and rows[0].get('cpuUser', 0))):
        raise ValueError('Realized importer differs from the requested build or substitution')


def check_binary(root, lock, mode):
    binary = Path(root) / 'bin/bootc'
    if binary.resolve(strict=True) != binary or not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError('Expected the importer executable inside its own store root')
    if mode == 'push':
        # Recheck bytes without executing the importer in the credentialed step.
        with binary.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != lock['bootcSha256']:
                raise ValueError('Host importer changed before upload')
    else:
        # The same architecture, hash-before-execution and version checks as qualification.
        subprocess.run([sys.executable, 'scripts/dakota/host_importer.py'], cwd=cache.ROOT,
                       env={**cache.clean_env(), 'PATH': str(binary.parent)}, timeout=60, check=True)


def run(mode):
    boundary(mode)
    item, lock = identity()
    root = item['outputPath']
    start = time.monotonic()
    if mode != 'push':
        realize(item, mode == 'verify')
    seconds = time.monotonic() - start
    closure = cache.bounded_closure([root], max_paths=MAX_PATHS, max_bytes=MAX_BYTES)
    receipt = dict(revision=os.environ['GITHUB_SHA'], cache=cache.CACHE, importer=item, lock=lock, closure=closure)
    digest = hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()
    if mode != 'prepare' and digest != os.environ.get('BOOTC_DIGEST'):
        raise ValueError('Importer, revision or closure changed after preparation')
    if mode == 'verify':
        shared.verify_signatures([item])
    check_binary(root, lock, mode)
    if mode == 'prepare':
        finite, public = shared.inventory([item], closure)
        hits = len(finite) + len(public)
        with Path(os.environ['GITHUB_OUTPUT']).open('a') as out:
            print(f"digest={digest}\nmiss={str(hits != closure['pathCount']).lower()}", file=out)
        shared.summary(f"Realized `{root}` in {seconds:.1f}s. {hits}/{closure['pathCount']} cached, {closure['bytes']:,} NAR bytes.")
    elif mode == 'push':
        shared.push([item], closure)
    else:
        shared.summary(f'Verified Finite signature and locked importer after substitution in {seconds:.1f}s.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('prepare', 'push', 'verify'))
    run(parser.parse_args().mode)
