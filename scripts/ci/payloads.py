#!/usr/bin/env python3
"""Format the explicit Vintage dispatch as a GitHub Actions image matrix."""
import json
import os

from impact import PROFILES


def manual_profiles(event_name, outputs):
    if (event_name != 'workflow_dispatch' or not isinstance(outputs, dict)
            or outputs.get('checks') != 'true' or outputs.get('nix') != 'false'
            or outputs.get('proposal', '') != '' or json.loads(outputs.get('native_profiles', '[]')) != []):
        raise ValueError('Expected a manual source-check plan')
    profiles = json.loads(outputs['profiles'])
    if (not isinstance(profiles, list) or len(profiles) > 1
            or any(not isinstance(profile, str) or profile not in PROFILES for profile in profiles)):
        raise ValueError('Expected checks only or one Vintage profile')
    return profiles


def main():
    try:
        selected = manual_profiles(os.environ['GITHUB_EVENT_NAME'], json.loads(os.environ['IMPACT']))
    except (KeyError, ValueError, TypeError) as error:
        raise SystemExit('Invalid manual selection. Refusing to expand the image matrix.') from error
    matrix = {'include': [{'profile': profile, 'channel': PROFILES[profile]} for profile in selected]}
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        print(f'images={str(bool(selected)).lower()}', file=output)
        print('matrix=' + json.dumps(matrix, separators=(',', ':')), file=output)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write('### Image selection\n\n' + (selected[0] if selected else 'Source checks only.') + '\n')


if __name__ == '__main__':
    main()
