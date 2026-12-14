#!/usr/bin/env python3
"""Check that community Nix accepts only an unambiguous completed resume."""

import argparse
import json
from pathlib import Path
import runpy
import sys


def validate(prefetch):
    fixture = runpy.run_path(str(Path(__file__).with_name('completed-resume-416.py')))
    size = fixture['PAYLOAD_BYTES']
    valid = f'bytes */{size}'
    cases = (
        ('complete', [valid], 'pass'),
        ('case-insensitive', [valid.upper()], 'pass'),
        ('missing', [], 'fail'),
        ('empty-length', ['bytes */'], 'fail'),
        ('zero', ['bytes */0'], 'fail'),
        ('shorter', [f'bytes */{size - 1}'], 'fail'),
        ('longer', [f'bytes */{size + 1}'], 'fail'),
        ('overflow', [f'bytes */{2**64}'], 'fail'),
        ('wrong-unit', [f'items */{size}'], 'fail'),
        ('trailing-data', [valid + '?'], 'fail'),
        ('duplicate', [valid, valid], 'fail'),
        ('conflicting', [f'bytes */{size - 1}', valid], 'fail'),
    )
    results = []
    for name, headers, expected in cases:
        # Only the exact Range retry followed by a 416 counts as a rejection.
        # A timeout or unrelated client failure is inconclusive and fails the test.
        result = fixture['reproduce'](prefetch, timeout=30, unsatisfied_ranges=headers)
        row = {'case': name, 'expected': expected, 'observed': result['status']}
        if result['status'] != expected:
            row['diagnostics'] = result
        results.append(row)
    passed = all(row['observed'] == row['expected'] for row in results)
    return {'schema': 1, 'status': 'pass' if passed else 'fail', 'binary': result['binary'],
            'version': result['version'], 'cases': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('prefetch', type=Path, help='Path to nix-prefetch-url or its bin directory')
    args = parser.parse_args()
    binary = args.prefetch / 'nix-prefetch-url' if args.prefetch.is_dir() else args.prefetch
    try:
        report = validate(binary)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))
    return 0 if report['status'] == 'pass' else 1


if __name__ == '__main__':
    sys.exit(main())
