#!/usr/bin/env python3
"""Authenticate the Decider identity and the Bluefin proposal branch."""
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote

from github_api import get_json

REPOSITORY = 'closure-labs/finite'
BRANCH = 'automation/decider-update-bluefin'


def bot_identity(slug, expected_bot):
    if not re.fullmatch(r'[a-z0-9_-]+', slug):
        raise ValueError('Invalid Decider App slug')
    login = slug + '[bot]'
    if login != expected_bot:
        raise ValueError('Token App differs from configured Decider bot')
    user = json.loads(subprocess.check_output(['gh', 'api', 'users/' + quote(login, safe='')],
                                              text=True, timeout=30))
    if (not isinstance(user, dict) or user.get('login') != login or user.get('type') != 'Bot'
            or type(user.get('id')) is not int or user['id'] <= 0):
        raise ValueError('GitHub did not authenticate the configured Decider bot')
    return user


def identity(slug, expected_bot):
    user = bot_identity(slug, expected_bot)
    login = user['login']
    head = quote('closure-labs:' + BRANCH, safe='')
    pulls = get_json(f'repos/{REPOSITORY}/pulls?state=open&head={head}&per_page=2')
    if not isinstance(pulls, list) or len(pulls) > 1:
        raise ValueError('Cannot establish a unique Bluefin proposal on the Decider branch')
    if pulls:
        pull = pulls[0]
        if (pull['state'] != 'open'
                or pull['head']['ref'] != BRANCH or pull['head']['repo']['full_name'] != REPOSITORY
                or pull['base']['ref'] != 'main' or pull['base']['repo']['full_name'] != REPOSITORY
                or pull['user']['login'] != login or pull['user']['type'] != 'Bot'
                or type(pull['user']['id']) is not int or pull['user']['id'] != user['id']):
            raise ValueError('Existing Bluefin proposal differs from the authenticated Decider identity or scope')
    return {'name': login, 'email': f'{user["id"]}+{login}@users.noreply.github.com',
            'pr-author': 'app/' + slug, 'branch': BRANCH}


if __name__ == '__main__':
    if (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('GITHUB_REPOSITORY') != REPOSITORY
            or os.environ.get('GITHUB_REF') != 'refs/heads/main'):
        raise SystemExit('Bluefin proposals require the hosted main workflow')
    outputs = identity(os.environ['APP_SLUG'], os.environ['EXPECTED_BOT'])
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        for key, value in outputs.items():
            print(f'{key}={value}', file=output)
