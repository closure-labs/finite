"""Check the original GNOME guest archives as one offline qualification."""
from argparse import Namespace
import base64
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


def entry(path, *references):
    digest = base64.b64encode(hashlib.sha256(path.encode()).digest()).decode()
    return dict(narHash='sha256-' + digest, narSize=240, references=list(references))


class GuestEvidence(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pins, _, package = FIXTURE['fixture']()
        # Verify historical closure receipts against their original pin,
        # even after the checkout starts producing Finite stock schema 6.
        (self.directory / 'sources').mkdir()
        (self.directory / 'sources/dakota.json').write_bytes(encode(pins['dakota.json']))
        self.enterContext(patch.object(verifier.candidate, 'ROOT', self.directory))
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
            name = f'finite-{key}-{self.args.run}-{self.args.attempt}'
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

    def test_historical_downloads_require_a_single_naming_contract(self):
        rows = self.pack()
        for row in rows:
            name = row['name']
            row['name'] = name.replace('finite-', 'finite-gnome-', 1)
            (self.directory / (name + '.zip')).rename(self.directory / (row['name'] + '.zip'))
        self.verify(rows)
        rows[-1]['name'] = rows[-1]['name'].replace('finite-gnome-', 'finite-', 1)
        with self.assertRaises(ValueError):
            self.verify(rows)

    def add_store(self, provider, store):
        files = self.files['home-closure-' + provider]
        home = json.loads(files[verifier.HOME])
        files[verifier.HOME] = encode(dict(home, schema=2, paths=sorted(store), pathCount=len(store), store=store))

    def update_desktop(self, provider, schema, policy):
        stock = self.combined['providers'][provider]['stock']
        stock['result']['schema'] = schema
        stock['result']['desktop']['foundation']['apparmor'] = policy
        self.files['qualification'][verifier.FINAL] = encode(self.combined)
        raw = encode(stock)
        self.files['stock-' + provider][verifier.STOCK] = raw
        files = self.files['home-closure-' + provider]
        home = json.loads(files[verifier.HOME])
        files[verifier.HOME] = encode(dict(home, stockQualificationSha256=hashlib.sha256(raw).hexdigest()))

    def test_desktop_evidence_reports_only_the_probes_in_each_stock_schema(self):
        basic = dict(enforcing=True, denials=0, nixpkgs=True, flatpak=True, homebrew=True)
        for provider in ('community', 'determinate'):
            self.add_store(provider, {GENERATION: entry(GENERATION, LIBRARY), LIBRARY: entry(LIBRARY)})
        for schema, expected in [(5, dict(basic, flatpakLaunch=True, homebrewInstall=True)), (4, basic)]:
            with self.subTest(schema=schema):
                if schema == 4:
                    for provider in ('community', 'determinate'):
                        self.update_desktop(provider, schema, expected)
                result = self.verify()
                self.assertEqual(result['schema'], 2)
                self.assertEqual(result['stockSchema'], schema)
                self.assertIs(result['authorizesPublication'], False)
                for provider in ('community', 'determinate'):
                    self.assertEqual(result['providers'][provider]['desktopAppArmor'], expected)

    def test_inconsistent_or_failed_desktop_probes_cannot_be_reported(self):
        policy = self.combined['providers']['community']['stock']['result']['desktop']['foundation']['apparmor']
        for field, value in [('enforcing', False), ('denials', 1), ('flatpakLaunch', False), ('homebrewInstall', 1)]:
            self.update_desktop('community', 5, {**policy, field: value})
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'AppArmor'):
                self.verify()
        self.update_desktop('community', 4, dict(enforcing=True, denials=0, nixpkgs=True, flatpak=True, homebrew=True))
        with self.assertRaisesRegex(ValueError, 'mixed stock'):
            self.verify()

    def test_same_or_different_closures_are_observations_only(self):
        result = self.verify()
        self.assertEqual(result['schema'], 1)
        self.assertNotIn('storeComparedPathCount', result)
        self.assertNotIn('storeMismatches', result)
        self.assertIs(result['authorizesPublication'], False)
        self.assertEqual(result['commonPaths'], [GENERATION, LIBRARY])
        self.assertEqual(result['providers']['community']['onlyPaths'], [])
        self.community[verifier.HOME] = encode(dict(self.home, paths=[GENERATION, OTHER]))
        changed = self.verify()
        self.assertEqual(changed['commonPathCount'], 1)
        self.assertEqual(changed['providers']['community']['onlyPaths'], [OTHER])
        self.assertEqual(changed['providers']['determinate']['onlyPaths'], [LIBRARY])

    def test_verified_store_comparison_reports_only_differences_on_shared_paths(self):
        store = {GENERATION: entry(GENERATION, LIBRARY), LIBRARY: entry(LIBRARY)}
        for provider in ('community', 'determinate'):
            self.add_store(provider, store)
        result = self.verify()
        self.assertEqual(result['schema'], 2)
        self.assertEqual(result['storeComparedPathCount'], 2)
        self.assertEqual(result['storeMismatches'], {})
        store[OTHER] = entry(OTHER)
        store[GENERATION]['references'].append(OTHER)
        store[LIBRARY].update(narHash=entry(OTHER)['narHash'], narSize=320)
        self.add_store('community', store)
        changed = self.verify()
        self.assertIs(changed['authorizesPublication'], False)
        self.assertEqual(changed['providers']['community']['onlyPaths'], [OTHER])
        self.assertEqual(changed['commonPaths'], [GENERATION, LIBRARY])
        self.assertEqual(changed['storeComparedPathCount'], 2)
        self.assertEqual(changed['storeMismatches'], {GENERATION: ['references'], LIBRARY: ['narHash', 'narSize']})

    def test_store_evidence_cannot_be_mixed_downgraded_or_detached_from_paths(self):
        store = {GENERATION: entry(GENERATION, LIBRARY), LIBRARY: entry(LIBRARY)}
        self.add_store('determinate', store)
        with self.assertRaisesRegex(ValueError, 'same schema'):
            self.verify()
        for changes in (dict(schema=2), dict(schema=1, store=store), dict(schema=2.0, store=store),
                        dict(schema=2, store=store, paths=[GENERATION, OTHER]),
                        dict(schema=2, store={**store, LIBRARY: entry(LIBRARY, OTHER)}),
                        dict(schema=2, store={**store, LIBRARY: dict(entry(LIBRARY), narSize=True)}),
                        dict(schema=2, store={**store, LIBRARY: dict(entry(LIBRARY), narHash='sha256-invalid')})):
            self.community[verifier.HOME] = encode({**self.home, **changes})
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.verify()

    def test_only_verified_store_inventories_have_the_larger_size_limit(self):
        size = 6 * 1024**2 + 1
        self.community[verifier.HOME] = self.community[verifier.HOME].ljust(size)
        with self.assertRaisesRegex(ValueError, 'schema size limit'):
            self.verify()
        for provider in ('community', 'determinate'):
            self.add_store(provider, {GENERATION: entry(GENERATION, LIBRARY), LIBRARY: entry(LIBRARY)})
        self.community[verifier.HOME] = self.community[verifier.HOME].ljust(size)
        self.assertEqual(self.verify()['storeComparedPathCount'], 2)
        self.assertEqual(verifier.MEMBERS['home-closure-community'][verifier.HOME], 24 * 1024**2)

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

    def test_guest_probe_requires_fresh_qualification_without_legacy_images(self):
        path = 'scripts/dakota/home-store.py'
        self.assertEqual(impact.product_plan([path]), {'checks': True, 'nix': True, 'profiles': []})
        self.assertTrue(path.startswith(verifier.candidate.INPUT_ROOTS))

    def test_offline_check_does_not_request_images_or_change_producer_inputs(self):
        path = 'scripts/ci/dakota_verify_closures.py'
        self.assertEqual(impact.product_plan([path]), {'checks': True, 'nix': False, 'profiles': []})
        self.assertNotIn(path, verifier.candidate.INPUTS)
        self.assertFalse(path.startswith(verifier.candidate.INPUT_ROOTS))
        self.assertIn('python3 tests/ci/dakota-verify-closures.py', (ROOT / 'lib/bluebuild-checks.nix').read_text())


if __name__ == '__main__':
    unittest.main()
