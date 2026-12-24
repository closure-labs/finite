#!/usr/bin/env python3
"""Require success for selected jobs and explicit skips for unselected jobs."""
import json
import os

from impact import PROFILES


def failures(needs, event):
    errors = []
    if event not in ('pull_request', 'merge_group', 'push', 'workflow_dispatch'):
        return [f'Unsupported validation event: {event!r}']
    if set(needs) != {'impact', 'docs', 'checks', 'repository-secrets'}:
        return ['Unexpected source gate dependencies']
    if any(needs['checks'].get('outputs', {}).values()):
        return ['Unexpected image selection in source checks']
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
    try:
        profiles = json.loads(outputs['profiles'])
        if not isinstance(profiles, list) or not set(profiles) <= set(PROFILES):
            raise ValueError('Invalid source impact profiles')
        if not checks and (profiles or outputs.get('nix') != 'false'):
            raise ValueError('Impacted inputs require Nix/runtime checks')
        if event == 'workflow_dispatch' and (not checks or profiles or outputs.get('nix') != 'false'):
            raise ValueError('Manual runs require source checks only')
    except (KeyError, TypeError, ValueError) as error:
        errors.append(f'Missing or invalid source selection: {error}')
    wanted = 'success' if checks else 'skipped'
    actual = needs['checks']['result']
    if actual != wanted:
        errors.append(f'checks: expected {wanted}, got {actual}')
    return errors


if __name__ == '__main__':
    errors = failures(json.loads(os.environ['NEEDS']), os.environ.get('GITHUB_EVENT_NAME', ''))
    for error in errors:
        print(f'::error::{error}')
    raise SystemExit(bool(errors))
