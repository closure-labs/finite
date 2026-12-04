#!/usr/bin/env python3
"""Verify the emSign blocklist and the extracted Fedora TLS trust bundle."""
import hashlib
from pathlib import Path
import re
import ssl
import sys


# DER SHA-256 fingerprints from certifi/python-certifi@5cb238caeeb6c30ec1a7309ad3e16a5aa7b10ce8.
BLOCKLIST = {
    'root-ca-g1': '40f6af0346a99aa1cd1d555a4e9cce62c7f9634603ee406615833dc8c8d00367',
    'ecc-root-ca-g3': '86a1ecba089c4a8d3bbe2734c612ba341d813e043cf9e8a862cd5c57a36bbe6b',
    'root-ca-c1': '125609aa301da0a249b97a8239cb6a34216f44dcac9f3954b14292f2e8c8608f',
    'ecc-root-ca-c3': 'bc4d809b15189d78db3e1d8cf4f9726a795da1643ca5f1358e1ddb0edc0d7eb3',
}
PEM = re.compile(r'-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----')


def fingerprints(path):
    return {hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert)).hexdigest() for cert in PEM.findall(path.read_text())}


def verify(blocklist, bundle):
    for name, expected in BLOCKLIST.items():
        path = blocklist / f'finite-emsign-{name}.pem'
        if fingerprints(path) != {expected}:
            raise ValueError(f'emSign blocklist certificate differs from upstream: {path.name}')
    trusted = fingerprints(bundle)
    if not trusted:
        raise ValueError(f'Extracted TLS trust bundle has no certificates: {bundle}')
    remaining = [name for name, expected in BLOCKLIST.items() if expected in trusted]
    if remaining:
        raise ValueError('Extracted TLS trust bundle still trusts emSign ' + ', '.join(remaining))


if __name__ == '__main__':
    try:
        verify(Path('/usr/share/pki/ca-trust-source/blocklist'),
               Path('/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem'))
    except (OSError, ValueError) as error:
        sys.exit(str(error))
