#!/usr/bin/env python3
"""Read the original attempt from an exact artifact output of a successful dependency."""
import os
import re
import sys


def producer_attempt(name, prefix, run, current):
    match = re.fullmatch(re.escape(f'{prefix}-{run}-') + r'([1-9][0-9]*)', name)
    if not match or int(match[1]) > int(current):
        raise ValueError(f'Expected an artifact from this run for {prefix}')
    return match[1]


if __name__ == '__main__':
    try:
        print(producer_attempt(sys.argv[1], sys.argv[2], os.environ['GITHUB_RUN_ID'], os.environ['GITHUB_RUN_ATTEMPT']))
    except ValueError as error:
        sys.exit(str(error))
