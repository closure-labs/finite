#!/usr/bin/env python3
"""Authenticate the Decider bot for Finite GNOME qualification proposals."""
import json
import re
import subprocess
from urllib.parse import quote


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
