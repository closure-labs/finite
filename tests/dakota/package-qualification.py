"""Qualification needs four successful jobs bound to one prepared kit."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
import dakota_provider_evidence as evidence

KIT, ISO = 'a' * 64, 'b' * 64
GRAPHICAL = dict(installer=True, recoveryPage=True, initialSetup=True, gdmLogin=True, waylandSession=True,
                 displayHandover=True, liveAccount=True, firstBootLogin=True)
FOUNDATION = dict(revision=json.loads((ROOT / 'sources/foundation.json').read_bytes())['rev'],
                  preset='bluefin-gnomeos', user='finite-desktop', seeded=True, sessionStore=True, activated=False)
CHECKPOINT = dict(sourceRevision='c' * 40, runId='1234', runAttempt='2', files={
    'nix-provisioning.tar.gz': {'sha256': KIT}, 'pilot/iso/dakota-live.iso': {'sha256': ISO},
})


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
                           isoSha256=ISO, foundation=dict(FOUNDATION, activated=True))
            boots = {
                phase: {'bootID': f'{index:08d}-1111-2222-3333-444444444444',
                        'nix': {'provider': provider, 'payloadSha256': KIT, 'foundation': FOUNDATION,
                                'nativeNixMount': True, 'rootReadOnly': True, 'privateNixMount': True}}
                for index, phase in enumerate(evidence.PHASES)
            }
            record['result'] = dict(schema=3, updateTransport='verified-local-oci-archive', isoSha256=ISO,
                                    desktop=desktop, bootTests=boots, graphical=GRAPHICAL)
        else:
            record.update(roundTrip=True, signedNar=True, transferResume=True, serviceIsolation=True, liveGc=True,
                          appArmorEnforcing=True)
        path = directory / f'{target}-qualification.json'
        path.write_text(json.dumps(record))
        return path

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
