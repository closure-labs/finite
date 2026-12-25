"""Prepare one verified retirement, or observe only. Never commit, push or open PRs."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import github_api  # noqa: E402

# Read-only GitHub metadata is the only authenticated operation. Do not pass
# credentials or workflow command files to any candidate under test.
TOKEN = os.environ.pop('GH_TOKEN', '') or os.environ.get('GITHUB_TOKEN', '')
for name in ('GITHUB_TOKEN', 'GITHUB_ENV', 'GITHUB_OUTPUT', 'GITHUB_PATH',
             'GITHUB_STATE', 'FINITE_SOURCE_ROOT', 'FINITE_RETIRE_NATIVE_BACKPORT'):
    os.environ.pop(name, None)
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'


def read(endpoint):
    return github_api.get_json(endpoint, environment={**os.environ, 'GH_TOKEN': TOKEN})


def run(*args, data=None, env=None, timeout=900):
    return subprocess.run(args, input=data, text=True, stdout=subprocess.PIPE, check=True,
                          timeout=timeout, env=env).stdout.strip()


def load(file):
    return json.loads(Path(file).read_text())


def replace(file, old, new):
    path = Path(file)
    text = path.read_text()
    if text.count(old) != 1:
        raise ValueError(f'Unexpected contents of {file}')
    path.write_text(text.replace(old, new))


def section(file, start, end, replacement):
    text = Path(file).read_text()
    first = text.index(start)
    replace(file, text[first:text.index(end, first)], replacement)


def observe():
    # Keep the legacy report even if the unrelated Dakota API is down.
    dakota = subprocess.run([sys.executable, 'scripts/ci/dakota-uki-watch.py'])
    if os.environ.get('WATCH_WEEKLY') == '1':
        watcher = runpy.run_path('scripts/ci/native-backport-watch.py')
        report = watcher['watch'](load('sources/determinate-nix.json'), get_json=read)
        print(json.dumps(report, indent=2))
        if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(summary, 'a') as stream:
                print(report['summary'], file=stream)
    dakota.check_returncode()


def prepare(identifier, recipe):
    # Export only the tracked tree. In particular a failed probe or lock
    # update must leave the worker with no publishable partial change.
    if run('git', 'status', '--porcelain', '--untracked-files=no'):
        raise ValueError('Expected a clean checkout')
    with tempfile.TemporaryDirectory() as directory:
        run('git', 'checkout-index', '--all', '--prefix', directory + '/')
        with contextlib.chdir(directory):
            files = recipe(identifier)
            if not files:
                print('No eligible change:', identifier)
                return
            for file in files:
                if not Path(file).is_file() or Path(file).is_symlink() or not (ROOT / file).is_file():
                    raise ValueError('Unexpected candidate path: ' + file)
            for file in files:
                shutil.copyfile(file, ROOT / file)
    print('Verified candidate:', identifier, *files)


def main():
    if Path.cwd() != ROOT:
        raise ValueError('Run from the Finite repository root')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('id', choices=('observe', 'finite-nix-community', 'finite-nix-determinate',
                                      'finite-nix-legacy', 'finite-camera', 'finite-tpm'))
    identifier = parser.parse_args().id
    if identifier == 'observe':
        observe()
        return
    # Helpers share this module's environment and file guards.
    sys.modules['prepare'] = sys.modules[__name__]
    if identifier.startswith('finite-nix-'):
        from nix_retirement import candidate
    else:
        from hardware import candidate
    os.environ.pop('GITHUB_STEP_SUMMARY', None)
    prepare(identifier, candidate)


if __name__ == '__main__':
    main()
