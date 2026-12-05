#!/usr/bin/env python3
"""Prepare a local-only Fedora Nix pilot in a disposable Finite build context."""
import argparse
from pathlib import Path
import re

import yaml

PROFILE = 'finite-native-fedora-nix-pilot'
SCRIPT = 'fedora-nix-pilot.sh'


def pilot_recipe(source):
    document = yaml.safe_load(source)
    labels = document['labels']
    if (document['base-image'] != 'ghcr.io/ublue-os/bluefin'
            or not re.fullmatch(r'(stable|latest)@sha256:[a-f0-9]{64}', document['image-version'])
            or not re.fullmatch(r'[^@]+@sha256:[a-f0-9]{64}', document['cosign-version'])
            or document['alt-tags'] != ['finite-native']
            or labels['io.finite.profile'] != 'finite-native'
            or labels['io.finite.boot-architecture'] != 'native-composefs'
            or document['modules'][-1] != {'from-file': 'shared/final.yml'}):
        raise ValueError('Expected the digest-pinned Finite native recipe')
    document['name'] = PROFILE
    document['description'] = 'Local Finite native candidate with the Fedora Nix daemon'
    document['alt-tags'] = ['local-validation']
    labels['org.opencontainers.image.title'] = 'Finite Native Fedora Nix Pilot'
    labels['io.finite.profile'] = PROFILE
    labels['io.finite.validation-only'] = 'true'
    document['modules'].append({'type': 'script@v1', 'scripts': [SCRIPT]})
    return document


def prepare(workspace):
    recipe = workspace / 'recipes' / (PROFILE + '.yml')
    script = workspace / 'files/scripts' / SCRIPT
    document = pilot_recipe((workspace / 'recipes/finite-native.yml').read_text())
    body = Path(__file__).with_name(SCRIPT).read_text()
    for path in (recipe, script):
        if path.exists() or path.is_symlink():
            raise ValueError('Use a fresh disposable build context. File already exists: ' + str(path))
    with script.open('x') as output:
        output.write(body)
    script.chmod(0o755)
    with recipe.open('x') as output:
        yaml.safe_dump(document, output, sort_keys=False)
    return recipe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', type=Path, help='disposable export of a reviewed Finite revision')
    args = parser.parse_args()
    try:
        print(prepare(args.workspace.resolve(strict=True)))
    except (KeyError, OSError, TypeError, ValueError, yaml.YAMLError) as error:
        parser.exit(1, f'Fedora Nix pilot preparation stopped. {error}\n')


if __name__ == '__main__':
    main()
