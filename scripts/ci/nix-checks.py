#!/usr/bin/env python3
"""Retry Nix transport failures without repeating failed tests or evaluations."""
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
import time

from nix_observation import identity, write
import source_proof

DERIVATION = re.compile(r'/nix/store/[a-z0-9]{32}-finite-ci-checks\.drv')


def child_usage():
    # This serial wrapper starts no other children during a command. Daemon
    # builders and unrelated runner processes are outside RUSAGE_CHILDREN.
    try:
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        return (usage.ru_utime, usage.ru_stime, usage.ru_inblock, usage.ru_oublock)
    except OSError:
        return None


def usage_delta(before, after):
    if before is None or after is None:
        return None
    delta = [end - start for start, end in zip(before, after)]
    if any(value < 0 for value in delta):
        return None
    # ru_maxrss is a lifetime high-water mark, so it cannot be subtracted to
    # obtain per-command RSS. Do not report it as a phase measurement.
    return dict(zip(('userCpuSeconds', 'systemCpuSeconds', 'blockInputOperations',
                     'blockOutputOperations'), [round(value, 6) for value in delta]),
                scope='terminated-and-waited-children', includesDaemonWork=False)


def transient(output):
    output = re.sub(r'\x1b\[[0-9;]*m', '', output)
    # A transport warning earlier in the log must not hide a later build,
    # evaluation, authentication or integrity failure.
    permanent = (
        r'builder (?:for .*? failed|failed) with exit code|'
        r'hash mismatch|syntax error|undefined variable|attribute .* missing|'
        r'HTTP (?:error |response:? )?4(?!(?:08|16|29)\b)[0-9]{2}\b|'
        r'Permission denied|unauthorized|forbidden|No space left on device|Disk quota exceeded|'
        r'\b(?:SIGKILL|SIGTERM|SIGINT|Killed|Out of memory|oom-killed)\b|terminated by signal'
    )
    transport = (
        r'HTTP (?:error |response:? )?(?:408|429|500|502|503|504)\b|'
        r'(?:could not|couldn.t) resolve (?:host|hostname)|'
        r'(?:connection|network) (?:reset|timed out|is unreachable)|'
        r'(?:unable|failed) to download .*?(?:timed out|Timeout)|'
        r'(?:unable|failed) to download [^\n]*?curl error: '
        r'(?:Failure when receiving data from the peer|Failed sending data to the peer)|'
        r'Temporary failure in name resolution|TLS connect error'
    )
    if re.search(permanent, output, re.I):
        return False
    if re.search(r'HTTP (?:error |response:? )?416\b', output, re.I):
        # A warning for another download must not excuse an unrelated 416.
        # Only retry a resumed URL interrupted earlier in this same attempt.
        interrupted = re.compile(r"(?:unable|failed) to download '([^'\n]+)': [^\n]*"
                                 r'curl error: (?:Failure when receiving data from the peer|'
                                 r'Failed sending data to the peer|Transferred a partial file)[^\n]*'
                                 r'retrying from offset [1-9][0-9]*', re.I)
        ranges = list(re.finditer(r"(?:unable|failed) to download '([^'\n]+)': HTTP error 416\b", output, re.I))
        return bool(ranges) and all(any(prior[1] == failure[1]
            for prior in interrupted.finditer(output[:failure.start()])) for failure in ranges)
    return bool(re.search(transport, output, re.I))


def build(command, attempts=3, delay=30, *, stdout=None, observations=None):
    for attempt in range(1, attempts + 1):
        tail = deque(maxlen=500)
        if stdout is not None:
            stdout.seek(0)
            stdout.truncate()
        started, status = time.monotonic(), None
        usage_before, launched = child_usage(), False
        try:
            with subprocess.Popen(command, stdout=stdout if stdout is not None else subprocess.PIPE,
                                  stderr=subprocess.PIPE if stdout is not None else subprocess.STDOUT,
                                  text=True, errors='replace') as process:
                launched = True
                for line in process.stderr if stdout is not None else process.stdout:
                    print(line, end='', flush=True)
                    tail.append(line)
                status = process.wait()
        finally:
            if observations is not None:
                observations.append({'attempt': attempt, 'status': status,
                                     'seconds': round(time.monotonic() - started, 3),
                                     'childResourceUsage': usage_delta(usage_before, child_usage())
                                     if launched else None})
        if not status:
            return 0
        if status != 1 or attempt == attempts or not transient(''.join(tail)):
            return status if status > 0 else 128 - status
        print(f'::warning::Nix download failed (attempt {attempt}/{attempts}); '
              f'retrying in {attempt * delay}s.', flush=True)
        time.sleep(attempt * delay)
    return 1


def check_command(derivation, env=os.environ):
    if not DERIVATION.fullmatch(derivation):
        raise ValueError('Checks require one evaluated aggregate derivation')
    command = ['nix', 'build', '--accept-flake-config', '--verbose', '--print-build-logs']
    if env.get('GITHUB_ACTIONS') == 'true':
        temporary = Path(env.get('RUNNER_TEMP', ''))
        if not temporary.is_absolute():
            raise ValueError('Hosted checks require an absolute runner temporary directory')
        # Keep the successful aggregate and its proof outputs alive during the
        # bounded cache's post-job GC. No image, VM or signing material is rooted.
        command += ['--out-link', str(temporary / 'finite-checks-cache-root')]
    else:
        command += ['--no-link']
    return command + [derivation + '^*']


def run_checks(env=os.environ):
    # Release the Flake/Home Manager evaluator before builders start. Only the
    # exact evaluated aggregate is built, with its successful GC root retained.
    phases = {}
    records = []
    aggregate = None
    # Remove only this wrapper's old observations before considering reuse.
    for name in ('nix-checks.json', 'source-reuse.json'):
        (Path('.bluebuild') / name).unlink(missing_ok=True)
    configuration, reuse = source_proof.prepare(env)

    @contextmanager
    def phase(name):
        record = {'stage': name, 'startedAt': datetime.now(timezone.utc).isoformat(),
                  'status': None, 'outcome': 'error', 'attempts': []}
        started = time.monotonic()
        try:
            yield record
            record['outcome'] = 'success' if record['status'] == 0 else 'failure'
        finally:
            record['seconds'] = round(time.monotonic() - started, 3)
            phases[name] = record['seconds']
            records.append(record)

    try:
        if reuse is not None and reuse['hit'] is True:
            aggregate = reuse['producer']['aggregateDerivation']
            return 0
        # The hosted source checkout needs one commit. Tell Nix not to
        # compute a revision count from history we deliberately did not fetch.
        flake = 'git+' + Path.cwd().as_uri() + '?shallow=1' if env.get('GITHUB_ACTIONS') == 'true' else '.'
        with phase('Evaluate aggregate') as record:
            with tempfile.TemporaryFile(mode='w+', encoding='utf-8') as output:
                status = build(['nix', 'eval', '--accept-flake-config', '--no-update-lock-file',
                                '--no-write-lock-file', '--raw', flake + '#ci-checks.drvPath'],
                               stdout=output, observations=record['attempts'])
                record['status'] = status
                if status:
                    return status
                output.seek(0)
                value = output.read(4097)
                if len(value) > 4096:
                    raise ValueError('Oversized aggregate evaluation result')
                derivation = value.strip()
            command = check_command(derivation, env)
            aggregate = derivation
        with phase('Build aggregate') as record:
            record['status'] = build(command, observations=record['attempts'])
            return record['status']
    finally:
        if records:
            write('nix-checks.json', {**identity(env), 'phases': records, 'aggregateDerivation': aggregate,
                                      'reuseProof': configuration})
        if reuse is not None:
            if reuse['mode'] == 'shadow' and reuse['eligible'] is True:
                reuse['shadowMatch'] = (aggregate == reuse['producer']['aggregateDerivation']
                                       if len(records) == 2 and all(row['status'] == 0 for row in records) else None)
            write('source-reuse.json', reuse)
        summary = env.get('GITHUB_STEP_SUMMARY')
        if summary:
            with open(summary, 'a') as output:
                output.write('\n### Nix check phases\n\n| Phase | Seconds including retries |\n| --- | ---: |\n')
                for phase, elapsed in phases.items():
                    output.write(f'| {phase} | {elapsed:.2f} |\n')
                if reuse is not None:
                    output.write('\nSource proof: ' + reuse['mode'] + '; ' + str(reuse['reason'])
                                 + '; reused=' + str(reuse['hit']) + '; shadow match=' + str(reuse['shadowMatch']) + '\n')


if __name__ == '__main__':
    try:
        sys.exit(run_checks())
    except ValueError as error:
        print(f'::error::{error}', file=sys.stderr)
        sys.exit(2)
