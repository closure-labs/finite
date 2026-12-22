#!/usr/bin/env python3
"""Check repository text and local Markdown targets using Git and Python."""
import argparse
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

LINK = re.compile(rb'\[[^\[\]\n]+\]\(((?!https?://|mailto:|#)[^)#\n]+)(?:#[^)\n]+)?\)')


def files():
    # Include generated edits before the updater stages them. Keep ignored
    # build output out of the scan, but always include tracked files.
    output = subprocess.check_output(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard',
                                      '--', '.', ':(exclude).jj/**'])
    if not output.endswith(b'\0'):
        raise ValueError('Empty or invalid Git file list')
    for name in output[:-1].split(b'\0'):
        path = Path(os.fsdecode(name))
        # The index still lists tracked files removed before staging. Ignore
        # those like staged deletions, while surfacing other filesystem errors.
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISREG(mode):
            yield path


def problems(path, links):
    markdown = links and path.suffix == '.md'
    with path.open('rb') as stream:
        # Use Git's default binary heuristic. Treat Markdown as text even
        # when a stray NUL would otherwise conceal a broken local link.
        if b'\0' in stream.read(8000) and path.suffix != '.md':
            return
        stream.seek(0)
        for number, line in enumerate(stream, 1):
            if b'\r' in line:
                yield number, 'carriage return'
            if not line.endswith(b'\n'):
                yield number, 'missing final newline'
            if line.rstrip(b'\r\n').endswith((b' ', b'\t')):
                yield number, 'trailing whitespace'
            if markdown and b'](' in line:
                for match in LINK.finditer(line):
                    target = path.parent / os.fsdecode(match[1])
                    if not target.resolve().is_relative_to(Path.cwd()) or not target.exists():
                        yield number, 'missing local link target or target outside checkout'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--text-only', action='store_true', help='skip Markdown links on generated updates')
    args = parser.parse_args()
    failed = False
    try:
        for path in files():
            for line, message in problems(path, not args.text_only):
                print(f'{str(path)!r}:{line}: {message}', file=sys.stderr)
                failed = True
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f'Repository check failed: {error}', file=sys.stderr)
        return 1
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
