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
            record['result'] = dict(isoSha256=ISO, bootTests={
                phase: {'nix': {'provider': provider, 'payloadSha256': KIT}} for phase in evidence.PHASES
            })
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
        with self.assertRaisesRegex(ValueError, 'Missing'):
            evidence.combine(self.root, dict(CHECKPOINT, runAttempt='3'), 3)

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


if __name__ == '__main__':
    unittest.main()
