#!/usr/bin/env python3
"""Stop a hosted native qualification command when host memory pressure is too high."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def free_bytes(directory):
    try:
        stats = os.statvfs(directory)
        return stats.f_bavail * stats.f_frsize
    except OSError:
        return None


def report(start, memory, baseline, lowest):
    fields = [f'elapsed_s={time.monotonic() - start:.2f}']
    if memory is not None:
        fields.append(f'min_available_mib={memory // 1024}')
    if baseline is not None and lowest is not None:
        fields.append(f'peak_scratch_growth_mib={(baseline - lowest) // 1024**2}')
        fields.append(f'min_free_mib={lowest // 1024**2}')
    line = 'Finite runner ' + ' '.join(fields)
    print(line, flush=True)
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        try:
            with open(summary, 'a') as stream:
                print(f'- {line}', file=stream)
        except OSError:
            pass  # Optional diagnostics must not change the qualification verdict.


def main(command):
    start = time.monotonic()
    scratch = os.environ.get('RUNNER_TEMP', '/tmp')
    # Sample the whole scratch filesystem without walking the unpacked roots.
    baseline = lowest = free_bytes(scratch)
    memory = None
    with subprocess.Popen(['nice', '-n', '19', *command], start_new_session=True) as process:
        try:
            while process.poll() is None:
                available = next(int(line.split()[1]) for line in Path('/proc/meminfo').read_text().splitlines()
                                 if line.startswith('MemAvailable:'))
                memory = available if memory is None else min(memory, available)
                free = free_bytes(scratch)
                if lowest is not None and free is not None:
                    lowest = min(lowest, free)
                if available < 3 * 1024**2:
                    print('Stopping native qualification because host memory fell below 3 GiB', file=sys.stderr)
                    return 1
                try:
                    return process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    continue
            return process.returncode
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
            report(start, memory, baseline, lowest)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
