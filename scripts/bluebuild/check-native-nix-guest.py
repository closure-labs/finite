#!/usr/bin/env python3
"""Bind the running guest client and actual daemon ELF to image metadata.

Without arguments the image must carry the patched native runtime and its
manifest. With --retired (sources/determinate-nix.json nativeBackport is null)
the image must carry neither, and the same live-daemon binding is applied to
the installer-provided Nix selected by the default profile.
"""
import hashlib
import json
import re
from pathlib import Path
import subprocess
import sys

assert sys.argv[1:] in ([], ['--retired']), 'usage: check-native-nix-guest.py [--retired]'
retired = sys.argv[1:] == ['--retired']
manifest_path = Path('/usr/lib/finite/nix-runtime/runtime.json')
profile = Path('/nix/var/nix/profiles/default/bin/nix')
digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
if retired:
    # A leftover runtime would mean the payload and the source pin disagree.
    assert not manifest_path.parent.exists(), 'Retired native backport still ships a runtime'
    binary = profile.resolve()
    assert binary.parent.parent.parent == Path('/nix/store') and binary.parent.name == 'bin' and \
        re.fullmatch(r'[a-z0-9]{32}-determinate-nix-[^/]+', binary.parent.parent.name), \
        'Default profile does not select an installer-provided Determinate Nix'
    library = None
    manifest = {'binarySha256': digest(binary), 'librarySha256': None,
                'sourceRevision': None, 'patchedSourceSha256': None}
else:
    manifest = json.loads(manifest_path.read_text())
    runtime, library = Path(manifest['runtime']), Path(manifest['library'])
    binary = runtime/'bin/nix'
    assert digest(binary) == manifest['binarySha256']
    assert digest(library) == manifest['librarySha256']
for path in (binary, library):
    if path is None:
        continue
    expected = subprocess.check_output(['matchpathcon', '-n', str(path)], text=True).strip().split(':')[2]
    actual = subprocess.check_output(['stat', '-c', '%C', str(path)], text=True).strip().split(':')[2]
    assert actual == expected and actual not in ('default_t', 'unlabeled_t'), 'Native runtime SELinux label mismatch'
assert profile.resolve() == binary
subprocess.run([str(binary), '--extra-experimental-features', 'nix-command', '--store', 'daemon',
                'store', 'ping'], check=True, capture_output=True, timeout=30)
group = subprocess.check_output(['systemctl', 'show', '--property=ControlGroup', '--value',
                                 'nix-daemon.service'], text=True).strip()
assert group.startswith('/system.slice/') and '..' not in group
pids = (Path('/sys/fs/cgroup')/group.lstrip('/')/'cgroup.procs').read_text().split()
matched = []
for pid in pids:
    assert pid.isdecimal()
    try:
        process = Path('/proc')/pid
        executable = process/'exe'
        if executable.resolve() != binary:
            continue
        if library is not None and str(library) not in (process/'maps').read_text():
            # An exiting worker can leave an empty maps entry after losing its executable.
            if executable.resolve(strict=True) != binary:
                continue
            raise AssertionError(f'Live Nix daemon PID {pid} did not map the pinned library: {library}')
        assert digest(executable) == manifest['binarySha256']
        matched.append(pid)
    except (FileNotFoundError, ProcessLookupError):
        # A cgroup member can exit while its procfs files are being inspected.
        continue
assert matched, 'No running fixed Nix daemon found in its service cgroup'
journal = subprocess.check_output(['journalctl', '-b', '-u', 'finite-nix-runtime.service',
                                    '--output=cat', '--no-pager'], text=True)
prior = [line.removeprefix('Prior native Nix: ') for line in journal.splitlines()
         if line.startswith('Prior native Nix: ')]
kept = [line for line in journal.splitlines()
        if line == 'No image-pinned native Nix runtime: keeping the installer-provided Nix.']
marker = Path('/var/home/nix/finite-predecessor-fixture')
if retired:
    # The service must have run and must not have selected any runtime; the
    # profile keeps whatever the installer or the predecessor state provided.
    assert len(kept) == 1 and not prior
    prior = [str(binary)]
    if marker.exists():
        assert re.fullmatch(r'sha256:[0-9a-f]{64}\n?', marker.read_text())
else:
    assert len(prior) == 1 and not kept
    if marker.exists():
        assert re.fullmatch(r'sha256:[0-9a-f]{64}\n?', marker.read_text())
        # On the first boot this fixture must replace the real predecessor client.
        # Subsequent boots must select the same fixed runtime without reinstalling.
        if not Path('/var/lib/finite-vm/native-nix-verified').exists():
            assert prior[0] != str(binary)
        else:
            assert prior[0] == str(binary)
Path('/var/lib/finite-vm/native-nix-verified').touch()
print(json.dumps({'schema': 1, 'status': 'pass', 'client': str(binary),
    'nativeBackport': 'retired' if retired else 'pinned',
    'binarySha256': manifest['binarySha256'], 'librarySha256': manifest['librarySha256'],
    'runningDaemonMatched': True, 'predecessorStatePresent': marker.exists(),
    'selinuxTypesMatched': True,
    'priorClient': prior[0], 'sourceRevision': manifest['sourceRevision'],
    'patchedSourceSha256': manifest['patchedSourceSha256']}))
