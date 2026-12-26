#!/usr/bin/env python3
"""Select CI work conservatively from the event's complete Git diff."""
import json
import os
from pathlib import Path
import re
import subprocess

# Other files under docs/ include machine-readable fixtures and policy
# examples consumed by the aggregate. Only known prose is exempt.
GUIDES = {'README.md', 'SECURITY.md', 'LICENSE', 'LICENSE.md', '.great_cto/tasks.md'}


def requires_checks(paths):
    return not paths or any(
        path not in GUIDES and not (path.startswith('docs/') and path.endswith('.md')
                                    and path != 'docs/maintainer-decision-app.md')
        for path in paths
    )


def revisions(event_name, event):
    if event_name == 'pull_request':
        base = event['pull_request']['base']['sha']
        head = os.environ['GITHUB_SHA']
    elif event_name == 'merge_group':
        base, head = event['merge_group']['base_sha'], event['merge_group']['head_sha']
    elif event_name == 'push':
        base, head = event['before'], event['after']
    else:
        return None
    if any(not re.fullmatch(r'[0-9a-f]{40}', sha) or set(sha) == {'0'} for sha in (base, head)):
        return None
    return base, head


def changed_paths(event_name, event):
    comparison = revisions(event_name, event)
    if comparison is None:
        return None
    # PR checks run on the assembled merge. Compare that exact tree with
    # its base, including both sides of a rename and without API file caps.
    raw = subprocess.check_output(
        ['git', 'diff', '--no-renames', '--name-only', '-z', *comparison, '--'], timeout=30, stderr=subprocess.DEVNULL,
    )
    return [os.fsdecode(path) for path in raw.split(b'\0') if path]


def main():
    try:
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
        paths = changed_paths(os.environ['GITHUB_EVENT_NAME'], event)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        print(f'::warning::Change detection unavailable. Running full validation ({type(error).__name__}).')
        paths = None
    checks = requires_checks(paths)
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        print('checks=' + json.dumps(checks), file=output)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write('Nix and runtime contracts ' + ('selected.' if checks else 'skipped for documentation.') + '\n')


if __name__ == '__main__':
    main()
