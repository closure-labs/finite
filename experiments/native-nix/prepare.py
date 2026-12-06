#!/usr/bin/env python3
"""Prepare a local-only Fedora Nix pilot in a disposable Finite build context."""
import argparse
import hashlib
from pathlib import Path
import re
import shutil

import yaml

PROFILE = 'finite-native-fedora-nix-pilot'
SCRIPT = 'fedora-nix-pilot.sh'
BACKPORT_SCRIPT = 'install-backport.sh'
BACKPORT_BASE = 'fedora-nix-pilot-base.yml'
BACKPORT = '2.35.6-1.fc45.finite.1'
BACKPORT_FILES = {
    f'{package}-{BACKPORT}.{arch}.rpm'
    for arch, packages in {
        'x86_64': ('nix', 'nix-core', 'nix-libs'),
        'noarch': ('nix-daemon', 'nix-filesystem', 'nix-legacy', 'nix-system'),
    }.items()
    for package in packages
}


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


def backport_inventory(directory):
    entries = {}
    for line in (directory / 'SHA256SUMS').read_text().splitlines():
        digest, name = line.split('  ', 1)
        if name not in BACKPORT_FILES or name in entries or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('Unexpected Fedora Nix RPM in the build manifest')
        entries[name] = digest
    if entries.keys() != BACKPORT_FILES:
        raise ValueError('Fedora Nix backport requires the complete runtime package set')
    for name, digest in entries.items():
        source = directory / name
        if not source.is_file() or source.is_symlink():
            raise ValueError(f'Missing Fedora Nix backport package: {name}')
        with source.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                raise ValueError(f'Fedora Nix backport checksum differs: {name}')


def prepare(workspace, backport_rpms=None):
    recipe = workspace / 'recipes' / (PROFILE + '.yml')
    script = workspace / 'files/scripts' / SCRIPT
    document = pilot_recipe((workspace / 'recipes/finite-native.yml').read_text())
    copies = {script: Path(__file__).with_name(SCRIPT)}
    paths = [recipe, script]
    if backport_rpms is not None:
        backport_inventory(backport_rpms)
        base = workspace / 'recipes' / BACKPORT_BASE
        assets = workspace / 'files/fedora-nix-pilot-rpms'
        stock_base = {'from-file': 'shared/base.yml'}
        if document['modules'].count(stock_base) != 1:
            raise ValueError('Expected exactly one shared base in the native pilot recipe')
        base_document = yaml.safe_load((workspace / 'recipes/shared/base.yml').read_text())
        positions = [index for index, module in enumerate(base_document['modules'])
                     if module.get('type') == 'dnf@v1' and {'nix', 'nix-daemon'}.issubset(
                         module.get('install', {}).get('packages', []))]
        if len(positions) != 1:
            raise ValueError('Expected one Fedora Nix install before setting up Finite units')
        base_document['modules'].insert(positions[0] + 1, {'type': 'script@v1', 'scripts': [BACKPORT_SCRIPT]})
        document['modules'][document['modules'].index(stock_base)] = {'from-file': BACKPORT_BASE}
        document['labels']['io.finite.fedora-nix-backport'] = BACKPORT
        installer = workspace / 'files/scripts' / BACKPORT_SCRIPT
        copies[installer] = Path(__file__).with_name(BACKPORT_SCRIPT)
        paths.extend((base, assets, installer))
    for path in paths:
        if path.exists() or path.is_symlink():
            raise ValueError('Use a fresh disposable build context. File already exists: ' + str(path))
    if backport_rpms is not None:
        with base.open('x') as output:
            yaml.safe_dump(base_document, output, sort_keys=False)
        assets.mkdir()
        for name in sorted(BACKPORT_FILES | {'SHA256SUMS'}):
            shutil.copyfile(backport_rpms / name, assets / name)
    for path, source in copies.items():
        with path.open('x') as output:
            output.write(source.read_text())
        path.chmod(0o755)
    with recipe.open('x') as output:
        yaml.safe_dump(document, output, sort_keys=False)
    return recipe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', type=Path, help='disposable export of a reviewed Finite revision')
    parser.add_argument('--backport-rpms', type=Path, help='packages from the Fedora Nix backport Containerfile')
    args = parser.parse_args()
    try:
        print(prepare(args.workspace.resolve(strict=True), args.backport_rpms))
    except (KeyError, OSError, TypeError, ValueError, yaml.YAMLError) as error:
        parser.exit(1, f'Fedora Nix pilot preparation stopped. {error}\n')


if __name__ == '__main__':
    main()
