#!/usr/bin/env python3
"""Require success for selected jobs and explicit skips for unselected jobs."""
import json
import os

from impact import NATIVE_PRODUCTS, PROFILES


def failures(needs, publish, event, resume=False):
    errors = []
    if event not in ('pull_request', 'merge_group', 'push', 'schedule', 'workflow_dispatch'):
        return [f'Unsupported validation event: {event!r}']
    premerge = event in ('pull_request', 'merge_group')
    native_channel = needs.get('checks', {}).get('outputs', {}).get('native_channel', '')
    if native_channel and (native_channel not in NATIVE_PRODUCTS or not publish):
        return ['Unsupported native channel or untrusted publication event']
    if publish and premerge:
        return ['Premerge validation cannot authorize publication']
    if type(resume) is not bool or (resume and (not publish or event != 'workflow_dispatch')):
        return ['Candidate resume requires the trusted manual publication path']
    # Native needs binds this real job to the same workflow execution/head.
    # A separate run, old receipt or historical scan cannot satisfy it.
    scan = needs.get('repository-secrets', {}).get('result')
    wanted = 'success' if event in ('pull_request', 'merge_group') else 'skipped'
    if scan != wanted:
        errors.append('Repository scan did not produce the required native job result')
    for job in ('impact', 'docs'):
        if needs[job]['result'] != 'success':
            errors.append(f'{job}: expected success, got {needs[job]["result"]}')
    # Dependent jobs cannot emit selections after a prerequisite failed.
    if errors:
        return errors
    outputs = needs['impact'].get('outputs', {})
    for name in ('checks', 'nix'):
        if outputs.get(name) not in ('true', 'false'):
            errors.append(f'Missing or invalid selection: {name}')
    checks = outputs.get('checks') == 'true'
    images = False
    if checks and needs['checks']['result'] != 'success':
        return [f"checks: expected success, got {needs['checks']['result']}"]
    try:
        explicit = json.loads(outputs['profiles'])
        if not isinstance(explicit, list) or not set(explicit) <= set(PROFILES):
            raise ValueError('Invalid explicit profiles')
        if checks and not premerge:
            selection = needs['checks'].get('outputs', {})
            rows = json.loads(selection['matrix'])['include']
            selected = [row['profile'] for row in rows]
            if len(selected) != len(set(selected)) or any(row != {'profile': row['profile'], 'channel': PROFILES[row['profile']]} for row in rows):
                raise ValueError('Invalid image matrix')
            if not set(explicit) <= set(selected):
                raise ValueError('An explicit image input was skipped')
            images = bool(selected)
            if selection['images'] != str(images).lower():
                raise ValueError('Inconsistent image selection')
        elif not checks and (explicit or outputs.get('nix') != 'false' or json.loads(outputs.get('native_profiles', '[]'))):
            raise ValueError('Image inputs require Nix/runtime checks')
    except (KeyError, TypeError, ValueError) as error:
        errors.append(f'Missing or invalid image selection: {error}')
    if resume and not images:
        errors.append('Candidate resume requires a selected image')
    expected = {
        'checks': checks,
        'payload': (images or bool(native_channel)) and not premerge and not resume,
        'images': images and not publish and event == 'workflow_dispatch',
        'publish': images and publish,
    }
    for job, required in expected.items():
        wanted = 'success' if required else 'skipped'
        actual = needs.get(job, {}).get('result')
        if actual != wanted:
            errors.append(f'{job}: expected {wanted}, got {actual}')
    return errors


if __name__ == '__main__':
    errors = failures(json.loads(os.environ['NEEDS']), os.environ['TRUSTED_PUBLICATION'] == 'true',
                      os.environ.get('GITHUB_EVENT_NAME', ''),
                      os.environ['RESUME_CANDIDATE'] == 'true')
    for error in errors:
        print(f'::error::{error}')
    raise SystemExit(bool(errors))
