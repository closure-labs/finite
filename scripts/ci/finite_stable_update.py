"""Check or explicitly stage a signed Finite OS and Foundation update."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import dakota_installer_audit as installer
import dakota_native_origin as origin
import dakota_published_audit as audit
import dakota_release_attestation as attestation
import dakota_release_candidate as candidate
import dakota_release_transport as transport
import finite_foundation_media as media
from finite_foundation_host import ASSETS, UNIT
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
    active = kit
    marker = CONTROL + '/foundation-update.json'
    if os.path.lexists(marker):
        installed = object_json(system('/usr/bin/cat', marker))
        require(installed['originalKit'] == kit and matches(candidate.SHA, installed['activeKit']),
                'Installed update history differs from the original provisioning kit')
        active = installed['activeKit']
    require(payload == (active + '\n').encode('ascii') and provider in candidate.providers.PROVIDERS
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


def authenticated(client, tag, release_id, channel='stable'):
    receipt = attestation.read_attested_publication(client, tag)
    require(receipt is not None and receipt['tag'] == tag and receipt['releaseId'] == release_id
            and receipt.get('schema') == 3 and receipt.get('channel') == channel
            and receipt.get('nativeImage') == FINITE_IMAGE and receipt.get('compatibility') == transport.COMPATIBILITY,
            'Expected a live authenticated Finite release on the selected channel')
    return receipt


def installed_release(client, path, previous, adopt):
    # The installed kit can advance independently of the image. Authenticate
    # the original receipt and check its kit against the recorded lineage.
    raw = bounded_file(path, attestation.RECEIPT_LIMIT)
    receipt = transport.validate_publication(object_json(raw))
    tag = receipt['tag']
    channel = receipt.get('channel')
    require(channel in ('rc', 'stable') and raw == transport.publication_bytes(receipt)
            and transport.version(tag) <= transport.version(previous['tag']),
            'Supply the original signed Finite installation receipt')
    if adopt:
        require(channel == 'rc' and receipt['baseManifest'] == previous['baseManifest'],
                'Stable adoption requires an RC with exactly the current stable OS digest')
    elif channel == 'rc':
        # Only a completed, root-recorded adoption admits a later OS hop.
        record = CONTROL + '/foundation-update.json'
        require(os.path.lexists(record) and object_json(system('/usr/bin/cat', record)).get('adoptedFrom')
                == hashlib.sha256(raw).hexdigest(), 'Use --adopt-stable first on an identical signed stable image')
    if tag == previous['tag']:
        require(receipt == previous, 'Saved and live installation receipts differ')
        return receipt
    require(receipt == authenticated(client, tag, receipt['releaseId'], channel), 'Original installer was replaced')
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


def host(operation, plan=None, archives=None):
    # Only the isolated local worker runs under sudo. No GitHub credentials,
    # caller-selected paths, ISO parser or downloads enter the privileged step.
    worker = Path(__file__).resolve().with_name('finite_foundation_host.py')
    command = ['/usr/bin/sudo', '-n', '--', '/usr/bin/python3', '-IB', str(worker),
               operation, json.dumps(plan, separators=(',', ':'))]
    with (tempfile.TemporaryFile(dir=archives[0].parent) if archives else Path(os.devnull).open('rb')) as stream:
        if archives:
            foundation, kit = archives
            stream.write(kit.stat().st_size.to_bytes(8, 'big'))
            for source in (kit, foundation):
                with source.open('rb') as data:
                    shutil.copyfileobj(data, stream, 1024 * 1024)
            stream.seek(0)
        result = subprocess.run(command, stdin=stream, stdout=subprocess.PIPE,
                                cwd='/', env={'PATH': '/usr/bin:/usr/sbin', 'LC_ALL': 'C'})
    require(result.returncode == 0, 'Foundation host operation failed. Check sudo access and diagnostics above.')
    return object_json(result.stdout)


def host_plan(client, original, target, pin, proof, kit, provider, replace):
    foundation = audit.qualified_source(client, target, 'sources/foundation.json')
    integrity = object_json(candidate.published_evidence(target, 'iso-integrity.json'))
    installer.verify_receipts(target, pin, foundation, integrity, object_json(proof))
    # The installer copies these files verbatim. Fetch only the immutable
    # qualification merges, including the original for local edit detection.
    def contents(item, name):
        return audit.qualified_bytes(client, item, 'files/dakota/iso/' + name)

    assets = {name: contents(target, name).decode('utf-8') for name in ASSETS}
    prior = audit.qualified_source(client, original, 'sources/foundation.json')
    originals = {name: hashlib.sha256(contents(original, name)).hexdigest()
                 for name in ASSETS if name != UNIT or prior.get('upstreamBranch') != 'release-0.6'}
    # The first 0.7 media predate the ujust integration. Install the same
    # dispatcher as fresh ISOs from this trusted updater checkout.
    ujust = (Path(__file__).resolve().parents[2] / 'files/dakota/iso/ujust').read_bytes().decode()
    return dict(tag=target['tag'], ujust=ujust, source=foundation, archive=integrity['foundationArchiveSha256'],
                assets=assets, original=prior['rev'], originals=originals, kit=kit, provider=provider,
                nextKit=integrity['nixPayloadSha256'], replace=replace), integrity


def update(client, installed, *, stage=None, check_staged=False, iso=None, replace=False, adopt=False):
    require(not (stage and check_staged) and (stage or (iso is None and not replace)),
            'Use --iso and --replace-system-manager only with --stage')
    require(candidate.repository(client.api('')), 'Unexpected Finite repository identity')
    initial = status()
    active, root = deployment(initial['booted'])
    require((initial.get('staged') is not None) == check_staged,
            'Resolve any pending deployment or use --check-staged')
    pair = latest_pair(client)
    previous, target = (authenticated(client, *item[1:]) for item in pair)
    digest = target['baseManifest']
    switch = active != digest
    require(switch or not check_staged, 'No OS switch is required at the current digest')
    require(not switch or active == previous['baseManifest'] == target['updateManifest'],
            'The running image is not the direct stable predecessor. No release skipping or conversion.')
    require(stage is None or tuple(stage) == (target['tag'], digest),
            'The requested tag or digest differs from the current stable release')
    running = previous if active == previous['baseManifest'] else target
    require(not adopt or not switch, 'Stable adoption cannot stage an OS switch')
    original = installed_release(client, installed, previous if switch else target, adopt)
    # End users consume the signed permanent evidence. No Actions archives
    # or credentials with repository write privileges are needed.
    qualification = candidate.previous_proof(target)
    prior, new = candidate.stable_transition(client, target, previous, lambda *_: qualification)
    prior_pin, prior_boots = prior
    target_pin, target_boots = new
    evidence = prior_boots
    if original == target:
        evidence = target_boots
    elif original != previous:
        foundation = audit.qualified_source(client, original, 'sources/foundation.json')
        original_proof = candidate.previous_proof(original)
        evidence = candidate.qualified_boots(original, original_proof, foundation['rev'])
        if adopt:
            original_media = object_json(candidate.published_evidence(original, 'iso-integrity.json'))
            installer.verify_receipts(original, audit.qualified_pin(client, original), foundation,
                                      original_media, object_json(original_proof))
            for name in candidate.providers.PROVIDERS:
                before, after = evidence[name]['begin'], target_boots[name]['begin']
                require(before['rootVerity'] == after['rootVerity'] and before['bootFiles'] == after['bootFiles'],
                        'RC and stable boot measurements differ')
    kit = evidence['community']['begin']['nix']['payloadSha256']
    provider = installed_provider(kit)
    proof = (prior_boots if running == previous else target_boots)[provider]['begin']
    require(proof['rootVerity'] == root, 'Running composefs identity differs from the stable VM')
    lock = audit.qualified_source(client, running, 'sources/dakota-uki-verifier.json')
    boot_trust(lock, proof)
    tested = target_boots[provider]['forward-boot']
    camera_compatibility(client, lock, target, proof, tested)
    wanted = digest, tested['rootVerity']
    require(switch or root == wanted[1], 'Running identity differs from the current stable release')
    plan, integrity = host_plan(client, original, target, target_pin, qualification, kit, provider, replace)

    if original['channel'] == 'rc':
        plan['adoptedFrom'] = hashlib.sha256(transport.publication_bytes(original)).hexdigest()
        if adopt:
            plan['originalArchive'] = original_media['foundationArchiveSha256']

    def recheck(staged):
        verify_signatures(previous, prior_pin, target, target_pin)
        if original not in (previous, target):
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
    print(f"Verified {target['tag']} for {provider} Nix.")
    print('Target', FINITE_IMAGE + '@' + digest)
    if not switch:
        print('The target OS is already booted. No bootc switch required.')
    print('Provisioning kit', plan['nextKit'])
    print('Foundation', plan['source']['rev'], 'with Nami and both graphics drivers.')
    state = host('check', plan)
    if check_staged:
        require(state['current'], 'Pending OS update needs the matching Foundation payload')
        print('Verified staged deployment and active Foundation payload.')
        return
    if not stage:
        if state['current'] and not switch:
            print('OS and Foundation are current.')
            return
        command = f"--stage {target['tag']} {digest}"
        if adopt:
            command += ' --adopt-stable'
        if not state['current'] and not state.get('dispatcherOnly'):
            command += ' --iso /path/to/finite.iso'
        if state['standalone']:
            print('Standalone Foundation detected. Review its services before consenting to deactivation.')
            command += ' --replace-system-manager'
        print('Read-only check complete. To stage, repeat with', command)
        return

    changed = None
    if state.get('dispatcherOnly'):
        changed = host('apply', plan).get('transaction')
    elif not state['current']:
        require(not state['standalone'] or replace, 'Review and opt in with --replace-system-manager')
        require(iso is not None, 'Supply --iso with the assembled installer for this exact release')
        with tempfile.TemporaryDirectory(dir=iso.absolute().parent) as directory:
            archives = media.extract(iso, target, integrity, Path(directory))
            recheck(False)
            changed = host('apply', plan, archives).get('transaction')
    try:
        # Apply first so bootc sees the updated /etc when staging. A payload
        # refresh at the same OS digest must never create a pending deployment.
        require(host('check', plan)['current'], 'Foundation activation was not verified')
        if switch:
            print('Staging the verified digest. No automatic reboot.', flush=True)
            system(BOOTC, 'switch', '--transport', 'registry', FINITE_IMAGE + '@' + digest, staging=True)
        recheck(switch)
    except BaseException:
        if changed:
            host('rollback', {'transaction': changed})
        raise
    print('Verified the Nix kit, Foundation, Nami and both graphics drivers.')
    print('Sign in again and run ujust update as your desktop user to follow the installed release branch.')
    if switch:
        print('Verified staged deployment. Review bootc status before rebooting manually.')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--installed', type=Path,
                        help='Saved finite-publication.json from the original installation')
    operations = parser.add_mutually_exclusive_group()
    operations.add_argument('--stage', nargs=2, metavar=('TAG', 'DIGEST'), help='Stage this exact verified stable update')
    operations.add_argument('--check-staged', action='store_true', help='Recheck a pending update before manual reboot')
    operations.add_argument('--rollback-foundation', action='store_true',
                            help='Restore the last host payload and ownership without changing bootc')
    parser.add_argument('--adopt-stable', action='store_true',
                        help='Adopt the stable host payload on a verified RC with the identical booted OS')
    parser.add_argument('--iso', type=Path, help='Assembled finite.iso from the selected release')
    parser.add_argument('--replace-system-manager', action='store_true',
                        help='Deactivate the recognized standalone Foundation profile during migration')
    args = parser.parse_args()
    if (bool(args.installed) == args.rollback_foundation or (not args.stage and (args.iso or args.replace_system_manager))
            or (args.adopt_stable and (args.rollback_foundation or args.check_staged))):
        parser.error('Supply --installed or --rollback-foundation. Only --stage accepts migration options.')
    if os.geteuid() == 0 or os.environ.get('GH_HOST', 'github.com') != 'github.com':
        parser.error('Run as your ordinary user with GitHub.com authentication. Authorize system checks with sudo -v.')
    try:
        if args.rollback_foundation:
            host('rollback')
            print('Restored the previous host payload. Check bootc status separately before rebooting.')
            return
        update(GitHubClient(REPOSITORY), args.installed, stage=args.stage, check_staged=args.check_staged,
               iso=args.iso, replace=args.replace_system_manager, adopt=args.adopt_stable)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Finite update stopped. Do not reboot with an unverified deployment. {error}\n')


if __name__ == '__main__':
    main()
