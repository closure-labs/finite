#!/usr/bin/env python3
"""Refine the image matrix using Nix's evaluated payload dependencies."""
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode

from impact import PROFILES, revisions
from image_identity import NATIVE_PRODUCTS, PRODUCTS


def evaluate(revision):
    repository = subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], text=True).strip()
    installable = 'git+' + Path(repository).as_uri() + '?' + urlencode({'rev': revision}) + '#packages.x86_64-linux'
    result = subprocess.run([
        'nix', 'eval', '--accept-flake-config', '--no-update-lock-file', '--no-write-lock-file',
        '--json', installable, '--apply',
        'p: { generic = p.image-payload.drvPath; }',
    ], check=True, stdout=subprocess.PIPE, text=True, timeout=300)
    identities = json.loads(result.stdout)
    if set(identities) != {'generic'} or any(
        not isinstance(value, str) or not re.fullmatch(r'/nix/store/[a-z0-9]{32}-.+\.drv', value)
        for value in identities.values()
    ):
        raise ValueError('Invalid payload derivation identities')
    return identities


def select(explicit, before, after, products=PRODUCTS):
    selected = set(explicit)
    if not selected <= set(products):
        raise ValueError('Unsupported image profile')
    if before['generic'] != after['generic']:
        selected.update(products)
    return sorted(selected)


def refine(plan, event_name, event, head, evaluator=evaluate, products=PRODUCTS):
    explicit = plan['profiles']
    if not plan['nix'] or set(explicit) == set(products):
        return explicit, None
    comparison = revisions(event_name, event)
    if comparison is None:
        raise ValueError('Missing comparison revisions')
    base = comparison[0]
    # Compare the current target with the actual assembled PR/queue revision.
    # GITHUB_SHA names the same checkout used by checks and image builds.
    if not re.fullmatch(r'[0-9a-f]{40,64}', head):
        raise ValueError('Invalid checkout revision')
    before, after = evaluator(base), evaluator(head)
    return select(explicit, before, after, products), {'base': base, 'head': head, 'before': before, 'after': after}


def main():
    evidence = None
    try:
        values = json.loads(os.environ['IMPACT'])
        plan = {name: json.loads(values[name]) for name in ('nix', 'profiles')}
        native = json.loads(values.get('native_profiles', '[]'))
        if (type(plan['nix']) is not bool or not isinstance(plan['profiles'], list)
                or not set(plan['profiles']) <= set(PROFILES)
                or not isinstance(native, list) or not set(native) <= NATIVE_PRODUCTS):
            raise ValueError('Invalid initial selection')
        if os.environ['GITHUB_EVENT_NAME'] == 'workflow_dispatch' and native not in ([], ['finite-native']):
            raise ValueError('Only Native stable can be dispatched')
        plan['profiles'] = sorted(set(plan['profiles']) | set(native))
        selected, evidence = refine(
            plan, os.environ['GITHUB_EVENT_NAME'],
            json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()), os.environ['GITHUB_SHA'],
        )
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError) as error:
        if os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch':
            raise SystemExit('Invalid manual selection. Refusing to expand the image matrix.') from error
        print(f'::warning::Payload comparison unavailable; selecting all images ({type(error).__name__}).')
        selected = sorted(PRODUCTS)
    matrix = {'include': [{'profile': profile, 'channel': PROFILES[profile]} for profile in selected if profile in PROFILES]}
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        print(f'images={str(bool(matrix["include"])).lower()}', file=output)
        print('matrix=' + json.dumps(matrix, separators=(',', ':')), file=output)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write('### Image selection\n\n' + (', '.join(selected) or 'No image inputs changed.') + '\n')
        if evidence:
            summary.write('\nPayload dependency comparison:\n\n```json\n' + json.dumps(evidence, indent=2) + '\n```\n')


if __name__ == '__main__':
    main()
