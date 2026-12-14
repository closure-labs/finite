#!/usr/bin/env python3
"""Behaviour proof for the completed-download HTTP 416 fix, against any Nix binary.

A local server delivers a whole payload as a chunked 200 response with
`Accept-Ranges: bytes`, then closes the connection without the terminating
zero-length chunk. The client has every byte but must treat the transfer as
interrupted, so it resumes at the completed length. The server answers that
range request with 416 and `Content-Range: bytes */<payload length>`.

A Nix with the fix (NixOS/nix#16722, DeterminateSystems/nix-src#750, and
patches/nix/completed-resume-416.patch) finishes the download; a Nix without
it fails. The scenario follows the description of the reproducer in the
upstream pull request; no upstream code is used.

It needs only an installed `nix-prefetch-url`: nothing is built, and the
download goes to a throwaway store below a temporary directory, so neither the
daemon nor the real store is involved.

Exit status: 0 the download succeeded with the right bytes (fix present);
1 the fixture URL failed with the expected HTTP 416 (fix absent);
2 the result was inconclusive.
"""
import argparse
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading

PAYLOAD_BYTES = 256 * 1024
CHUNK_BYTES = 16 * 1024


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        payload = self.server.payload
        requested = self.headers.get('Range')
        self.server.ranges.append(requested)
        if self.path != self.server.path:
            self.send_error(404)
            return
        if requested is None:
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            for start in range(0, len(payload), CHUNK_BYTES):
                chunk = payload[start:start + CHUNK_BYTES]
                self.wfile.write(b'%x\r\n%s\r\n' % (len(chunk), chunk))
            self.wfile.flush()
            # Every payload byte is on the wire. Omitting the terminating
            # zero-length chunk and closing makes the transfer incomplete.
            self.close_connection = True
            return
        match = re.fullmatch(r'bytes=([0-9]{1,20})-', requested)
        offset = int(match[1]) if match else len(payload)
        if offset < len(payload):
            # Not the scenario under test, but stay a correct server.
            rest = payload[offset:]
            self.send_response(206)
            self.send_header('Content-Range', f'bytes {offset:d}-{len(payload) - 1}/{len(payload)}')
            self.send_header('Content-Length', str(len(rest)))
            self.end_headers()
            self.wfile.write(rest)
            return
        self.send_response(416)
        for value in self.server.unsatisfied_ranges:
            self.send_header('Content-Range', value)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, *_arguments):
        pass


class Server:
    """Context manager around the fixture; `ranges` records each Range header."""

    def __init__(self, payload, path='/completed-resume-416.bin', *, unsatisfied_ranges=None):
        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.payload, self.httpd.path, self.httpd.ranges = payload, path, []
        # An empty sequence intentionally omits Content-Range from the 416.
        self.httpd.unsatisfied_ranges = ((f'bytes */{len(payload)}',) if unsatisfied_ranges is None
                                         else unsatisfied_ranges)
        self.url = f'http://127.0.0.1:{self.httpd.server_port}{path}'
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def ranges(self):
        return list(self.httpd.ranges)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exception):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()


def verdict(returncode, delivered, ranges, length, *, stderr, url):
    """Classify one run. Only the exact designed exchange proves anything."""
    if ranges != [None, f'bytes={length}-']:
        return 'inconclusive'
    if returncode == 0 and delivered:
        return 'pass'
    last_line = stderr.rstrip().rsplit('\n', 1)[-1].strip()
    failure = f"download '{url}': HTTP error 416"
    if (returncode == 1 and not delivered
            and last_line in (f'error: unable to {failure}', f'error: failed to {failure}')):
        return 'fail'
    return 'inconclusive'


def reproduce(prefetch, timeout=120, *, unsatisfied_ranges=None):
    prefetch = Path(prefetch)
    if not prefetch.is_file() or not os.access(prefetch, os.X_OK):
        raise ValueError(f'Not an executable nix-prefetch-url: {prefetch}')
    payload = secrets.token_bytes(PAYLOAD_BYTES)
    expected = hashlib.sha256(payload).hexdigest()
    with tempfile.TemporaryDirectory(prefix='finite-resume-416-') as directory, \
            Server(payload, unsatisfied_ranges=unsatisfied_ranges) as server:
        root = Path(directory)
        environment = {
            'PATH': os.environ.get('PATH', ''), 'HOME': str(root / 'home'),
            'XDG_CACHE_HOME': str(root / 'cache'), 'XDG_CONFIG_HOME': str(root / 'config'),
            'XDG_STATE_HOME': str(root / 'state'), 'NIX_CONF_DIR': str(root / 'etc'),
            # A private chroot store: no daemon, no trust settings, nothing kept.
            'NIX_REMOTE': 'local?root=' + str(root / 'store-root'),
            # No real substituter or network access is involved in the fixture.
            'NIX_CONFIG': '\n'.join(('substituters =', 'http2 = false', 'download-attempts = 3',
                                     'filetransfer-retry-delay = 1',
                                     'filetransfer-retry-jitter = false', '')),
        }
        if os.environ.get('FINITE_DAKOTA_NO_KVM') == '1':
            environment['FINITE_DAKOTA_NO_KVM'] = '1'
        for name in ('home', 'etc'):
            (root / name).mkdir()
        version = subprocess.run([str(prefetch), '--version'], capture_output=True, text=True,
                                 env=environment, timeout=30).stdout.strip()
        try:
            result = subprocess.run([str(prefetch), '--type', 'sha256', '--print-path', server.url],
                                    capture_output=True, text=True, env=environment, timeout=timeout)
            returncode, stdout, stderr = result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired as error:
            returncode, stdout, stderr = 124, '', f'timed out after {error.timeout}s'
        delivered = False
        lines = stdout.split()
        if returncode == 0 and len(lines) == 2 and re.fullmatch(r'/nix/store/[a-z0-9]{32}-[^/]+', lines[1]):
            stored = root / 'store-root' / lines[1].lstrip('/')
            delivered = stored.is_file() and hashlib.sha256(stored.read_bytes()).hexdigest() == expected
        ranges = server.ranges
        # Store paths in the chroot store are read-only; allow the cleanup.
        subprocess.run(['chmod', '-R', 'u+w', str(root)], check=False, timeout=60)
    return {
        'schema': 1,
        'status': verdict(returncode, delivered, ranges, len(payload), stderr=stderr, url=server.url),
        'binary': str(prefetch.resolve()),
        'version': version,
        'payloadBytes': len(payload),
        'payloadSha256': expected,
        'ranges': ranges,
        'exitStatus': returncode,
        'delivered': delivered,
        'stderr': stderr.strip().splitlines()[-5:],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('nix', nargs='?', help='nix-prefetch-url, or a directory containing it '
                        '(default: the one on PATH)')
    args = parser.parse_args()
    target = args.nix or shutil.which('nix-prefetch-url')
    if target is None:
        parser.error('nix-prefetch-url was not found on PATH')
    if Path(target).is_dir():
        target = Path(target) / 'nix-prefetch-url'
    try:
        receipt = reproduce(target)
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(receipt, indent=2))
    return {'pass': 0, 'fail': 1}.get(receipt['status'], 2)


if __name__ == '__main__':
    sys.exit(main())
