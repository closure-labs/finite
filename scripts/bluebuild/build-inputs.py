#!/usr/bin/env python3
"""Lock the generated BlueBuild recipe and retain its external OCI input list."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml


ROOT = Path(__file__).resolve().parents[2]
PROFILES = ('finite', 'finite-dev', 'finite-native', 'finite-native-dev')
DIGEST = r'sha256:[0-9a-f]{64}'
PIN = re.compile(rf'[a-z0-9][a-z0-9./-]+(?::[A-Za-z0-9_.-]+)?@{DIGEST}')
MODULE = re.compile(r'([a-z][a-z0-9-]*)@(v[1-9][0-9]*)')
MODULE_REGISTRY = 'ghcr.io/blue-build/modules/'
NUSHELL_IMAGE = 'ghcr.io/blue-build/nushell-image:'
PUBLISHER_KEYS = {MODULE_REGISTRY: 'bluebuild-modules.pub', NUSHELL_IMAGE: 'bluebuild-nushell.pub'}


def expanded_modules(recipe, directory, active):
    for module in recipe['modules']:
        if 'from-file' not in module:
            yield module
            continue
        path = (directory / module['from-file']).resolve()
        if len(module) != 1 or not path.is_relative_to(directory) or path in active:
            raise ValueError('Invalid or recursive BlueBuild module include')
        yield from expanded_modules(yaml.safe_load(path.read_text()), directory, active | {path})


def prepare(profile, root=ROOT):
    directory = root / 'recipes'
    recipe_file = directory / f'{profile}.yml'
    recipe = yaml.safe_load(recipe_file.read_text())
    lock = json.loads((root / 'sources/bluebuild-modules.json').read_text())
    cli = json.loads((root / 'sources/bluebuild-cli.json').read_text())
    cosign = json.loads((root / 'sources/cosign-runtime.json').read_text())
    if lock['schema'] != 1 or recipe['blue-build-tag'] != cli['version']:
        raise ValueError('Unexpected BlueBuild lock or recipe CLI version')
    if any(key in recipe for key in ('nushell-version', 'stages')):
        raise ValueError('Review the additional BlueBuild inputs before preparing this recipe')

    base = recipe['base-image'] + '@' + recipe['image-version'].split('@', 1)[1]
    cli_image = cli['image'] + '@' + cli['digest']
    cli_binary = cli.get('binary', '/out/bluebuild')
    if cli_binary not in ('/out/bluebuild', '/usr/bin/bluebuild'):
        raise ValueError('Invalid binary path in the BlueBuild CLI lock')
    cosign_tag = 'v' + cosign['version'] + '@' + cosign['indexDigest']
    if recipe['cosign-version'] != cosign_tag.removeprefix('v'):
        raise ValueError('Recipe Cosign image differs from its approved lock')
    inputs = {base, cli_image, cosign['repository'] + ':' + cosign_tag, NUSHELL_IMAGE + lock['nushell']}

    modules = []
    for module in expanded_modules(recipe, directory, {recipe_file}):
        kind = MODULE.fullmatch(module['type'])
        if not kind or 'source' in module:
            raise ValueError('Review the BlueBuild module source before adding this module')
        digest = lock['modules'][module['type']]
        source = f'{MODULE_REGISTRY}{kind[1]}:{kind[2]}@{digest}'
        modules.append({**module, 'source': source})
        inputs.add(source)
    if not all(PIN.fullmatch(image) for image in inputs):
        raise ValueError('A BlueBuild OCI input has no valid digest pin')

    # BlueBuild v0.9.37 appends -installer to blue-build-tag. An explicit copy
    # uses the exact byte source that install-cli.sh already authenticates.
    recipe['blue-build-tag'] = 'none'
    recipe['nushell-version'] = lock['nushell']
    recipe['modules'] = [{'type': 'copy@v1', 'from': cli_image,
                          'src': cli_binary, 'dest': '/usr/bin/bluebuild'}, *modules]
    return recipe, inputs


def external_inputs(text):
    """Read only the input forms emitted by the pinned BlueBuild Docker template."""
    stages = set()
    inputs = set()
    base = None
    for line in text.splitlines():
        line = line.lstrip()
        if line.startswith('ARG BASE_IMAGE=') and not stages and base is None:
            base = line.partition('=')[2].strip('"')
        if re.match(r'^FROM\s', line, flags=re.IGNORECASE):
            match = re.fullmatch(r'FROM (\S+)(?: AS ([a-z0-9_-]+))?', line, flags=re.IGNORECASE)
            if not match:
                raise ValueError('Unsupported generated FROM instruction')
            image, stage = match.groups()
            if image == '"${BASE_IMAGE}"' and base:
                inputs.add(base)
            elif image != 'scratch' and image not in stages:
                inputs.add(image)
            if stage:
                stages.add(stage)
        if re.match(r'^#\s*syntax\s*=', line, flags=re.IGNORECASE):
            raise ValueError('Review the generated Containerfile frontend before use')
        for image in re.findall(r'(?:--from=|--mount=[^\s]*?\bfrom=)([^,\s]+)', line):
            if image not in stages:
                inputs.add(image)
    return inputs


def authenticate_modules(inputs, root=ROOT):
    lock = json.loads((root / 'sources/bluebuild-modules.json').read_text())
    approved = {}
    for prefix, key_name in PUBLISHER_KEYS.items():
        key = root / 'sources' / key_name
        fingerprint = hashlib.sha256(key.read_bytes()).hexdigest()
        if fingerprint != lock['publisherKeys'][key_name]['sha256']:
            raise ValueError(f'BlueBuild publisher key differs from its reviewed fingerprint: {key_name}')
        for image in sorted(inputs):
            if image.startswith(prefix):
                tagged_name, digest = image.split('@')
                approved[tagged_name.rsplit(':', 1)[0] + '@' + digest] = (key, fingerprint)

    def verify(reference):
        key, fingerprint = approved[reference]
        subprocess.run(['cosign', 'verify', '--new-bundle-format=false', '--key', str(key), reference],
                       check=True, stdout=subprocess.DEVNULL, timeout=150)
        return {'image': reference, 'keySha256': fingerprint}

    with ThreadPoolExecutor(max_workers=4) as executor:
        return list(executor.map(verify, sorted(approved)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=PROFILES)
    parser.add_argument('containerfile', type=Path)
    args = parser.parse_args()
    try:
        recipe, expected = prepare(args.profile)
        path = Path('recipes') / f'{args.profile}.yml'
        output = args.containerfile
        locked_recipe = yaml.safe_dump(recipe, sort_keys=False)
        path.write_text(locked_recipe)
        subprocess.run(['bluebuild', 'validate', str(path)], check=True)
        subprocess.run(['bluebuild', 'generate', '--build-driver', 'docker', '--run-driver', 'docker',
                        '--signing-driver', 'cosign', '--registry', 'ghcr.io', '--registry-namespace',
                        'closure-labs', '-o', str(output), str(path)], check=True)
        generated = output.read_bytes()
        actual = external_inputs(generated.decode())
        if actual != expected:
            raise ValueError(f'Generated inputs differ from approved inputs: '
                             f'extra={sorted(actual - expected)}, missing={sorted(expected - actual)}')
        authenticated = authenticate_modules(actual)
        output.with_suffix('.inputs.json').write_text(json.dumps({
            'schema': 1, 'profile': args.profile, 'sourceRevision': os.environ.get('GITHUB_SHA'),
            'containerfileSha256': hashlib.sha256(generated).hexdigest(),
            'recipeSha256': hashlib.sha256(locked_recipe.encode()).hexdigest(),
            'inputs': sorted(actual),
            'authenticatedModulesAndNushell': authenticated,
        }, indent=2) + '\n')
    except (KeyError, OSError, ValueError, subprocess.SubprocessError, yaml.YAMLError) as error:
        print(f'BlueBuild input validation failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
