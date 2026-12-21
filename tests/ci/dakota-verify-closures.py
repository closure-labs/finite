"""Check the original GNOME guest archives as one offline qualification."""
from argparse import Namespace
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_verify_closures as verifier
import impact


FIXTURE = runpy.run_path(str(ROOT / 'tests/ci/dakota-release-candidate.py'))
ORIGIN = FIXTURE['ORIGIN']
GENERATION = '/nix/store/' + 'a' * 32 + '-home-manager-generation'
LIBRARY = '/nix/store/' + 'b' * 32 + '-lib-1.0'
OTHER = '/nix/store/' + 'c' * 32 + '-tool'
encode = FIXTURE['encoded']


class GuestEvidence(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pins, _, package = FIXTURE['fixture']()
        self.args = Namespace(directory=self.directory, artifacts=self.directory / 'metadata.json', run=ORIGIN.run,
                              revision=ORIGIN.revision, attempt=1, foundation=pins['foundation.json']['rev'])
        self.files = {'qualification': package, 'preparation': {k: v for k, v in package.items() if k != verifier.FINAL}}
        self.combined = json.loads(package[verifier.FINAL])
        for provider, info in self.combined['providers'].items():
            raw = encode(info['stock'])
            home = dict(schema=1, scope='installed-vm-home-manager-generation', authorizesPublication=False,
                        runId=str(ORIGIN.run), runAttempt='1', sourceRevision=ORIGIN.revision, provider=provider,
                        isoSha256=self.combined['isoSha256'], bootID=info['stock']['result']['desktop']['bootID'],
                        stockQualificationSha256=hashlib.sha256(raw).hexdigest(),
                        generation=GENERATION, pathCount=2, paths=[GENERATION, LIBRARY])
            self.files['stock-' + provider] = {verifier.STOCK: raw}
            self.files['home-closure-' + provider] = {verifier.HOME: encode(home)}
        self.community = self.files['home-closure-community']
        self.home = json.loads(self.community[verifier.HOME])
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('Unexpected subprocess')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('Unexpected network access')))

    def pack(self):
        rows = []
        for key, files in self.files.items():
            name = f'finite-gnome-{key}-{self.args.run}-{self.args.attempt}'
            raw = FIXTURE['zip_bytes'](files)
            (self.directory / (name + '.zip')).write_bytes(raw)
            run = dict(id=self.args.run, head_sha=self.args.revision, head_branch=ORIGIN.branch,
                       repository_id=verifier.REPOSITORY_ID, head_repository_id=verifier.REPOSITORY_ID)
            rows.append(dict(name=name, workflow_run=run, size_in_bytes=len(raw), id=len(rows) + 1,
                             digest='sha256:' + hashlib.sha256(raw).hexdigest()))
        return rows

    def verify(self, rows=None):
        self.args.artifacts.write_bytes(encode(self.pack() if rows is None else rows))
        return verifier.verify(self.args)

    def test_same_or_different_closures_are_observations_only(self):
        result = self.verify()
        self.assertIs(result['authorizesPublication'], False)
        self.assertEqual(result['commonPaths'], [GENERATION, LIBRARY])
        self.assertEqual(result['providers']['community']['onlyPaths'], [])
        self.community[verifier.HOME] = encode(dict(self.home, paths=[GENERATION, OTHER]))
        changed = self.verify()
        self.assertEqual(changed['commonPathCount'], 1)
        self.assertEqual(changed['providers']['community']['onlyPaths'], [OTHER])
        self.assertEqual(changed['providers']['determinate']['onlyPaths'], [LIBRARY])

    def test_metadata_and_exact_zip_bytes(self):
        rows = self.pack()
        for field, value in [('digest', 'sha256:' + 'e' * 64), ('size_in_bytes', 100), ('id', rows[1]['id']),
                             ('name', rows[1]['name']), ('name', '../../unexpected')]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.verify([{**rows[0], field: value}, *rows[1:]])
        for field, value in [('id', 777), ('head_sha', 'f' * 40), ('head_repository_id', 7)]:
            changed = deepcopy(rows)
            changed[-1]['workflow_run'][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.verify(changed)
        with self.assertRaises(ValueError):
            self.verify(rows[1:])
        self.community['unexpected.json'] = b'{}'
        with self.assertRaises(ValueError):
            self.verify()

    def test_wrong_attempt_or_pin_or_preparation(self):
        with patch.object(self.args, 'attempt', 2), self.assertRaisesRegex(ValueError, 'single-attempt'):
            self.verify()
        with patch.object(self.args, 'foundation', 'd' * 40), self.assertRaisesRegex(ValueError, 'Foundation'):
            self.verify()
        self.files['preparation']['inputs.json'] += b' '
        with self.assertRaisesRegex(ValueError, 'differs from preparation'):
            self.verify()

    def test_rehashed_package_requires_exact_stock_and_uki(self):
        for target, key, value in [('stock', 'kitSha256', '0' * 64), ('uki', 'signedNar', False)]:
            changed = deepcopy(self.combined)
            changed['providers']['community'][target][key] = value
            self.files['qualification'][verifier.FINAL] = encode(changed)
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.verify()
        self.files['qualification'][verifier.FINAL] = encode(self.combined)
        raw = self.files['stock-community'][verifier.STOCK]
        self.files['stock-community'][verifier.STOCK] = raw + b' '
        with self.assertRaisesRegex(ValueError, 'Home Manager evidence'):
            self.verify()
        self.files['stock-community'][verifier.STOCK] = self.files['stock-determinate'][verifier.STOCK]
        with self.assertRaisesRegex(ValueError, 'Stock receipt'):
            self.verify()

    def test_home_fields_and_store_paths(self):
        for key, value in [('authorizesPublication', 0), ('scope', 'whole-system'), ('schema', True),
                           ('provider', 'determinate'), ('sourceRevision', '9' * 40), ('runAttempt', '2'),
                           ('runId', '900'), ('isoSha256', '0' * 64), ('bootID', 'wrong'),
                           ('stockQualificationSha256', '0' * 64), ('unexpected', 'extra'), ('pathCount', 2.0),
                           ('generation', LIBRARY), ('generation', GENERATION.replace('a' * 32, 'c' * 32)),
                           ('paths', [GENERATION, GENERATION]), ('paths', [LIBRARY, GENERATION]),
                           ('paths', [GENERATION, LIBRARY + '/bin']), ('paths', [GENERATION, OTHER, LIBRARY]),
                           ('paths', [GENERATION, LIBRARY.replace('b' * 32, 'e' * 32)])]:
            self.community[verifier.HOME] = encode({**self.home, key: value})
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.verify()

    def test_offline_check_does_not_request_images_or_change_producer_inputs(self):
        path = 'scripts/ci/dakota_verify_closures.py'
        self.assertEqual(impact.product_plan([path]), {'checks': True, 'nix': False, 'profiles': []})
        self.assertNotIn(path, verifier.candidate.INPUTS)
        self.assertFalse(path.startswith(verifier.candidate.INPUT_ROOTS))
        self.assertIn('python3 tests/ci/dakota-verify-closures.py', (ROOT / 'lib/bluebuild-checks.nix').read_text())


if __name__ == '__main__':
    unittest.main()
