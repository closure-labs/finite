#!/usr/bin/env python3
"""Exercise the serial scanner with an offline Grype process and a stale cache."""
from contextlib import redirect_stderr
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCANNER = Path(__file__).resolve().parents[2] / 'scripts/bluebuild/security-scan.py'
SPEC = importlib.util.spec_from_file_location('serial_scanner', SCANNER)
scanner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scanner)
IMAGE = 'ghcr.io/closure-labs/finite@sha256:' + 'a' * 64
REVISION = 'b' * 40

# Run an actual subprocess so that the environment, argument order and
# redirected evidence can be checked independently of the Python launcher.
GRYPE = r'''
import json, os, sys
from pathlib import Path
root = Path(__file__).parent
snapshot = Path(os.environ['GRYPE_DB_CACHE_DIR']) / 'snapshot'
args = sys.argv[1:]
with (root / 'events').open('a') as stream:
    stream.write(json.dumps(args) + '\n')
assert json.loads((root / 'scan/coverage.json').read_text())['effective'] == 'fedora:44'
if args == ['db', 'update']:
    assert snapshot.read_text() == 'stale'
    if os.environ.get('FAIL') == 'update':
        sys.exit(17)
    snapshot.write_text('refreshed')
else:
    assert snapshot.read_text() == 'refreshed'
    assert os.environ['GRYPE_DB_AUTO_UPDATE'] == 'false'
    coverage = args[:2] == ['db', 'search']
    if os.environ.get('FAIL') == ('coverage' if coverage else 'scan'):
        sys.exit(18)
    print('[]' if coverage else '{"matches":[]}')
'''


class SerialScan(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.output = self.root / 'scan'
        self.source = self.root / 'inventory'
        self.source.mkdir()
        (self.source / 'inventory-origin.json').write_text(json.dumps({
            'schema': 1, 'status': 'authenticated-inventory-only', 'image': IMAGE,
            'newScanRequired': True, 'validationRevision': REVISION}))
        (self.source / 'inventory-provenance.json').write_text('{}')
        (self.source / 'sbom.syft.json').write_text('{}')
        self.cache = self.root / 'cache'
        self.cache.mkdir()
        (self.cache / 'snapshot').write_text('stale')
        tool = self.root / 'grype'
        tool.write_text('#!' + sys.executable + '\n' + GRYPE)
        tool.chmod(0o755)
        self.enterContext(patch.dict(os.environ, {
            'PATH': str(self.root), 'GITHUB_SHA': REVISION,
            'GRYPE_DB_CACHE_DIR': str(self.cache), 'GRYPE_DB_AUTO_UPDATE': 'true'}, clear=True))
        self.enterContext(patch.object(sys, 'argv', [
            str(SCANNER), IMAGE, str(self.output), '--inventory-dir', str(self.source)]))
        self.enterContext(patch.object(scanner.inventory_module, 'verify',
                                       return_value={'files': ['sbom.syft.json']}))
        self.enterContext(patch.object(scanner.policy_module, 'load_policy',
                                       return_value={'mode': 'strict', 'coverageProbePackage': 'openssl'}))
        self.enterContext(patch.object(scanner.policy_module, 'read_manifests', return_value={}))
        self.enterContext(patch.object(scanner.policy_module, 'inventory', return_value={'effective': 'fedora:44'}))
        self.policy = self.enterContext(patch.object(scanner.subprocess, 'call', return_value=0))

    def invoke(self, expected):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as status:
            scanner.main()
        self.assertEqual(status.exception.code, expected)
        if expected == 2:
            self.policy.assert_not_called()
            result = json.loads((self.output / 'security-result.json').read_text())
            self.assertEqual((result['status'], result['image']), ('scanner-error', IMAGE))
        else:
            self.policy.assert_called_once_with([
                'python3', str(SCANNER.with_name('security-policy.py')), str(self.output), IMAGE])
        timings = json.loads((self.output / 'phase-timings.json').read_text())
        return [(p['phase'], p['success']) for p in timings['phases']]

    def test_one_refresh_then_frozen_coverage_and_findings(self):
        self.assertEqual(self.invoke(0), [
            ('database-update', True), ('database-coverage', True),
            ('vulnerability-scan', True), ('policy-evaluation', True)])
        self.assertEqual([json.loads(line) for line in (self.root / 'events').read_text().splitlines()], [
            ['db', 'update'],
            ['db', 'search', '--distro', 'fedora:44', '--ecosystem', 'rpm', '--pkg', 'openssl', '-o', 'json'],
            ['sbom:' + str(self.output / 'sbom.syft.json'), '--distro', 'fedora:44', '--show-suppressed', '-o', 'json']])
        self.assertEqual(json.loads((self.output / 'database-coverage.json').read_text()), [])
        self.assertEqual(json.loads((self.output / 'vulnerabilities.json').read_text()), {'matches': []})

    def test_untrusted_inventory_stops_before_refresh(self):
        os.environ['GITHUB_SHA'] = 'c' * 40
        self.assertEqual(self.invoke(2), [])
        self.assertFalse((self.root / 'events').exists())

    def test_failed_refresh_cannot_fall_back_to_stale_cache(self):
        os.environ['FAIL'] = 'update'
        self.assertEqual(self.invoke(2), [('database-update', False)])
        self.assertEqual((self.cache / 'snapshot').read_text(), 'stale')

    def test_refresh_timeout_is_fatal(self):
        with patch.object(scanner.subprocess, 'run', side_effect=subprocess.TimeoutExpired('grype', 1800)) as run:
            self.assertEqual(self.invoke(2), [('database-update', False)])
            run.assert_called_once_with(['grype', 'db', 'update'], check=True, timeout=1800)

    def test_failed_coverage_stops_before_findings(self):
        os.environ['FAIL'] = 'coverage'
        self.assertEqual(self.invoke(2), [('database-update', True), ('database-coverage', False)])
        self.assertFalse((self.output / 'vulnerabilities.json').exists())

    def test_failed_findings_do_not_reach_policy(self):
        os.environ['FAIL'] = 'scan'
        self.assertEqual(self.invoke(2), [
            ('database-update', True), ('database-coverage', True), ('vulnerability-scan', False)])

    def test_policy_block_is_preserved(self):
        self.policy.return_value = 1
        self.assertEqual(self.invoke(1)[-1], ('policy-evaluation', False))


if __name__ == '__main__':
    unittest.main()
