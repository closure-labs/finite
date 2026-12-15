"""Bind independent stock ISO and Foundation UKI trials to the same embedded Nix payload."""
import argparse
import json
import os
from pathlib import Path
import re

PROVIDERS = ('determinate', 'community')
TARGETS = ('stock', 'uki')
PHASES = ('begin', 'tpm', 'recovery', 'stage', 'updated', 'rolled-back')
UKI_CHECKS = ('roundTrip', 'signedNar', 'transferResume', 'serviceIsolation', 'liveGc', 'appArmorEnforcing')


def validate(receipt, checkpoint, attempt):
    files = checkpoint['files']
    kit = files['nix-provisioning.tar.gz']['sha256']
    iso = files['pilot/iso/dakota-live.iso']['sha256']
    if (not isinstance(receipt, dict) or set(receipt) != {'schema', 'kitSha256', 'isoSha256', 'providers'}
            or receipt['schema'] != 2 or receipt['kitSha256'] != kit or receipt['isoSha256'] != iso
            or not isinstance(receipt['providers'], dict) or receipt['providers'].keys() != set(PROVIDERS)):
        raise ValueError('Expected both Nix providers on the exact prepared ISO and provisioning kit')
    for provider, targets in receipt['providers'].items():
        if not isinstance(targets, dict) or targets.keys() != set(TARGETS):
            raise ValueError('Both stock and UKI qualification receipts are required')
        identity = dict(schema=1, provider=provider, kitSha256=kit, runId=checkpoint['runId'],
                        sourceRevision=checkpoint['sourceRevision'])
        for target, record in targets.items():
            fields = set(identity) | {'runAttempt'} | ({'result'} if target == 'stock' else set(UKI_CHECKS))
            if (not isinstance(record, dict) or record.keys() != fields
                    or any(record[k] != v or type(record[k]) is not type(v) for k, v in identity.items())
                    or not isinstance(record['runAttempt'], str) or not re.fullmatch(r'[1-9][0-9]{0,2}', record['runAttempt'])
                    or not int(checkpoint['runAttempt']) <= int(record['runAttempt']) <= attempt):
                raise ValueError(f'{provider} {target} qualification used a different kit, run, attempt or revision')
        if any(targets['uki'][check] is not True for check in UKI_CHECKS):
            raise ValueError(f'{provider} UKI AppArmor, isolation, GC, switch or download qualification failed')
        stock = targets['stock']['result']
        if (not isinstance(stock, dict) or stock.get('isoSha256') != iso or not isinstance(stock.get('bootTests'), dict)
                or stock['bootTests'].keys() != set(PHASES)):
            raise ValueError(f'{provider} stock qualification lacks the exact ISO and six boot receipts')
        for phase, boot in stock['bootTests'].items():
            if (not isinstance(boot, dict) or not isinstance(boot.get('nix'), dict)
                    or boot['nix'].get('provider') != provider or boot['nix'].get('payloadSha256') != kit):
                raise ValueError(f'{provider} stock Nix selection differs in {phase}')


def latest(root, target, provider, checkpoint, attempt):
    # A partial retry reuses successful jobs, but never proof from a prior preparation.
    stem = f'finite-gnome-{target}-{provider}-{checkpoint["runId"]}-'
    for number in range(attempt, int(checkpoint['runAttempt']) - 1, -1):
        directory = root / f'{stem}{number}'
        if not directory.exists():
            continue
        path = directory / f'{target}-qualification.json'
        if (directory.is_symlink() or not directory.is_dir() or list(directory.iterdir()) != [path]
                or path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 128 * 1024):
            raise ValueError(f'Unexpected {provider} {target} evidence contents')
        record = json.loads(path.read_bytes())
        if not isinstance(record, dict) or record.get('runAttempt') != str(number):
            raise ValueError(f'{provider} {target} receipt attempt differs from its artifact')
        return record
    raise ValueError(f'Missing {provider} {target} qualification')


def combine(root, checkpoint, attempt):
    files = checkpoint['files']
    receipt = dict(schema=2, kitSha256=files['nix-provisioning.tar.gz']['sha256'],
                   isoSha256=files['pilot/iso/dakota-live.iso']['sha256'],
                   providers={provider: {target: latest(root, target, provider, checkpoint, attempt)
                                         for target in TARGETS} for provider in PROVIDERS})
    validate(receipt, checkpoint, attempt)
    return receipt


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('prepared', type=Path)
    parser.add_argument('receipts', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    # qualify-hosted.sh has just verified this inventory against the prepare job's digest.
    context = json.loads((args.prepared / 'prepared-inputs.json').read_bytes())
    result = combine(args.receipts, context, int(os.environ['GITHUB_RUN_ATTEMPT']))
    with args.output.open('x') as output:
        json.dump(result, output, sort_keys=True, indent=2, allow_nan=False)
        output.write('\n')
