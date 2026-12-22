"""Qualification needs four successful jobs bound to one prepared kit."""
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_provider_evidence as evidence

KIT, ISO = 'a' * 64, 'b' * 64
GRAPHICAL = dict(installer=True, recoveryPage=True, initialSetup=True, gdmLogin=True, waylandSession=True,
                 displayHandover=True, liveAccount=True, firstBootLogin=True)
FOUNDATION = dict(revision=json.loads((ROOT / 'sources/foundation.json').read_bytes())['rev'],
                  preset='bluefin-gnomeos', user='finite-desktop', seeded=True, sessionStore=True, activated=False,
                      apparmor=dict(enforcing=True, denials=0))
CHECKPOINT = dict(sourceRevision='c' * 40, runId='1234', runAttempt='2', files={
    'nix-provisioning.tar.gz': {'sha256': KIT}, 'pilot/iso/dakota-live.iso': {'sha256': ISO},
})


class HomeClosure(unittest.TestCase):
    harness = runpy.run_path(str(ROOT / 'scripts/dakota/qualify-dakota-iso.py'))
    validate = staticmethod(runpy.run_path(str(ROOT / 'scripts/dakota/home-store.py'))['validate_home_store'])
    generation = '/nix/store/' + 'a' * 32 + '-home-manager-generation'
    dependency = '/nix/store/' + 'b' * 32 + '-home-manager-path'

    digest = 'sha256-' + 'A' * 43 + '='

    @classmethod
    def inventory(cls):
        return {cls.generation: dict(narHash=cls.digest, narSize=400, references=[cls.dependency]),
                cls.dependency: dict(narHash=cls.digest, narSize=800, references=[cls.dependency])}

    def capture(self, data, *, root=None, failure=''):
        # Only the disposable user's Nix commands and active symlink are stubbed.
        command = """
            source "$1"
            root=$2 failure=$3 CREDENTIALS_DIRECTORY=$PWD
            cp "$4" finite-home-store
            session() {
                local nix='/usr/bin/env NIX_CONF_DIR=/var/lib/finite-nix/control/config NIX_USER_CONF_FILES=/dev/null /var/lib/finite-nix/runtime-bin/nix'
                if [[ $* == '/usr/bin/readlink -e -- /home/finite-desktop/.local/state/home-manager/gcroots/current-home' ]]; then
                    if [[ $failure == moved && -s records ]]; then echo /changed; else echo "$root"; fi
                elif [[ $* == "/usr/bin/timeout 900 $nix store verify --store daemon --recursive --no-trust $root" ]]; then
                    echo private-value
                    [[ $failure != corrupt ]] || return 1
                    touch checked
                elif [[ $* == "/usr/bin/timeout 120 $nix path-info --store daemon --recursive --json --json-format 1 $root" ]]; then
                    [[ -f checked ]] || return 1
                    cat
                    [[ $failure != failed ]]
                else
                    return 1
                fi
            }
            emit_home_closure /home/finite-desktop records
        """
        with tempfile.TemporaryDirectory() as directory:
            run = subprocess.run(['bash', '-c', command, 'qa', ROOT / 'scripts/dakota/qualify-iso-home.sh',
                                  root or self.generation, failure, ROOT / 'scripts/dakota/home-store.py'],
                                 input=data, text=True, capture_output=True,
                                 cwd=directory, timeout=10)
            self.assertNotIn('private-value', run.stdout + run.stderr)
            if run.returncode:
                return None
            raw = (Path(directory) / 'records').read_bytes()
            self.assertNotIn(b'private-value', raw)
            lines = raw.splitlines(keepends=True)
        self.assertTrue(all(len(line) <= self.harness['ISO']['MAX_RECORD_BYTES'] for line in lines))
        return lines

    def test_recursive_inventory_crosses_page_boundaries_without_exposing_other_metadata(self):
        paths = [self.dependency + f'-{i:03}' + 'x' * 180 for i in range(256)]
        store = {path: dict(narHash=self.digest, narSize=200, references=[]) for path in paths}
        store[self.generation] = dict(narHash=self.digest, narSize=320, references=paths)
        emitted = deepcopy(store)
        emitted[self.generation].update(references=paths[::-1], deriver='private-value', signatures=['private-value'])
        records = self.capture(json.dumps(emitted))
        self.assertGreater(len(records), 3)
        self.assertEqual([json.loads(line)['value']['offset'] for line in records],
                         [i * 24576 for i in range(len(records))])
        guest = object.__new__(self.harness['InstalledGuest'])
        guest.deadline = time.monotonic() + 10
        desktop = b'{"marker":"FINITE_DAKOTA_DESKTOP","value":{"provider":"community"}}\n'
        guest.records = io.BytesIO(b''.join(records) + desktop)
        self.assertEqual(self.harness['home_closure'](guest),
                         dict(generation=self.generation, pathCount=len(store), paths=sorted(store), store=store))
        self.assertEqual(guest.record('FINITE_DAKOTA_DESKTOP'), {'provider': 'community'})
        for next_record in (records[0], records[2], desktop):
            guest.records = io.BytesIO(records[0] + next_record)
            with self.assertRaises(ValueError):
                self.harness['home_closure'](guest)

    def test_unstable_failed_and_unbounded_queries_cannot_complete(self):
        valid = json.dumps(self.inventory())
        for data in ('', '{}', valid[:-1], valid + valid, valid + ' ' * (16 * 1024**2),
                     valid.replace(self.dependency, self.dependency + '/private-value'),
                     valid.replace('"narSize": 400', '"narSize": 400, "narSize": 400'),
                     valid.replace(self.digest, 'private-value'), valid.replace('400', 'true')):
            with self.subTest(size=len(data)):
                self.assertIsNone(self.capture(data))
        self.assertIsNone(self.capture(valid, root=self.dependency))
        for failure in ('moved', 'failed', 'corrupt'):
            with self.subTest(failure=failure):
                self.assertIsNone(self.capture(valid, failure=failure))

    def test_host_rejects_invalid_pages_and_duplicate_keys(self):
        good = json.loads(self.capture(json.dumps(self.inventory()))[0])['value']
        duplicate = good['data'].replace('"narSize":400', '"narSize":400,"narSize":400')
        self.assertNotEqual(duplicate, good['data'])
        for change in ({'offset': False}, {'offset': 1}, {'size': 0}, {'size': 16777217}, {'size': True},
                       {'generation': self.dependency}, {'unexpected': 'private-value'}, {'data': []},
                       {'data': duplicate, 'size': len(duplicate)}, {'data': 'private-value', 'size': 13},
                       {'data': good['data'][:-1]}, {'data': 'é', 'size': 1}):
            guest = Mock()
            guest.record.return_value = good | change
            with self.subTest(change=change), self.assertRaises(ValueError) as error:
                self.harness['home_closure'](guest)
            self.assertNotIn('private-value', str(error.exception))

    def test_graph_must_be_closed_and_reachable_but_may_include_self_references_and_cycles(self):
        store = self.inventory()
        self.assertEqual(self.validate(store, self.generation), sorted(store))
        store[self.dependency]['references'] = sorted(store)
        self.assertEqual(self.validate(store, self.generation), sorted(store))
        for change in ({'references': []}, {'references': [self.dependency] * 2}, {'references': [self.dependency + 'x']},
                       {'references': sorted(store, reverse=True)}, {'references': [[]]}, {'references': None},
                       {'narHash': self.digest[:-2] + 'B='}, {'narHash': 'sha256-private-value'}, {'narSize': 1.5},
                       {'narSize': True}, {'narSize': 0}, {'narSize': 2**53}, {'signatures': ['private-value']}):
            changed = deepcopy(store)
            changed[self.generation].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.validate(changed, self.generation)
        for value in (None, {}, {self.generation: None}, {**store, self.dependency + '/file': store[self.dependency]}):
            with self.assertRaises(ValueError):
                self.validate(value, self.generation)


class Qualification(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for provider in evidence.PROVIDERS:
            for target in evidence.TARGETS:
                self.write(target, provider, '2')

    def write(self, target, provider, attempt):
        directory = self.root / f'finite-gnome-{target}-{provider}-1234-{attempt}'
        directory.mkdir()
        record = dict(schema=1, provider=provider, kitSha256=KIT, runId='1234',
                      runAttempt=attempt, sourceRevision=CHECKPOINT['sourceRevision'])
        if target == 'stock':
            desktop = dict(bootID='aaaaaaaa-1111-2222-3333-444444444444', provider=provider,
                           isoSha256=ISO, foundation=dict(FOUNDATION, activated=True, apparmor=dict(
                               enforcing=True, denials=0, nixpkgs=True, flatpak=True, homebrew=True,
                               flatpakLaunch=True, homebrewInstall=True)))
            boots = {
                phase: {'bootID': f'{index:08d}-1111-2222-3333-444444444444',
                        'nix': {'provider': provider, 'payloadSha256': KIT, 'foundation': FOUNDATION,
                                'nativeNixMount': True, 'rootReadOnly': True, 'privateNixMount': True}}
                for index, phase in enumerate(evidence.PHASES)
            }
            record['result'] = dict(schema=5, updateTransport='verified-local-oci-archive', isoSha256=ISO,
                                    desktop=desktop, bootTests=boots, graphical=GRAPHICAL)
        else:
            record.update(roundTrip=True, signedNar=True, transferResume=True, serviceIsolation=True, liveGc=True,
                          appArmorEnforcing=True)
        path = directory / f'{target}-qualification.json'
        path.write_text(json.dumps(record))
        return path

    def test_home_inventory_is_bound_to_the_exact_stock_receipt_without_changing_it(self):
        script = (ROOT / 'scripts/dakota/qualify-hosted.sh').read_text()
        collect = script[script.index('stock_sha=$(sha256sum'):].split('exit 0', 1)[0]
        closure = dict(generation=HomeClosure.generation, pathCount=2,
                       paths=[HomeClosure.generation, HomeClosure.dependency], store=HomeClosure.inventory())
        (self.root / 'home-closure.json').write_text(json.dumps(closure))
        for provider in evidence.PROVIDERS:
            folder = self.root / f'finite-gnome-stock-{provider}-1234-2'
            receipt = folder / 'stock-qualification.json'
            raw = receipt.read_bytes()
            subprocess.run(['bash', '-eu', '-c', 'work=$1 evidence=$2\n' + collect,
                            'qa', self.root, folder], check=True)
            inventory = json.loads((folder / 'home-closure.json').read_bytes())
            self.assertEqual(inventory, dict(closure, schema=2, scope='installed-vm-home-manager-generation',
                             sourceRevision=CHECKPOINT['sourceRevision'], runId='1234', runAttempt='2',
                             provider=provider, isoSha256=ISO, authorizesPublication=False,
                             bootID=json.loads(raw)['result']['desktop']['bootID'],
                             stockQualificationSha256=hashlib.sha256(raw).hexdigest()))
            self.assertEqual(receipt.read_bytes(), raw)

    def test_partial_retry_reuses_prior_successes_only_after_preparation(self):
        self.write('stock', 'community', '3')
        self.write('uki', 'determinate', '1')
        result = evidence.combine(self.root, CHECKPOINT, 3)
        self.assertEqual(result['providers']['community']['stock']['runAttempt'], '3')
        self.assertEqual(result['providers']['community']['uki']['runAttempt'], '2')
        self.assertEqual(result['providers']['determinate']['uki']['runAttempt'], '2')
        for provider in evidence.PROVIDERS:
            self.assertEqual(result['providers'][provider]['stock']['result']['graphical'], GRAPHICAL)
        with self.assertRaisesRegex(ValueError, 'Missing'):
            evidence.combine(self.root, dict(CHECKPOINT, runAttempt='3'), 3)

    def test_only_the_offline_switch_can_boot_a_different_shim(self):
        receipt = evidence.combine(self.root, CHECKPOINT, 2)
        verifier = {'bootFiles': {'usr/lib/dakota/secure-boot/shimx64.efi': '1' * 64}}
        for target in receipt['providers'].values():
            for phase, boot in target['stock']['result']['bootTests'].items():
                boot['bootFiles'] = {'shimSha256': ('2' if phase == 'updated' else '1') * 64}
        evidence.validate_base_shims(receipt, verifier)
        for provider in evidence.PROVIDERS:
            for phase in evidence.PHASES:
                if phase == 'updated':
                    continue
                for files in ({}, {'shimSha256': '2' * 64}):
                    bad = deepcopy(receipt)
                    bad['providers'][provider]['stock']['result']['bootTests'][phase]['bootFiles'] = files
                    with self.subTest(provider=provider, phase=phase), self.assertRaisesRegex(ValueError, phase):
                        evidence.validate_base_shims(bad, verifier)

    def test_bad_latest_attempt_does_not_fall_back_to_previous_success(self):
        receipt = self.write('uki', 'community', '3')
        receipt.write_text(json.dumps(dict(json.loads(receipt.read_text()), runAttempt='2')))
        with self.assertRaisesRegex(ValueError, 'attempt differs'):
            evidence.combine(self.root, CHECKPOINT, 3)

    def test_reject_missing_or_unqualified_provider(self):
        result = evidence.combine(self.root, CHECKPOINT, 2)
        for field, value in (('runId', '99'), ('sourceRevision', 'd' * 40), ('provider', 'determinate'),
                             ('runAttempt', '3'), ('kitSha256', 'f' * 64), ('signedNar', False),
                             ('roundTrip', 1), ('transferResume', False), ('liveGc', False),
                             ('serviceIsolation', 1), ('serviceIsolation', False),
                             ('appArmorEnforcing', False), ('appArmorEnforcing', 1)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                bad = deepcopy(result)
                bad['providers']['community']['uki'][field] = value
                evidence.validate(bad, CHECKPOINT, 2)
        for key in evidence.UKI_CHECKS:
            with self.subTest(missing=key), self.assertRaises(ValueError):
                bad = deepcopy(result)
                del bad['providers']['determinate']['uki'][key]
                evidence.validate(bad, CHECKPOINT, 2)
        del result['providers']['community']
        with self.assertRaisesRegex(ValueError, 'both Nix providers'):
            evidence.validate(result, CHECKPOINT, 2)

    def test_every_boot_requires_native_mount_and_private_daemon(self):
        complete = evidence.combine(self.root, CHECKPOINT, 2)
        for provider in evidence.PROVIDERS:
            for phase in evidence.PHASES:
                for key in ('nativeNixMount', 'privateNixMount', 'rootReadOnly'):
                    bad = json.loads(json.dumps(complete))
                    del bad['providers'][provider]['stock']['result']['bootTests'][phase]['nix'][key]
                    with self.assertRaisesRegex(ValueError, 'mount'):
                        evidence.validate(bad, CHECKPOINT, 2)

    def test_both_providers_require_exact_graphical_checks(self):
        result = evidence.combine(self.root, CHECKPOINT, 2)
        for provider in evidence.PROVIDERS:
            for key in GRAPHICAL:
                for value in (None, False, 1, 'true'):
                    with self.subTest(provider=provider, key=key, value=value):
                        bad = deepcopy(result)
                        checks = bad['providers'][provider]['stock']['result']['graphical']
                        if value is None:
                            del checks[key]
                        else:
                            checks[key] = value
                        with self.assertRaisesRegex(ValueError, 'graphical'):
                            evidence.validate(bad, CHECKPOINT, 2)
            for value in (None, True, list(GRAPHICAL), dict(GRAPHICAL, extra=True)):
                with self.subTest(provider=provider, graphical=value):
                    bad = deepcopy(result)
                    bad['providers'][provider]['stock']['result']['graphical'] = value
                    with self.assertRaisesRegex(ValueError, 'graphical'):
                        evidence.validate(bad, CHECKPOINT, 2)

    def test_missing_graphical_evidence_cannot_fall_back_to_a_previous_stock_job(self):
        path = self.write('stock', 'community', '3')
        receipt = json.loads(path.read_bytes())
        del receipt['result']['graphical']
        path.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError, 'graphical'):
            evidence.combine(self.root, CHECKPOINT, 3)

    def test_each_boot_identifies_the_embedded_payload(self):
        for phase in evidence.PHASES:
            for value in (None, '0' * 64):
                result = evidence.combine(self.root, CHECKPOINT, 2)
                nix = result['providers']['determinate']['stock']['result']['bootTests'][phase]['nix']
                del nix['payloadSha256']
                if value:
                    nix['payloadSha256'] = value
                with self.subTest(phase=phase, value=value), self.assertRaisesRegex(ValueError, phase):
                    evidence.validate(result, CHECKPOINT, 2)

    def test_boot_on_wrong_provider_or_iso_is_not_qualification(self):
        result = evidence.combine(self.root, CHECKPOINT, 2)
        stock = result['providers']['community']['stock']['result']
        stock['bootTests']['updated']['nix']['provider'] = 'determinate'
        with self.assertRaisesRegex(ValueError, 'updated'):
            evidence.validate(result, CHECKPOINT, 2)
        stock['isoSha256'] = 'd' * 64
        with self.assertRaisesRegex(ValueError, 'exact ISO'):
            evidence.validate(result, CHECKPOINT, 2)

    def test_both_providers_require_exact_seed_and_separate_login_activation(self):
        result = evidence.combine(self.root, CHECKPOINT, 2)
        for provider in evidence.PROVIDERS:
            for phase in (*evidence.PHASES, 'desktop'):
                activated = phase == 'desktop'
                for key, value in (('revision', '0' * 40), ('preset', 'bluefin'), ('user', 'root'),
                                   ('seeded', False), ('sessionStore', False), ('activated', not activated),
                                   ('seeded', 1), ('sessionStore', 1), ('activated', int(activated)),
                                   ('extra', True), ('foundation', None)):
                    with self.subTest(provider=provider, phase=phase, key=key, value=value):
                        bad = deepcopy(result)
                        stock = bad['providers'][provider]['stock']['result']
                        receipt = stock['desktop'] if activated else stock['bootTests'][phase]['nix']
                        if key == 'foundation':
                            del receipt['foundation']
                        else:
                            receipt['foundation'][key] = value
                        with self.assertRaisesRegex(ValueError, phase):
                            evidence.validate(bad, CHECKPOINT, 2)

    def test_every_installed_boot_requires_live_policy_and_desktop_probes(self):
        result = evidence.combine(self.root, CHECKPOINT, 2)
        for provider in evidence.PROVIDERS:
            stock = result['providers'][provider]['stock']['result']
            for phase in (*evidence.PHASES, 'desktop'):
                desktop = phase == 'desktop'
                record = stock['desktop'] if desktop else stock['bootTests'][phase]['nix']
                policy = record['foundation']['apparmor']
                for key in tuple(policy):
                    for value in (None, False, 1, 'true'):
                        with self.subTest(provider=provider, phase=phase, key=key, value=value):
                            original = policy.pop(key)
                            if value is not None:
                                policy[key] = value
                            with self.assertRaisesRegex(ValueError, phase):
                                evidence.validate(result, CHECKPOINT, 2)
                            policy[key] = original
            stock['schema'] = 4
            for key in ('flatpakLaunch', 'homebrewInstall'):
                del stock['desktop']['foundation']['apparmor'][key]
            with self.assertRaisesRegex(ValueError, 'required boot'):
                evidence.validate(result, CHECKPOINT, 2)
            evidence.validate_stock(stock, provider, ISO, KIT, FOUNDATION['revision'], schema=4)
            for boot in stock['bootTests'].values():
                del boot['nix']['foundation']['apparmor']
            del stock['desktop']['foundation']['apparmor']
            stock['schema'] = 3
            with self.assertRaisesRegex(ValueError, 'required boot'):
                evidence.validate(result, CHECKPOINT, 2)
            evidence.validate_stock(stock, provider, ISO, KIT, FOUNDATION['revision'], schema=3)
            result = evidence.combine(self.root, CHECKPOINT, 2)

    def test_desktop_must_match_its_provider_iso_and_a_fresh_boot(self):
        result = evidence.combine(self.root, CHECKPOINT, 2)
        stock = result['providers']['community']['stock']['result']
        desktop = stock.pop('desktop')
        with self.assertRaisesRegex(ValueError, 'desktop'):
            evidence.validate(result, CHECKPOINT, 2)
        for key, value in (('provider', 'determinate'), ('isoSha256', 'e' * 64), ('extra', True),
                           ('bootID', 'invalid'), ('bootID', None),
                           *(('bootID', boot['bootID']) for boot in stock['bootTests'].values())):
            stock['desktop'] = {**desktop, key: value}
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, 'desktop'):
                evidence.validate(result, CHECKPOINT, 2)

    def test_rejects_duplicate_offline_boot_and_stale_stock_job(self):
        result = evidence.combine(self.root, CHECKPOINT, 2)
        stock = result['providers']['community']['stock']
        stock['runId'] = '9000'
        with self.assertRaisesRegex(ValueError, 'different kit, run'):
            evidence.validate(result, CHECKPOINT, 2)
        stock['runId'] = CHECKPOINT['runId']
        boots = stock['result']['bootTests']
        boots['updated']['bootID'] = boots['stage']['bootID']
        with self.assertRaisesRegex(ValueError, 'boot identity'):
            evidence.validate(result, CHECKPOINT, 2)


if __name__ == '__main__':
    unittest.main()
