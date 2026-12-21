#!/usr/bin/env python3
"""Select an explicit manual channel without relaxing validation or publication."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from image_identity import VINTAGE_TAGS
from impact import PROFILES

ACTIVE_PROFILES = {'finite', 'finite-dev'}
CHECKS_ONLY = 'checks-only'
VINTAGE_PAIR = 'finite-vintage-pair'

CHANNELS = {channel: profile for profile, channel in PROFILES.items() if profile in ACTIVE_PROFILES}
CHANNELS.update({tag: profile for profile, tag in VINTAGE_TAGS.items()})
RECOVERY_CHANNELS = {*CHANNELS, 'finite-native-dev'}


def validate_diagnostic(enabled, event_name, target, reconcile, run, digest, repository, ref):
    if type(enabled) is not bool:
        raise ValueError('Diagnostic security must be a boolean')
    if not enabled:
        return
    if (event_name != 'workflow_dispatch' or target not in CHANNELS or reconcile or run or digest
            or repository != 'closure-labs/finite' or not ref.startswith('refs/heads/')
            or ref == 'refs/heads/main'):
        raise ValueError('Diagnostic security requires one explicit unpublished validation branch channel')


def validate_resume(event_name, target, reconcile, run, digest, repository, ref):
    if not run and not digest:
        return
    if (not isinstance(run, str) or not re.fullmatch(r'[1-9][0-9]*', run)
            or not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest)
            or event_name != 'workflow_dispatch' or target not in CHANNELS or reconcile
            or repository != 'closure-labs/finite' or ref != 'refs/heads/main'):
        raise ValueError('Resume requires a trusted main manual channel, origin run and immutable digest')


def validate_recovery_revision(env, target):
    revision = env.get('RECOVERY_REVISION', '')
    if not revision:
        return
    if (env['GITHUB_EVENT_NAME'] != 'workflow_dispatch' or env.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
            or env.get('GITHUB_REF') != 'refs/heads/main' or target not in RECOVERY_CHANNELS
            or any(env.get(key) for key in ('RESUME_RUN', 'RESUME_DIGEST', 'DECISION_REQUEST',
                                            'PROPOSAL_HASH', 'PREPARE_RUN', 'PACKET_REF'))
            or any(env.get(key) == 'true' for key in ('DIAGNOSTIC_SECURITY', 'RECONCILE', 'FORCE_QUALIFY'))):
        raise ValueError('Revision-bound channel recovery requires one automatic publication profile on protected main')
    if not re.fullmatch('[0-9a-f]{40}', revision) or revision != env.get('GITHUB_SHA'):
        raise ValueError('Recovery revision no longer matches protected main; check channel drift again')


def validate_branch_qualification(env, target):
    ref = env.get('GITHUB_REF', '')
    branch = (env.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
              and env.get('GITHUB_REPOSITORY') == 'closure-labs/finite'
              and ref.startswith('refs/heads/') and len(ref) > len('refs/heads/')
              and ref != 'refs/heads/main')
    qualify = env.get('FORCE_QUALIFY') == 'true'
    if qualify and ref != 'refs/heads/main':
        if not branch or target not in CHANNELS:
            raise ValueError('Branch VM qualification requires one explicit Vintage channel on a repository branch')
    gnome = env.get('GNOME_WAYLAND', 'false')
    if gnome not in ('true', 'false'):
        raise ValueError('GNOME Wayland qualification must be true or false')
    if gnome == 'true' and not (branch and qualify and CHANNELS.get(target) == 'finite-dev'):
        raise ValueError('GNOME Wayland qualification requires a non-main Finite Vintage Dev branch dispatch with qualify=true')


def select(event_name, target, reconcile):
    if not isinstance(target, str) or target not in {CHECKS_ONLY, VINTAGE_PAIR, *CHANNELS}:
        raise ValueError('Unknown release target')
    if type(reconcile) is not bool:
        raise ValueError('Reconcile must be a boolean')
    if event_name != 'workflow_dispatch':
        if target == CHECKS_ONLY and not reconcile:
            return None  # Keep event-based impact selection for pushes and reviews.
        raise ValueError('Explicit release targets require workflow_dispatch')
    if reconcile:
        if target != VINTAGE_PAIR:
            raise ValueError('Reconciliation requires finite-vintage-pair')
        return None  # The drift check supplies the profiles.
    if target == CHECKS_ONLY:
        return {'checks': True, 'nix': False, 'profiles': [], 'native_profiles': []}
    if target == VINTAGE_PAIR:
        return {'checks': True, 'nix': False, 'profiles': sorted(ACTIVE_PROFILES)}
    # All Nix/runtime checks still run. With no revision diff to compare, select
    # the requested profile directly instead of invoking payload comparison.
    return {'checks': True, 'nix': False, 'profiles': [CHANNELS[target]]}


def release_route(env):
    """Identify a recorded proposal without treating the push itself as approval."""
    event = env['GITHUB_EVENT_NAME']
    protected = env.get('GITHUB_REPOSITORY') == 'closure-labs/finite' and env.get('GITHUB_REF') == 'refs/heads/main'
    proposal = env.get('PROPOSAL_HASH', '')
    prepare = env.get('PREPARE_RUN', '')
    packet = env.get('PACKET_REF', '')
    if proposal or packet or prepare:
        if event != 'workflow_dispatch' or not protected:
            raise ValueError('Release recovery requires a manual dispatch on protected main')
        if prepare:
            if proposal or packet or not re.fullmatch(r'[1-9][0-9]{0,19}(/[1-9][0-9]{0,9})?', prepare):
                raise ValueError('Prepare requires one build run ID with an optional attempt')
        elif not re.fullmatch('[0-9a-f]{64}', proposal):
            raise ValueError('Publication requires an approved proposal hash')
        if env.get('RELEASE_TARGET') != VINTAGE_PAIR:
            raise ValueError('Release recovery requires finite-vintage-pair')
        if (any(env.get(key) for key in ('RESUME_RUN', 'RESUME_DIGEST', 'DECISION_REQUEST'))
                or any(env.get(key) == 'true' for key in
                       ('RECONCILE', 'DIAGNOSTIC_SECURITY', 'FORCE_QUALIFY'))):
            raise ValueError('Release recovery cannot be combined with image qualification options')
        return proposal, True
    if event != 'push' or not protected:
        return '', False
    payload = json.loads(Path(env['GITHUB_EVENT_PATH']).read_text())
    before, after = payload['before'], payload['after']
    if (after != env['GITHUB_SHA'] or not all(re.fullmatch('[0-9a-f]{40}', rev) and int(rev, 16)
                                              for rev in (before, after))):
        raise ValueError('Cannot identify protected push revisions')
    raw = subprocess.check_output(['git', 'diff', '--name-status', '--no-renames', '-z', before, after, '--'])
    fields = raw.split(b'\0')[:-1]
    changes = list(zip(fields[::2], fields[1::2], strict=True))
    proposals = [path for status, path in changes if status == b'A' and
                 re.fullmatch(rb'automation/decisions/releases/[0-9a-f]{64}\.json', path)]
    if len(proposals) > 1:
        raise ValueError('Multiple release decisions merged together; dispatch each approved proposal explicitly')
    if not proposals:
        return '', False
    return proposals[0].rsplit(b'/', 1)[1][:-5].decode(), len(changes) == 1


def main():
    reconcile = os.environ.get('RECONCILE', 'false')
    if reconcile not in {'true', 'false'}:
        raise ValueError('Reconcile must be true or false')
    target = os.environ.get('RELEASE_TARGET', CHECKS_ONLY)
    if target == VINTAGE_PAIR and (os.environ.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
                                   or os.environ.get('GITHUB_REF') != 'refs/heads/main'):
        raise ValueError('Paired Vintage builds require protected main')
    if target in (CHECKS_ONLY, VINTAGE_PAIR) and os.environ.get('DECISION_REQUEST'):
        raise ValueError('Decision recovery requires a single channel')
    if target == CHECKS_ONLY and os.environ.get('FORCE_QUALIFY') == 'true':
        raise ValueError('Qualification requires an explicit image target')
    validate_recovery_revision(os.environ, target)
    diagnostic = os.environ.get('DIAGNOSTIC_SECURITY', 'false')
    if diagnostic not in {'true', 'false'}:
        raise ValueError('Diagnostic security must be true or false')
    validate_branch_qualification(os.environ, target)
    validate_diagnostic(diagnostic == 'true', os.environ['GITHUB_EVENT_NAME'], target,
                        reconcile == 'true', os.environ.get('RESUME_RUN', ''),
                        os.environ.get('RESUME_DIGEST', ''), os.environ.get('GITHUB_REPOSITORY', ''),
                        os.environ.get('GITHUB_REF', ''))
    proposal, publication_only = release_route(os.environ)
    if publication_only:
        plan = {'checks': False, 'nix': False, 'profiles': [], 'native_profiles': []}
    elif target in ('finite-native', 'finite-native-dev'):
        if (os.environ['GITHUB_EVENT_NAME'] != 'workflow_dispatch' or reconcile == 'true'
                or os.environ.get('GITHUB_REPOSITORY') != 'closure-labs/finite'
                or os.environ.get('GITHUB_REF') != 'refs/heads/main'):
            raise ValueError('Native qualification requires an explicit protected main dispatch')
        plan = {'checks': True, 'nix': False, 'profiles': [], 'native_profiles': [target]}
    else:
        plan = select(os.environ['GITHUB_EVENT_NAME'], target, reconcile == 'true')
    validate_resume(os.environ['GITHUB_EVENT_NAME'], target, reconcile == 'true',
                    os.environ.get('RESUME_RUN', ''), os.environ.get('RESUME_DIGEST', ''),
                    os.environ.get('GITHUB_REPOSITORY', ''), os.environ.get('GITHUB_REF', ''))
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        if proposal:
            print('proposal=' + proposal, file=output)
        if publication_only:
            print('publication_only=true', file=output)
        print('selected=' + str(plan is not None).lower(), file=output)
        if plan is not None:
            for name, value in plan.items():
                print(name + '=' + json.dumps(value, separators=(',', ':')), file=output)
    if plan is not None:
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            if publication_only:
                summary.write(f'Publishing approved release proposal `{proposal}`.\n' if proposal else
                              f'Preparing qualified build `{os.environ["PREPARE_RUN"]}` for review.\n')
            elif target == CHECKS_ONLY:
                summary.write('Source checks only. No images selected.\n')
            else:
                summary.write(f'Selected image channel: `{target}`.\n')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Release selection failed: {error}')
