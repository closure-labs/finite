#!/usr/bin/env python3
"""Resolve one stable Determinate release for both the runtime and its companion."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import struct
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


ARCH = 'x86_64-linux'
API = 'https://api.github.com/repos/DeterminateSystems'
WEB = 'https://github.com/DeterminateSystems'
TAG = re.compile(r'v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}')
COMPANION = 'https://install.determinate.systems/determinate-nixd/tag'
BUCKET = 'https://determinate-nixd20240726165546707700000001.s3.dualstack.us-east-2.amazonaws.com'


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Only the lock-verified companion may move, once, to its exact object.
        tag = req.full_url.removeprefix(COMPANION + '/').partition('/')[0]
        if (code != 307 or not TAG.fullmatch(tag) or req.full_url != f'{COMPANION}/{tag}/{ARCH}'
                or newurl != f'{BUCKET}/{tag}/determinate-nixd-{ARCH}'):
            raise ValueError('Unexpected redirect when fetching Determinate release data')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, limit):
    request = Request(url, headers={'User-Agent': 'finite-determinate-stable', 'Cache-Control': 'no-cache'})
    for attempt in range(3):
        try:
            with build_opener(ReleaseRedirect()).open(request, timeout=60) as response:
                data = response.read(limit + 1)
                if response.status != 200 or not 0 < len(data) <= limit:
                    raise ValueError('Unexpected response for ' + url)
                return data
        except (URLError, TimeoutError) as exc:
            if attempt == 2 or (isinstance(exc, HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504)):
                raise
            time.sleep(2 ** attempt)


def metadata(url):
    value = json.loads(download(url, 8 * 1024 * 1024))
    if not isinstance(value, dict):
        raise ValueError('Expected a JSON object for ' + url)
    return value


def release(repo, endpoint, expected=None):
    record = metadata(f'{API}/{repo}/releases/{endpoint}')
    tag = record.get('tag_name')
    if (not isinstance(tag, str) or not TAG.fullmatch(tag) or (expected and tag != expected)
            or record.get('draft') is not False or record.get('prerelease') is not False
            or record.get('html_url') != f'{WEB}/{repo}/releases/tag/{tag}'):
        raise ValueError(f'Invalid stable {repo} release')
    return tag


def latest():
    """Check for a new version without downloading a companion or resolving its source."""
    return release('determinate', 'latest')[1:]


def tag_revision(repo, tag):
    # target_commitish can name a moving branch. Read the lock at the actual tag commit.
    commit = metadata(f'{API}/{repo}/commits/{tag}')
    revision = commit.get('sha')
    if (not isinstance(revision, str) or not re.fullmatch('[0-9a-f]{40}', revision)
            or commit.get('html_url') != f'{WEB}/{repo}/commit/{revision}'):
        raise ValueError(f'Invalid {repo} release commit')
    return revision


def file_nar_hash(data):
    """Nix serializes a file input as one non-executable regular node."""
    digest = hashlib.sha256()
    for field in (b'nix-archive-1', b'(', b'type', b'regular', b'contents', data, b')'):
        digest.update(struct.pack('<Q', len(field)))
        digest.update(field)
        digest.update(b'\0' * (-len(field) % 8))
    return 'sha256-' + base64.b64encode(digest.digest()).decode('ascii')


def resolve(directory):
    version = latest()
    tag = 'v' + version
    commit = tag_revision('determinate', tag)
    release('nix-src', f'tags/{tag}', tag)
    revision = tag_revision('nix-src', tag)
    lock = metadata(f'https://raw.githubusercontent.com/DeterminateSystems/determinate/{commit}/flake.lock')
    nodes = lock['nodes']
    inputs = nodes[lock['root']]['inputs']
    source = nodes[inputs['nix']]['locked']
    companion = nodes[inputs[f'determinate-nixd-{ARCH}']]['locked']
    source_url = f'https://api.flakehub.com/f/pinned/DeterminateSystems/nix-src/{version}/'
    source_hash = source['narHash']
    if (source['type'] != 'tarball' or source['rev'] != revision
            or not re.fullmatch(re.escape(source_url) + r'[0-9a-f-]+/source\.tar\.gz', source['url'])
            or not re.fullmatch(r'sha256-[A-Za-z0-9+/]{43}=', source_hash)):
        raise ValueError('Determinate flake does not match the released Nix source')
    url = f'{COMPANION}/{tag}/{ARCH}'
    if companion['type'] != 'file' or companion['url'] != url:
        raise ValueError('Unexpected Determinate companion release URL')
    binary = download(url, 128 * 1024 * 1024)
    if file_nar_hash(binary) != companion['narHash']:
        raise ValueError('Determinate companion NAR hash differs from the release lock')
    receipt = {
        'schema': 1, 'architecture': ARCH, 'version': version,
        'nativeBackport': {'revision': revision, 'sourceNarHash': source_hash},
        'determinateNixd': {'url': url, 'version': version, 'sha256': hashlib.sha256(binary).hexdigest()},
    }
    # Never replace a previously resolved release during the same build.
    target = directory / 'determinate-nixd'
    with target.open('xb') as output:
        output.write(binary)
    target.chmod(0o555)
    with (directory / 'stable.json').open('x', encoding='utf-8') as output:
        json.dump(receipt, output, indent=2)
        output.write('\n')
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    try:
        resolve(parser.parse_args().directory)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f'Determinate stable resolution failed: {error}\n')
