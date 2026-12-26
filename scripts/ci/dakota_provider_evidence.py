"""Bind independent stock ISO and Foundation UKI trials to the same embedded Nix payload."""
import argparse
import json
import os
from pathlib import Path
import re

# Reject inputs that publication cannot carry before starting the VM matrix.
MAX_PILOT = 8 * 1024**3
MAX_KIT = 1024**3
MAX_EVIDENCE = 1024**2

STOCK_SCHEMA = 5
FORWARD_SCHEMA = 6
FORWARD_PHASES = ('forward-stage', 'forward-boot', 'forward-rollback')
PRIOR_PHASES = ('updated', 'forward-stage', 'forward-rollback')
PROVIDERS = ('determinate', 'community')
TARGETS = ('stock', 'uki')
PHASES = ('begin', 'tpm', 'recovery', 'stage', 'updated', 'rolled-back')
GRAPHICAL_CHECKS = ('installer', 'recoveryPage', 'initialSetup', 'gdmLogin', 'waylandSession',
                    'displayHandover', 'liveAccount', 'firstBootLogin')
UKI_CHECKS = ('roundTrip', 'signedNar', 'transferResume', 'serviceIsolation', 'liveGc', 'appArmorEnforcing')
UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'


def foundation_revision():
    pin = json.loads((Path(__file__).resolve().parents[2] / 'sources/foundation.json').read_bytes())
    revision = pin.get('rev') if isinstance(pin, dict) else None
    if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Invalid Foundation revision pin')
    return revision


def validate_foundation_media(media, revision):
    if (not isinstance(media, dict) or media.get('foundationRevision') != revision
            or not isinstance(media.get('foundationArchiveSha256'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', media['foundationArchiveSha256'])):
        raise ValueError('Dakota ISO lacks the pinned Foundation revision or archive digest')


def validate_foundation(receipt, revision, activated, phase, *, stock_schema=STOCK_SCHEMA):
    fields = {'revision', 'preset', 'user', 'seeded', 'sessionStore', 'activated'}
    if stock_schema >= 4:
        fields.add('apparmor')
    if (not isinstance(receipt, dict)
            or receipt.keys() != fields
            or receipt['revision'] != revision or receipt['preset'] != 'bluefin-gnomeos'
            or receipt['user'] != 'finite-desktop' or receipt['seeded'] is not True
            or receipt['sessionStore'] is not True or receipt['activated'] is not activated):
        raise ValueError(f'Dakota Foundation session differs in {phase}')
    if stock_schema >= 4:
        policy = receipt['apparmor']
        probes = {'enforcing'}
        if activated:
            probes.update(('nixpkgs', 'flatpak', 'homebrew'))
            if stock_schema >= STOCK_SCHEMA:
                probes.update(('flatpakLaunch', 'homebrewInstall'))
        if (not isinstance(policy, dict) or policy.keys() != probes | {'denials'}
                or any(policy[name] is not True for name in probes)
                or type(policy['denials']) is not int or policy['denials'] != 0):
            raise ValueError(f'Dakota AppArmor enforcement or desktop compatibility failed in {phase}')


def recorded_schema(results, allowed):
    # Read-only verification can recognize a previous receipt generation.
    # Never combine a provider's weaker checks with another's newer evidence.
    schema = None
    for targets in results.values():
        stock = targets.get('stock') if isinstance(targets, dict) else None
        result = stock.get('result') if isinstance(stock, dict) else None
        current = result.get('schema') if isinstance(result, dict) else None
        if type(current) is not int or current not in allowed or (schema is not None and current != schema):
            raise ValueError('Missing, unsupported or mixed stock qualification schemas')
        schema = current
    return schema


def validate_transition(boot, phase, base, update):
    # The installed ISO calls the earlier image "update". A real forward
    # switch must stage the base while the earlier deployment is booted.
    target = {'stage': update, 'forward-stage': base}.get(phase, {})
    rollback = {'updated': base, 'rolled-back': update,
                'forward-boot': update, 'forward-rollback': base}.get(phase, {})
    if (boot.get('stagedManifestDigest') != target.get('manifestDigest', '')
            or boot.get('stagedRootVerity') != target.get('bootableRootDigest', '')
            or boot.get('rollbackRootVerity') != rollback.get('bootableRootDigest', '')
            or boot.get('rollbackQueued') is not (phase in ('updated', 'forward-boot'))):
        raise ValueError('Dakota staged update or rollback proof differs: ' + phase)


def validate_forward(boots):
    def identity(phase):
        boot = boots[phase]
        manifest, root = boot.get('manifestDigest'), boot.get('rootVerity')
        if (not isinstance(manifest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', manifest)
                or not isinstance(root, str) or not re.fullmatch(r'[0-9a-f]{128}', root)):
            raise ValueError('Invalid deployment identity in ' + phase)
        return {'manifestDigest': manifest, 'bootableRootDigest': root}

    base, update = identity('begin'), identity('updated')
    if any(base[key] == update[key] for key in base):
        raise ValueError('Expected distinct forward deployments')
    first = boots['begin']
    for phase, boot in boots.items():
        reference = update if phase in PRIOR_PHASES else base
        if (boot.get('phase') != phase or identity(phase) != reference
                or not all(boot.get(key) is True for key in ('secureBoot', 'shimValidated', 'mokEnrolled'))
                or boot.get('missingVerityAllowed') is not False
                or boot.get('tpmPresent') is not (phase != 'recovery')
                or boot.get('tpmTokenVerified') is not (phase != 'recovery')
                or boot.get('tpmPCRs') != [7]
                or boot.get('bootType') != 'Bls' or boot.get('bootloader') != 'systemd'
                or any(not isinstance(boot.get(key), str) or not re.fullmatch(UUID, boot[key])
                       or boot[key] != first[key] for key in ('espPartUUID', 'luksUUID'))
                or not boot['nix'].get('witness') or boot['nix']['witness'] != first['nix']['witness']
                or boot['nix'].get('daemonActive') is not True or boot['nix'].get('ordinaryUsers') != 2):
            raise ValueError('Forward deployment, integrity or persistent state differs in ' + phase)
        validate_transition(boot, phase, base, update)


def validate_stock(stock, provider, iso, kit, revision, *, schema=STOCK_SCHEMA):
    if type(schema) is not int or schema not in (3, 4, STOCK_SCHEMA, FORWARD_SCHEMA):
        raise ValueError('Unsupported stock qualification schema')
    phases = PHASES + FORWARD_PHASES if schema == FORWARD_SCHEMA else PHASES
    if (not isinstance(stock, dict) or stock.get('isoSha256') != iso or not isinstance(stock.get('bootTests'), dict)
            or stock['bootTests'].keys() != set(phases)):
        raise ValueError(f'{provider} stock qualification lacks the exact ISO and required boot receipts')
    if (stock.keys() != {'schema', 'isoSha256', 'bootTests', 'updateTransport', 'desktop', 'graphical'}
            or type(stock['schema']) is not int or stock['schema'] != schema
            or stock['updateTransport'] != 'verified-local-oci-archive'):
        raise ValueError(f'{provider} qualification lacks the required boot, desktop and graphical receipts')
    graphical = stock['graphical']
    if (not isinstance(graphical, dict) or graphical.keys() != set(GRAPHICAL_CHECKS)
            or any(graphical[check] is not True for check in GRAPHICAL_CHECKS)):
        raise ValueError(f'{provider} stock graphical installer and login qualification failed')
    ids = set()
    for phase, boot in stock['bootTests'].items():
        if (not isinstance(boot, dict) or not isinstance(boot.get('nix'), dict)
                or boot['nix'].get('provider') != provider or boot['nix'].get('payloadSha256') != kit):
            raise ValueError(f'{provider} stock Nix selection differs in {phase}')
        if any(boot['nix'].get(key) is not True for key in ('nativeNixMount', 'rootReadOnly', 'privateNixMount')):
            raise ValueError(f'{provider} native store or private daemon mount missing in {phase}')
        if (not isinstance(boot.get('bootID'), str) or not re.fullmatch(UUID, boot['bootID'])
                or boot['bootID'] in ids):
            raise ValueError(f'{provider} stock boot identity differs in {phase}')
        ids.add(boot['bootID'])
        validate_foundation(boot['nix'].get('foundation'), revision, False, phase, stock_schema=schema)
    if schema == FORWARD_SCHEMA:
        validate_forward(stock['bootTests'])
    # A seeded offline installation is not proof that a fresh desktop login activated it.
    desktop = stock.get('desktop')
    if (not isinstance(desktop, dict) or desktop.keys() != {'bootID', 'provider', 'isoSha256', 'foundation'}
            or desktop['provider'] != provider or desktop['isoSha256'] != iso
            or not isinstance(desktop['bootID'], str) or not re.fullmatch(UUID, desktop['bootID'])
            or desktop['bootID'] in ids):
        raise ValueError(f'{provider} stock desktop qualification lacks a distinct boot of the exact ISO')
    validate_foundation(desktop['foundation'], revision, True, 'desktop', stock_schema=schema)


def validate(receipt, checkpoint, attempt, *, historical_closures=False, expected_revision=None):
    # A trusted main callback must validate the pin from the candidate Git tree.
    revision = foundation_revision() if expected_revision is None else expected_revision
    if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Invalid expected Foundation revision')
    files = checkpoint['files']
    kit = files['nix-provisioning.tar.gz']['sha256']
    iso = files['pilot/iso/dakota-live.iso']['sha256']
    if (not isinstance(receipt, dict) or set(receipt) != {'schema', 'kitSha256', 'isoSha256', 'providers'}
            or receipt['schema'] != 2 or receipt['kitSha256'] != kit or receipt['isoSha256'] != iso
            or not isinstance(receipt['providers'], dict) or receipt['providers'].keys() != set(PROVIDERS)):
        raise ValueError('Expected both Nix providers on the exact prepared ISO and provisioning kit')
    schema = FORWARD_SCHEMA if 'base.oci.tar' in files else STOCK_SCHEMA
    if historical_closures and schema == STOCK_SCHEMA:
        schema = recorded_schema(receipt['providers'], (4, STOCK_SCHEMA))
    seen_boots = set()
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
        validate_stock(stock, provider, iso, kit, revision, schema=schema)
        if schema == FORWARD_SCHEMA:
            ids = {boot['bootID'] for boot in stock['bootTests'].values()} | {stock['desktop']['bootID']}
            if ids & seen_boots:
                raise ValueError('Finite providers reused an installed boot')
            seen_boots.update(ids)


def validate_base_shims(receipt, verifier):
    expected = verifier['bootFiles']['usr/lib/dakota/secure-boot/shimx64.efi']
    if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('Invalid Dakota shim pin')
    for provider in PROVIDERS:
        boots = receipt['providers'][provider]['stock']['result']['bootTests']
        for phase, boot in boots.items():
            # The prior image carries its own shim.
            if phase in PRIOR_PHASES:
                continue
            files = boot.get('bootFiles')
            if not isinstance(files, dict) or files.get('shimSha256') != expected:
                raise ValueError(f'{provider} booted shim differs from the Dakota base pin in {phase}')


def latest(root, target, provider, checkpoint, attempt):
    # A partial retry reuses successful jobs, but never proof from a prior preparation.
    stem = f'finite-{target}-{provider}-{checkpoint["runId"]}-'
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
    parser.add_argument('--verifier', required=True, type=Path)
    args = parser.parse_args()
    # qualify-hosted.sh has just verified this inventory against the prepare job's digest.
    context = json.loads((args.prepared / 'prepared-inputs.json').read_bytes())
    validate_foundation_media(json.loads((args.prepared / 'pilot/iso/iso-integrity.json').read_bytes()),
                              foundation_revision())
    result = combine(args.receipts, context, int(os.environ['GITHUB_RUN_ATTEMPT']))
    validate_base_shims(result, json.loads(args.verifier.read_bytes()))
    with args.output.open('x') as output:
        json.dump(result, output, sort_keys=True, indent=2, allow_nan=False)
        output.write('\n')
