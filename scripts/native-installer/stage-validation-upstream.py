#!/usr/bin/env python3
"""Stage an authenticated lifecycle fixture in a disposable recipe."""
import argparse
import json
from pathlib import Path
import re
import runpy


def stage(profile, fixture_path, receipt_path, role):
    upstream = runpy.run_path('scripts/ci/bluefin-upstream.py')
    recipe_pin = upstream['recipe'](profile)
    fixtures = json.loads(fixture_path.read_text())
    baseline = fixtures['baseline'][profile]
    fixture = baseline if role == 'baseline' else fixtures[profile]
    candidate = upstream['digest'](fixture['digest'])
    if role == 'update' and candidate == baseline['digest']:
        raise ValueError('The lifecycle update must differ from the baseline')
    info = upstream['inspect'](recipe_pin['base'] + '@' + candidate)
    packages = json.loads(info['Labels']['dev.hhd.rechunk.info'])['packages']
    if (info['Digest'] != candidate or info['Architecture'] != 'amd64'
            or info['Os'] != 'linux' or info['Labels']['org.opencontainers.image.version'] != fixture['version']
            or info['Labels']['ostree.linux'] != fixture['kernelRelease'] or 'kmod-v4l2loopback' not in packages):
        raise ValueError(f'Unexpected upstream lifecycle fixture identity for {profile}')
    authentication = upstream['authenticate'](recipe_pin['base'], candidate)
    recipe = Path('recipes', profile + '.yml')
    channel = 'stable' if role == 'baseline' else 'latest'
    prior = re.escape(recipe_pin['channel'] + '@' + recipe_pin['digest'])
    revised, count = re.subn(r'^image-version: ' + prior + r'$',
                             'image-version: ' + channel + '@' + candidate, recipe.read_text(), flags=re.M)
    if count != 1:
        raise ValueError('Expected exactly one pinned recipe input')
    receipt_path.write_text(json.dumps({
        'profile': profile, 'base': recipe_pin['base'] + '@' + baseline['digest'], role: authentication,
        f'{role}ProvidesZfs': 'kmod-zfs' in packages, **fixture,
    }, indent=2) + '\n')
    recipe.write_text(revised)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=('finite-native', 'finite-native-dev'))
    parser.add_argument('fixture', type=Path)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('role', choices=('baseline', 'update'))
    args = parser.parse_args()
    stage(args.profile, args.fixture, args.receipt, args.role)
