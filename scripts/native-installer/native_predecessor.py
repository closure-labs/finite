#!/usr/bin/env python3
"""Pick the reviewed stable bootstrap baseline or the actual published digest."""
import argparse
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')


def stable_predecessor(published, candidate, root=ROOT):
    if published == '':
        baseline = json.loads((root / 'sources/native-stable-predecessor.json').read_text())
        evidence = baseline.get('evidence')
        if (type(baseline.get('schema')) is not int or baseline['schema'] != 1
                or baseline.get('profile') != 'finite-native' or not isinstance(evidence, str)
                or not re.fullmatch(r'https://github\.com/closure-labs/finite/actions/runs/[1-9][0-9]*/artifacts/[1-9][0-9]*', evidence)):
            raise ValueError('Missing reviewed stable native bootstrap baseline')
        published = baseline.get('digest')
    if (not DIGEST.fullmatch(str(published)) or not DIGEST.fullmatch(str(candidate))
            or published == candidate):
        raise ValueError('Stable lifecycle requires a distinct exact predecessor and candidate')
    return published


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('published')
    parser.add_argument('candidate')
    options = parser.parse_args()
    try:
        print(stable_predecessor(options.published, options.candidate))
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))
