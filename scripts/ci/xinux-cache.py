#!/usr/bin/env python3
"""Cache the Rust GUI used by the qualified Foundation release on Finite."""
import argparse
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import re
import subprocess

import devenv_cache as cache

# Share the public inventory, checked upload and Finite-only signature checks.
# Leave runtime provider selection and the two runtime writers independent.
shared = import_module('runtime-cache')
MAX_PATHS = 1024
MAX_BYTES = 3 * 1024 ** 3
WORKFLOW = 'closure-labs/finite/.github/workflows/xinux-cache.yml@refs/heads/main'

# The wrapper includes the personal Foundation command. Only its sole
# symlinkJoin input is the reusable GUI. Require a single explicit out context.
SELECT = '''
let
  inherit (import ./.tack) foundation;
  release = import ./lib/foundation-release-info.nix { inherit foundation; };
  system = (import ./lib/project-policy.nix).platform.system;
  wrapper = foundation.packages.${system}.xinux-software-center;
  gui = builtins.head wrapper.paths;
  context = builtins.getContext gui;
  drvPath = builtins.head (builtins.attrNames context);
in
  assert release ? upstreamCI;
  assert builtins.length wrapper.paths == 1 && gui != wrapper.outPath;
  assert context == { ${drvPath} = { outputs = ["out"]; }; };
  { inherit drvPath; outputPath = gui; }
'''


def boundary(mode):
    env = os.environ
    sha = env.get('GITHUB_SHA', '')
    if (env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or env.get('GITHUB_REF') != 'refs/heads/main' or env.get('GITHUB_EVENT_NAME') != 'push'
            or env.get('GITHUB_WORKFLOW_REF') != WORKFLOW or not re.fullmatch('[0-9a-f]{40}', sha)
            or cache.query(['git', 'rev-parse', '--verify', 'HEAD']) != sha):
        raise ValueError('Expected the Xinux workflow on the exact trusted main push')
    if mode == 'push':
        if not env.get('FINITE_CACHIX_TOKEN'):
            raise ValueError('Missing Finite cache credential')
    elif any(env.get(key) for key in cache.CREDENTIALS):
        raise ValueError('Credentials are forbidden during realization and verification')


def identity():
    result = cache.decode(cache.query(['nix', 'eval', '--impure', '--no-update-lock-file',
                                      '--no-write-lock-file', '--json', '--expr', SELECT]))
    if not isinstance(result, dict) or set(result) != {'drvPath', 'outputPath'}:
        raise ValueError('Expected one pinned Xinux GUI')
    store = '/nix/store/[a-z0-9]{32}-'
    path = result['outputPath']
    match = isinstance(path, str) and re.fullmatch(store + r'(xinux-software-center-[0-9]+\.[0-9]+\.[0-9]+)', path)
    if (not match or not isinstance(result['drvPath'], str)
            or not re.fullmatch(store + re.escape(match[1] + '.drv'), result['drvPath'])):
        raise ValueError('Invalid Xinux GUI identity')
    return result


def realize(gui, *, substitute):
    options = ['--option', 'require-sigs', 'true', '--option', 'substitute', 'true',
               '--option', 'substituters', f'{cache.CACHE} {shared.UPSTREAM}', '--option', 'netrc-file', '/dev/null']
    if substitute:
        if Path(gui['outputPath']).exists():
            raise ValueError('The Xinux verification requires a fresh runner')
        options += ['--max-jobs', '0', '--option', 'builders', '']
    else:
        options += ['--max-jobs', '1', '--cores', '2']
    command = ['nix', 'build', '--no-link', '--json', *options, gui['drvPath'] + '^out']
    records = cache.decode(subprocess.check_output(command, cwd=cache.ROOT, env=cache.clean_env(),
                                                    text=True, timeout=1200 if substitute else 5400))
    if (not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict)
            or records[0].get('drvPath') != gui['drvPath'] or records[0].get('outputs') != {'out': gui['outputPath']}
            or (substitute and records[0].get('cpuUser', 0))):
        raise ValueError('Unexpected Xinux realization')


def run(mode):
    boundary(mode)
    gui = identity()
    if mode != 'push':
        realize(gui, substitute=mode == 'verify')
    path = gui['outputPath']
    closure = cache.bounded_closure([path], max_paths=MAX_PATHS, max_bytes=MAX_BYTES)
    receipt = {'revision': os.environ['GITHUB_SHA'], 'cache': cache.CACHE, 'gui': gui, 'closure': closure}
    digest = hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()
    if mode == 'prepare':
        finite, upstream = shared.inventory([gui], closure)
        hits = len(finite) + len(upstream)
        miss = hits != closure['pathCount']
        with Path(os.environ['GITHUB_OUTPUT']).open('a') as out:
            print(f'digest={digest}\nmiss={str(miss).lower()}', file=out)
        shared.summary(f"GUI `{path}` has {hits}/{closure['pathCount']} cached paths and {closure['bytes']:,} NAR bytes.")
    elif digest != os.environ.get('XINUX_DIGEST'):
        raise ValueError('Xinux revision, identity or closure changed since preparation')
    elif mode == 'push':
        shared.push([gui], closure)
    else:
        shared.verify_signatures([gui])
        shared.summary(f'Verified signed substitution of `{path}` with builds disabled.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('prepare', 'push', 'verify'))
    run(parser.parse_args().mode)
