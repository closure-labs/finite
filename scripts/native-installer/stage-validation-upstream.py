#!/usr/bin/env python3
"""Stage an authenticated Bluefin fixture in a disposable qualification recipe."""
import argparse
import json
from pathlib import Path
import re
import runpy


def stage(profile, fixture_path, receipt_path, role):
    upstream = runpy.run_path('scripts/ci/bluefin-upstream.py')
    base = upstream['recipes'](include_native=True)[profile]
    fixture = json.loads(fixture_path.read_text())[profile]
    candidate = upstream['digest'](fixture['digest'])
    info = upstream['inspect'](base['base'] + '@' + candidate)
    packages = json.loads(info['Labels']['dev.hhd.rechunk.info'])['packages']
    if ((role == 'update' and candidate == base['digest'])
            or info['Digest'] != candidate or info['Architecture'] != 'amd64'
            or info['Os'] != 'linux' or info['Labels']['org.opencontainers.image.version'] != fixture['version']
            or info['Labels']['ostree.linux'] != fixture['kernelRelease'] or 'kmod-v4l2loopback' not in packages):
        raise ValueError(f'Unexpected upstream qualification fixture identity for {profile}')
    authentication = upstream['authenticate'](base['base'], candidate)
    recipe = Path('recipes', profile + '.yml')
    revised, count = re.subn(r'^image-version: stable@sha256:[0-9a-f]{64}$',
                             'image-version: latest@' + candidate, recipe.read_text(), flags=re.M)
    if count != 1:
        raise ValueError('Expected exactly one pinned stable recipe input')
    receipt_path.write_text(json.dumps({
        'profile': profile, 'base': base['base'] + '@' + base['digest'], role: authentication,
        f'{role}ProvidesZfs': 'kmod-zfs' in packages, **fixture,
    }, indent=2) + '\n')
    recipe.write_text(revised)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=('finite-native', 'finite-native-dev'))
    parser.add_argument('fixture', type=Path)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('role', choices=('update', 'candidate'))
    args = parser.parse_args()
    stage(args.profile, args.fixture, args.receipt, args.role)
