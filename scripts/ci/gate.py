#!/usr/bin/env python3
"""Require success for selected jobs and explicit skips for unselected jobs."""
import json
import os


def failures(needs, event):
    errors = []
    if event not in ('pull_request', 'merge_group', 'push', 'workflow_dispatch'):
        return [f'Unsupported validation event: {event!r}']
    if set(needs) != {'impact', 'checks', 'repository-secrets'}:
        return ['Unexpected source gate dependencies']
    if any(needs['checks'].get('outputs', {}).values()):
        return ['Unexpected image selection in source checks']
    # Native needs binds this real job to the same workflow execution/head.
    # A separate run, old receipt or historical scan cannot satisfy it.
    scan = needs.get('repository-secrets', {}).get('result')
    wanted = 'success' if event in ('pull_request', 'merge_group') else 'skipped'
    if scan != wanted:
        errors.append('Repository scan did not produce the required native job result')
    if needs['impact']['result'] != 'success':
        errors.append(f'impact: expected success, got {needs["impact"]["result"]}')
    if errors:
        return errors
    selection = needs['impact'].get('outputs', {}).get('checks')
    if selection not in ('true', 'false') or (event == 'workflow_dispatch' and selection != 'true'):
        return ['Missing or invalid source selection']
    checks = selection == 'true'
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
