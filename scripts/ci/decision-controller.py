#!/usr/bin/env python3
"""Withdraw a retained legacy acceptance through a reviewed proposal."""
import argparse
import json
import os
import subprocess
import sys

import decision_controller as controller
import decision_revocation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('revoke',))
    parser.add_argument('--decision-hash', required=True)
    parser.add_argument('--rationale', required=True)
    args = parser.parse_args()
    controller.trusted_context()
    if (os.environ.get('GITHUB_WORKFLOW_REF') != controller.AUDIT_WORKFLOW_REF
            or os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch'
            or os.environ.get('GITHUB_REF_PROTECTED') != 'true'):
        raise ValueError('Legacy revocation requires manual dispatch on protected main')
    proposal = decision_revocation.create(args.decision_hash, args.rationale, controller.REPOSITORY,
                                          os.environ.get('FINITE_REVIEW_BOT_LOGIN'),
                                          controller.ROOT / 'automation/decisions/security', github=controller.api)
    print(json.dumps({'pullRequest': controller.propose(proposal)}))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print('Revocation proposal failed: ' + str(error), file=sys.stderr)
        sys.exit(2)
