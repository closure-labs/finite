"""Check or explicitly stage one signed, stable-to-stable Finite OS update."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

import dakota_native_origin as origin
import dakota_published_audit as audit
import dakota_release_attestation as attestation
import dakota_release_candidate as candidate
import dakota_release_transport as transport
from dakota_release_candidate import FINITE_IMAGE, REPOSITORY, matches, object_json, require
from dakota_verify_inventory import bounded_file
from release_set import GitHubClient, sha256


BOOTC = '/usr/bin/bootc'
CERT = '/usr/lib/dakota/secure-boot/dakota-secure-boot.der'
CONTROL = '/var/lib/finite-nix/control'


def system(*args, staging=False):
    # The Python verifier and all network tools run as the invoking user.
    # Never forward GitHub credentials or PATH to an administrative command.
    result = subprocess.run(['/usr/bin/sudo', '-n', '--', *args],
                            cwd='/', env={'PATH': '/usr/bin:/usr/sbin', 'LC_ALL': 'C'},
                            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL if staging else subprocess.PIPE,
                            timeout=1800 if staging else 60)
    require(result.returncode == 0, 'System check or staging failed. Check sudo access and bootc status.')
    return result.stdout


def status():
    value = object_json(system(BOOTC, 'status', '--json'))['status']
    require(isinstance(value, dict) and value.get('rollbackQueued', False) is False,
            'Resolve the pending rollback first')
    return value


def deployment(record):
    require(isinstance(record, dict), 'Missing bootc deployment')
    image, root = record['image'], record['composefs']
    digest = image['imageDigest']
    require(matches(candidate.DIGEST, digest) and image['image']['transport'] == 'registry'
            and image['image']['image'] == FINITE_IMAGE + '@' + digest,
            'Expected the exact digest-pinned Finite registry origin')
    require(root['bootloader'] == 'systemd' and root['bootType'] == 'Bls'
            and root['missingVerityAllowed'] is False and matches(candidate.VERITY, root['verity']),
            'Expected strict Finite Type 1 composefs deployment')
    return digest, root['verity']


def installed_provider(kit):
    payload = system('/usr/bin/cat', CONTROL + '/payload.sha256')
    provider = object_json(system('/usr/bin/cat', CONTROL + '/runtime.json'))['provider']
    require(payload == (kit + '\n').encode('ascii') and provider in candidate.providers.PROVIDERS
            and system('/usr/bin/cat', '/var/home/nix/.finite-provider') == (provider + '\n').encode('ascii'),
            'Installed Finite payload or provider differs from the original ISO')
    return provider


def boot_trust(lock, proof):
    files = proof['bootFiles']
    require(sha256(BOOTC) == lock['bootcSha256']
            and sha256(CERT) == files['certificateDerSha256']
            and sha256('/usr/lib/dakota/secure-boot/shimx64.efi') == files['shimSha256']
            and sha256('/usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed') == files['loaderSha256'],
            'Local bootc, certificate, shim or loader differs from the stable release')
    kernel = os.uname().release
    require(kernel == lock['kernelRelease'] and matches(r'[A-Za-z0-9_.+-]+', kernel)
            and sha256(f'/usr/lib/modules/{kernel}/vmlinuz') == files['kernelSha256']
            and sha256(f'/usr/lib/modules/{kernel}/initramfs.img') == files['initrdSha256'],
            'Installed kernel or initramfs differs from the stable release')
    state = system('/usr/bin/mokutil', '--sb-state')
    enrolled = system('/usr/bin/mokutil', '--ignore-keyring', '--test-key', CERT)
    lockdown = system('/usr/bin/cat', '/sys/kernel/security/lockdown')
    require(state.splitlines()[:1] == [b'SecureBoot enabled'] and b'validation is disabled' not in state
            and b'already enrolled' in enrolled and re.search(rb'\[(integrity|confidentiality)\]', lockdown),
            'Secure Boot, kernel lockdown or Finite MOK enrollment is missing')
    args = Path('/proc/cmdline').read_text().split()
    require('dakota.live' not in args and [arg for arg in args if arg.startswith('composefs.digest=')]
            == ['composefs.digest=v1-sha512-12:' + proof['rootVerity']],
            'Running root differs from the measured Finite deployment')


def camera_compatibility(client, lock, target, proof, observed):
    # The external IPU7 module and userspace override survive a bootc switch.
    # The generic qualification VM neither loads nor replaces that kit.
    paths = ('/etc/systemd/system/finite-xps9350-webcam.service',
             '/etc/systemd/user/wireplumber.service.d/71-finite-xps9350-webcam.conf',
             '/var/lib/finite-xps9350-webcam')
    if any(os.path.lexists(path) for path in paths):
        next_lock = audit.qualified_source(client, target, 'sources/dakota-uki-verifier.json')
        require(lock.get('xps9350') and lock['xps9350'] == next_lock.get('xps9350')
                and lock['kernelRelease'] == next_lock['kernelRelease']
                and proof['bootFiles']['kernelSha256'] == observed['bootFiles']['kernelSha256'],
                'The installed XPS camera override needs requalification for this kernel')


def latest_pair(client):
    target = audit.latest_pilot(client, 'stable')
    prior = audit.latest_pilot(client, 'stable', preceding=target[1:])
    active = client.api('releases/latest')
    require((active.get('tag_name'), active.get('id')) == target[1:] and active.get('immutable') is True
            and transport.version(prior[1]) < transport.version(target[1]),
            'Stable publication is incomplete or regresses in version')
    return prior, target


def authenticated(client, tag, release_id):
    receipt = attestation.read_attested_publication(client, tag)
    require(receipt is not None and receipt['tag'] == tag and receipt['releaseId'] == release_id
            and receipt.get('schema') == 3 and receipt.get('channel') == 'stable'
            and receipt.get('nativeImage') == FINITE_IMAGE and receipt.get('compatibility') == transport.COMPATIBILITY,
            'Only a live authenticated Finite stable release is eligible')
    return receipt


def installed_release(client, path, previous):
    # A digest cannot identify the original installer. Its Nix payload
    # survives later bootc updates, including installer-only refreshes.
    raw = bounded_file(path, attestation.RECEIPT_LIMIT)
    receipt = transport.validate_publication(object_json(raw))
    tag = receipt['tag']
    require(receipt.get('channel') == 'stable' and raw == transport.publication_bytes(receipt)
            and transport.version(tag) <= transport.version(previous['tag']),
            'Supply the original stable installation receipt, not a pilot or release candidate')
    if tag == previous['tag']:
        require(receipt == previous, 'Saved and live installation receipts differ')
        return receipt
    require(receipt == authenticated(client, tag, receipt['releaseId']), 'Original installer was replaced')
    candidate.require_ancestor(client, receipt['qualificationMerge'], previous['qualificationMerge'],
                               'Installer is not an ancestor of the running release')
    return receipt


def verify_signatures(previous, prior_pin, target, target_pin):
    def ids(item):
        return item['producerRun'], item['producerAttempt'], item['qualificationPr']

    with tempfile.TemporaryDirectory() as directory:
        public = origin.isolated_environment(Path(directory) / 'public')
        reference, _ = origin.signed_reference(prior_pin, ids(previous))
        manifest = origin.command(['skopeo', 'inspect', '--no-creds', '--raw', 'docker://' + reference], public)
        require('sha256:' + hashlib.sha256(manifest.stdout).hexdigest() == previous['baseManifest']
                and origin.signature_matches(prior_pin, ids(previous), public),
                'Previous stable manifest or qualification signature is missing')
        origin.verify_origin(target_pin, ids(target), public)


def update(client, installed, *, stage=None, check_staged=False):
    require(not (stage and check_staged), 'Choose one operation')
    require(candidate.repository(client.api('')), 'Unexpected Finite repository identity')
    initial = status()
    active, root = deployment(initial['booted'])
    require((initial.get('staged') is not None) == check_staged,
            'Resolve any pending deployment or use --check-staged')
    pair = latest_pair(client)
    previous, target = (authenticated(client, *item[1:]) for item in pair)
    digest = target['baseManifest']
    require(active != digest, 'Booted digest already matches the signed latest receipt. No switch attempted.')
    require(active == previous['baseManifest'] == target['updateManifest'],
            'The running image is not the direct stable predecessor. No release skipping or conversion.')
    require(stage is None or tuple(stage) == (target['tag'], digest),
            'The requested tag or digest differs from the current stable release')
    original = installed_release(client, installed, previous)
    # End users consume the signed permanent evidence. No Actions archives
    # or credentials with repository write privileges are needed.
    prior, new = candidate.stable_transition(client, target, previous,
                                             lambda _, item: candidate.previous_proof(item))
    prior_pin, prior_boots = prior
    target_pin, target_boots = new
    evidence = prior_boots
    if original != previous:
        foundation = audit.qualified_source(client, original, 'sources/foundation.json')
        evidence = candidate.qualified_boots(original, candidate.previous_proof(original), foundation['rev'])
    kit = evidence['community']['begin']['nix']['payloadSha256']
    provider = installed_provider(kit)
    proof = prior_boots[provider]['begin']
    require(proof['rootVerity'] == root, 'Running composefs identity differs from the stable VM')
    lock = audit.qualified_source(client, previous, 'sources/dakota-uki-verifier.json')
    boot_trust(lock, proof)
    tested = target_boots[provider]['forward-boot']
    camera_compatibility(client, lock, target, proof, tested)
    wanted = digest, tested['rootVerity']

    def recheck(staged):
        verify_signatures(previous, prior_pin, target, target_pin)
        if original != previous:
            transport.live_publication(client, original)
        for item in (previous, target):
            transport.live_publication(client, item)
        require(pair == latest_pair(client), 'Stable changed during verification. Check again.')
        current = status()
        require(deployment(current['booted']) == (active, root) and installed_provider(kit) == provider,
                'Running release or Nix installation changed during verification')
        if staged:
            require(deployment(current.get('staged')) == wanted, 'Unexpected staged digest or composefs identity')
        else:
            require(current.get('staged') is None, 'A different update was staged during verification')

    recheck(check_staged)
    print(f"Verified {previous['tag']} → {target['tag']} for {provider} Nix.")
    print('Target', FINITE_IMAGE + '@' + digest)
    if stage:
        print('Staging the verified digest. No automatic reboot.', flush=True)
        system(BOOTC, 'switch', '--transport', 'registry', FINITE_IMAGE + '@' + digest, staging=True)
        recheck(True)
    if stage or check_staged:
        print('Verified staged deployment. Review bootc status before rebooting manually.')
    else:
        print(f"Read-only check complete. To stage, repeat with --stage {target['tag']} {digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--installed', type=Path, required=True,
                        help='Saved finite-publication.json for the original stable installation')
    operations = parser.add_mutually_exclusive_group()
    operations.add_argument('--stage', nargs=2, metavar=('TAG', 'DIGEST'), help='Stage this exact verified stable update')
    operations.add_argument('--check-staged', action='store_true', help='Recheck a pending update before manual reboot')
    args = parser.parse_args()
    if os.geteuid() == 0 or os.environ.get('GH_HOST', 'github.com') != 'github.com':
        parser.error('Run as your ordinary user with GitHub.com authentication. Authorize system checks with sudo -v.')
    try:
        update(GitHubClient(REPOSITORY), args.installed, stage=args.stage, check_staged=args.check_staged)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Finite update stopped. Do not reboot with an unverified deployment. {error}\n')


if __name__ == '__main__':
    main()
