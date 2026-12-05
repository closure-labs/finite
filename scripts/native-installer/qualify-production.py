#!/usr/bin/env python3
"""Install the exact production ISO in a capped guest and observe its sealed boot."""
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import socket
import subprocess
import sys
import time
from types import SimpleNamespace


HERE = Path(__file__).resolve().parent
ISO = runpy.run_path(str(HERE / 'qualify-iso.py'))
RECOVERY_KEY = rb'(?:[cbdefghijklnrtuv]{8}-){7}[cbdefghijklnrtuv]{8}'
# Boot status lines also name the systemd password agents. Match the request
# displayed to the operator, so a journal line can't cause key entry or failure.
UNLOCK_SCREEN = re.compile(r'\b(?:enter\s+(?:the\s+)?pass\s*(?:phrase|word)|'
                           r'(?:pass\s*(?:phrase|word)|recovery\s+key)\s+for\s+(?:disk|volume)|'
                           r'unlock\s+(?:the\s+)?(?:disk|volume))\b', re.IGNORECASE)
UNLOCK_FAILURE = re.compile(rb'Entering emergency mode|Timed out waiting for device /dev/gpt-auto-root',
                            re.IGNORECASE)
UNLOCK_DELAY_SECONDS = 55
LIVE_SHELL = rb'(?:bash|sh)-[0-9.]+# '
INSTALL_PROGRESS = re.compile(rb'\[([1-9][0-9]?)/([1-9][0-9]?)\] (.{1,120})')
INSTALL_FAILURE = re.compile(rb'Installation stopped: Step failed \((.{1,120})\) with exit status (-?[0-9]{1,3})\..*')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def grub_rescue(guest):
    # Use the exact ISO's own shim, GRUB, signed Fedora kernel and initrd.
    # The one-time live arguments route the rescue console to the guest UART.
    guest.expect(rb'Press enter to boot the selected OS')
    guest.send_bytes(b'c')
    guest.expect(rb'grub>')
    for command in (
            'search --no-floppy --label FINITE-INSTALL --set=root',
            'linux /images/pxeboot/vmlinuz root=live:CDLABEL=FINITE-INSTALL rd.live.image '
            'enforcing=0 finite.native-installer=1 systemd.unit=multi-user.target console=ttyS0,115200n8 '
            'rd.plymouth=0 plymouth.enable=0 systemd.mask=finite-native-installer.service '
            'systemd.mask=serial-getty@ttyS0.service systemd.debug_shell=ttyS0',
            'initrd /images/pxeboot/initrd.img'):
        guest.send(command)
        result = guest.expect(rb'grub>|error:')
        require(result.group() == b'grub>', 'Production ISO GRUB could not load the live environment')
    guest.send('boot')
    guest.expect(LIVE_SHELL)
    guest.send("stty -echo; printf '%s%s\\n' FINITE_PRODUCTION_ LIVE_READY")
    guest.expect(rb'FINITE_PRODUCTION_LIVE_READY')


def setup_observer(guest, password):
    # Finish the installer command before sending a shell command through the
    # same UART. Keep credentials on the private console, and report only
    # fixed checkpoints outside the private transcript.
    guest.expect(LIVE_SHELL, filter_kernel_messages=True, timeout=90)
    guest.send('mkdir -p /run/finite-observation && '
               'mount -o ro,noload,nodev,nosuid,noexec /dev/disk/by-id/virtio-FINITEOBSERVATION /run/finite-observation && '
               'cp /run/finite-observation/production-observer-setup.sh /run/finite-production-setup.sh && '
               'umount /run/finite-observation && bash /run/finite-production-setup.sh '
               "|| printf '%s%s\\n' FINITE_NATIVE_ 'FRESH_BOOT_FAILED observer bootstrap failed'")
    guest.expect(rb'FINITE_PRODUCTION_OBSERVER_UNLOCK\r*\n', filter_kernel_messages=True, timeout=90)
    guest.send(password)
    for stage, message, timeout in (
        (b'UNLOCKED', 'unlocked the disposable target', 120),
        (b'MOUNTED', 'mounted the installed deployment', 240),
        (b'CONFIGURED', 'configured the installed observer', 180),
        (b'READY', 'unmounted the target and closed its LUKS mapping', 180),
    ):
        guest.expect(rb'FINITE_PRODUCTION_OBSERVER_' + stage + rb'\r*\n',
                     filter_kernel_messages=True, timeout=timeout)
        print('Production observer: ' + message, flush=True)


def install(guest, password):
    guest.send('/usr/libexec/finite/finite-native-install install')
    guest.expect(rb'Finite native installer[^\r\n]*Secure Boot enabled', filter_kernel_messages=True, timeout=300)
    guest.expect(rb'Type the disk ID "virtio-FINITEQUALIFICATION" to continue:',
                 filter_kernel_messages=True, timeout=60)
    print('The normal installer verified its payload and selected the disposable disk', flush=True)
    guest.send('virtio-FINITEQUALIFICATION')
    guest.expect(rb'LUKS passphrase \(recovery fallback\):', filter_kernel_messages=True, timeout=60)
    guest.send(password)
    guest.expect(rb'Repeat the passphrase:', filter_kernel_messages=True, timeout=60)
    guest.send(password)
    print('The installer accepted interactive disk and passphrase confirmation', flush=True)
    recovery = guest.expect(RECOVERY_KEY, filter_kernel_messages=True).group().decode('ascii')
    guest.expect(rb'Installation complete\.')
    print('Exact ISO completed installation and generated a recovery key', flush=True)
    setup_observer(guest, password)
    guest.send('systemctl --no-block poweroff')
    guest.shutdown()
    return recovery


def installer_diagnostics(transcript):
    # Only describe stages present in the trusted plan. The private transcript
    # contains a generated recovery key and must never be retained here.
    plan = runpy.run_path(str(HERE / 'finite-native-install'))['plan']
    steps = plan(SimpleNamespace(path='/dev/vda'), {'sourceImgref': '', 'targetImgref': ''})
    stage = None
    for raw_line in transcript:
        line = raw_line.rstrip(b'\r\n')
        if line.startswith(b'Installation complete.'):
            return {'phase': 'setup installed observer'}
        progress = INSTALL_PROGRESS.fullmatch(line)
        if progress:
            index, total = map(int, progress.group(1, 2))
            if total == len(steps) and 1 <= index <= total:
                description = steps[index - 1].description
                if progress[3] == description.encode():
                    stage = {'phase': 'install', 'step': index, 'totalSteps': total, 'description': description}
        failure = INSTALL_FAILURE.fullmatch(line)
        if failure and stage and failure[1] == stage['description'].encode():
            return {**stage, 'exitStatus': int(failure[2])}
    return stage or {'phase': 'start installer'}


def qmp_command(channel, command, **arguments):
    channel.write(json.dumps({'execute': command, 'arguments': arguments}).encode() + b'\n')
    channel.flush()
    for response in channel:
        message = json.loads(response)
        if 'return' in message:
            return message['return']
        if 'error' in message:
            raise RuntimeError(f'QEMU monitor rejected {command}')
    raise RuntimeError(f'QEMU monitor closed during {command}')


def unlock(guest, monitor, screenshot, recovery, *, wait_seconds=0, mode=None):
    deadline = min(guest.deadline, time.monotonic() + 300)
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(10)
        while not monitor.is_socket() and time.monotonic() < deadline:
            if not guest.read_console(0.25):
                raise RuntimeError('QEMU stopped before opening its local monitor')
        require(monitor.is_socket(), 'Timed out waiting for the local QEMU monitor')
        connection.connect(str(monitor))
        with connection.makefile('rwb') as channel:
            require('QMP' in json.loads(channel.readline()), 'Invalid QEMU monitor greeting')
            qmp_command(channel, 'qmp_capabilities')
            if mode == 'details':
                wait_for_unlock_screen(guest, channel, screenshot.with_name('before-escape.ppm'),
                                       deadline, 0, layout='graphical')
                qmp_command(channel, 'send-key', keys=[{'type': 'qcode', 'data': 'esc'}])
            wait_for_unlock_screen(guest, channel, screenshot, deadline, wait_seconds, layout=mode)
            for key in [*recovery, 'ret']:
                qmp_command(channel, 'send-key', **{
                    'hold-time': 30, 'keys': [{'type': 'qcode', 'data': 'minus' if key == '-' else key}],
                })
                time.sleep(0.08)


def prompt_in_layout(screenshot, ocr, layout):
    # QMP screendump writes a binary PPM with the pixel dimensions on line two.
    with screenshot.open('rb') as image:
        if image.readline().strip() != b'P6':
            raise ValueError('QMP screendump is not a binary PPM')
        width, height = map(int, image.readline().split())
    lines = {}
    for word in csv.DictReader(io.StringIO(ocr), delimiter='\t'):
        if word['level'] == '5' and word['text'].strip():
            key = tuple(word[field] for field in ('block_num', 'par_num', 'line_num'))
            lines.setdefault(key, []).append(word)
    text_lines = [' '.join(word['text'] for word in words) for words in lines.values()]
    require(not UNLOCK_FAILURE.search('\n'.join(text_lines).encode()),
            'The native boot reached emergency mode or timed out before unlocking root')
    for words, line in zip(lines.values(), text_lines, strict=True):
        if not UNLOCK_SCREEN.search(line):
            continue
        left = min(int(word['left']) for word in words)
        right = max(int(word['left']) + int(word['width']) for word in words)
        top = min(int(word['top']) for word in words)
        if layout == 'graphical' and 0.35 * width <= (left + right) / 2 <= 0.65 * width and (
                0.2 * height <= top <= 0.8 * height and left >= 0.08 * width):
            return True
        if layout == 'details' and left < 0.08 * width:
            return True
    return False


def wait_for_unlock_screen(guest, channel, screenshot, deadline, wait_seconds, *, layout=None):
    # Delay entry from the first visible prompt, then require the prompt to
    # still be on screen. A short root-device timeout can kill the boot while
    # the password agent is still waiting for input.
    first_seen = None
    while time.monotonic() < deadline:
        guest.check_failure()
        require(not UNLOCK_FAILURE.search(guest.output),
                'The native boot reached emergency mode or timed out before unlocking root')
        qmp_command(channel, 'screendump', filename=str(screenshot))
        ocr = ['tesseract', str(screenshot), 'stdout', '--psm', '11']
        if layout:
            ocr.append('tsv')
        screen = subprocess.check_output(ocr,
                                         text=True, stderr=subprocess.DEVNULL, timeout=15,
                                         env={**os.environ, 'OMP_THREAD_LIMIT': '1'})
        visible = prompt_in_layout(screenshot, screen, layout) if layout else UNLOCK_SCREEN.search(screen)
        if layout == 'graphical' and not visible:
            require(not prompt_in_layout(screenshot, screen, 'details'),
                    'The unlock prompt appeared in details mode before Escape')
        if visible:
            now = time.monotonic()
            if first_seen is None:
                first_seen = now
            if now - first_seen >= wait_seconds:
                return
        if not guest.read_console(2):
            raise RuntimeError('QEMU stopped while waiting for the LUKS prompt')
    raise RuntimeError(f'Timed out waiting for the {layout or "visible"} LUKS prompt on the guest display')


def graphical_display(command):
    # The legacy UART makes Plymouth choose its details view. The separate
    # virtio channel still carries the guest's boot evidence.
    display_boot = command.copy()
    display_boot[display_boot.index('-serial') + 1] = 'none'
    return [*display_boot, '-vga', 'std']


def graphical_guest(command, state, evidence, mode, passphrase):
    monitor = state / f'{mode}.sock'
    boot = [*graphical_display(command), '-qmp', f'unix:{monitor},server=on,wait=off',
            '-smbios', f'type=1,serial=finite-graphical-{mode}']
    with (evidence / f'{mode}-qemu.log').open('xb') as log, ISO['Guest'](boot, log, 900) as guest:
        unlock(guest, monitor, evidence / f'{mode}-prompt.ppm', passphrase,
               wait_seconds=UNLOCK_DELAY_SECONDS, mode=mode)
        facts = guest.record('FINITE_NATIVE_FRESH_BOOT')
        guest.shutdown()
    require(facts.get('unlockAgent') == 'systemd-ask-password-plymouth.service',
            f'{mode}: Plymouth did not handle the encrypted-root prompt')
    require(facts.get('displayManagerActive') is True, f'{mode}: display-manager startup was not verified')
    return facts


def qualify_graphical_boots(command, state, evidence, recovery, proof, baseline):
    boot_ids = {baseline['bootId']}
    observed = {}
    for mode in ('graphical', 'details'):
        print(f'Checking the production UKI with Plymouth in {mode} mode', flush=True)
        facts = graphical_guest(command, state, evidence, mode, recovery)
        ISO['validate_boot_facts'](facts, proof)
        require(facts['installedUkiSha256'] == baseline['installedUkiSha256'] and facts['bootId'] not in boot_ids,
                f'{mode}: expected a distinct boot of the same production UKI')
        boot_ids.add(facts['bootId'])
        observed[mode] = facts
    return observed


def deployment_identity(proof):
    return {'imageDigest': proof['image'].split('@', 1)[1], 'verity': proof['bootableRootDigest']}


def qualify_publication_lifecycle(args, state, command, recovery, proof, fresh):
    predecessor = json.loads(args.predecessor_proof.read_text())
    require(predecessor.get('profile') == proof['profile']
            and predecessor.get('bootCertificateDerSha256') == proof['bootCertificateDerSha256']
            and predecessor['bootableRootDigest'] != proof['bootableRootDigest'],
            'The verified public predecessor must use the same profile and production boot certificate')
    observed = {}
    boot_ids = {fresh['bootId']}
    persistence = {'/etc/finite-validation-persistence', '/var/lib/finite-validation-persistence'}
    if proof['profile'] == 'finite-native':
        persistence.add('/nix/.finite-validation-persistence')
    phases = (
        ('stage-predecessor', proof, ('predecessor', args.predecessor_archive, predecessor)),
        ('stage-candidate', predecessor, ('candidate', args.candidate_archive, proof)),
        ('rollback', proof, None),
        ('restored', predecessor, None),
    )
    for phase, expected, transition in phases:
        print(f'{proof["profile"]}: observing exact production lifecycle phase {phase}', flush=True)
        monitor = state / f'{phase}.sock'
        # This is the first boot of the upgraded candidate. Reuse it to observe
        # the normal graphical prompt before asking bootc to roll back.
        graphical_upgrade = args.graphical_unlock and phase == 'rollback'
        hardware = graphical_display(command) if graphical_upgrade else command
        serial = 'finite-production-lifecycle-' + phase + ('-graphical' if graphical_upgrade else '')
        boot = [*hardware, '-smbios', f'type=1,serial={serial}',
                '-qmp', f'unix:{monitor},server=on,wait=off']
        if transition:
            name, archive, update = transition
            require(ISO['file_sha256'](archive) == update['archiveSha256'],
                    'Lifecycle media differs from its independently verified OCI archive')
            inputs = state / f'{name}-inputs'
            inputs.mkdir()
            (inputs / 'update.oci.tar').hardlink_to(archive)
            (inputs / 'update.json').write_text(json.dumps({'archiveSha256': update['archiveSha256'],
                'booted': deployment_identity(expected), 'target': deployment_identity(update)}))
            media = state / f'{name}.raw'
            ISO['prepare_readonly_inputs'](media, inputs, archive.stat().st_size)
            boot += ['-drive', f'if=none,id=update,format=raw,readonly=on,file={media}',
                     '-device', 'virtio-blk-pci,drive=update,serial=FINITEUPDATE']
        with (args.evidence / f'production-{phase}.log').open('xb') as log, ISO['Guest'](
                boot, log, 2400 if transition else 900) as guest:
            if graphical_upgrade:
                unlock(guest, monitor, args.evidence / 'upgraded-graphical-prompt.ppm', recovery, mode='graphical')
            else:
                unlock(guest, monitor, state / f'{phase}.ppm', recovery)
            facts = guest.record('FINITE_NATIVE_FRESH_BOOT')
            if graphical_upgrade:
                require(facts.get('unlockAgent') == 'systemd-ask-password-plymouth.service'
                        and facts.get('displayManagerActive') is True,
                        'Upgraded candidate did not complete graphical unlock and reach its display manager')
            ISO['validate_boot_facts'](facts, expected)
            require(facts['installedUkiSha256'] in {uki['sha256'] for uki in expected['ukis']}
                    and facts['bootId'] not in boot_ids, f'{phase}: different UKI or repeated boot')
            if phase != 'stage-predecessor':
                require(set(facts['persistence']) == persistence
                        and all(facts['persistence'].values()), f'{phase}: persistence differs')
            if transition or phase == 'rollback':
                receipt = guest.record('FINITE_NATIVE_TRANSITION')
                require(receipt['phase'] == phase, f'{phase}: incorrect bootc transition')
                if transition:
                    staged = receipt['status'].get('staged') or {}
                    target = deployment_identity(update)
                    require(staged, f'{phase}: bootc switch returned success but staged no deployment '
                            f'for {target["imageDigest"]}')
                    staged_verity = (staged.get('composefs') or {}).get('verity')
                    staged_digest = (staged.get('image') or {}).get('imageDigest')
                    require(staged_verity == target['verity'] and staged_digest == target['imageDigest'],
                            f'{phase}: expected staged image {target["imageDigest"]} with ComposeFS root '
                            f'{target["verity"]}, got image {staged_digest} with root {staged_verity}')
            require(guest.record('FINITE_NATIVE_SHUTDOWN')['phase'] == phase, f'{phase}: shutdown differs')
            guest.shutdown()
        if transition:
            media.unlink()
        boot_ids.add(facts['bootId'])
        observed[phase] = facts
    return {'schema': 1, 'image': proof['image'], 'predecessor': predecessor,
            'switchAccepted': True, 'rollbackAccepted': True,
            'boots': {'predecessor': observed['stage-candidate'],
                      'candidate': observed['rollback'], 'rollback': observed['restored']}}


def qualify(args):
    require(os.environ.get('GITHUB_ACTIONS') == 'true'
            and os.environ.get('GITHUB_WORKFLOW_REF') == 'closure-labs/finite/.github/workflows/build.yml@refs/heads/main',
            'Production VM qualification requires the reviewed hosted workflow')
    proof = json.loads(args.production_input.read_bytes())
    iso = args.iso.resolve(strict=True)
    metadata = iso.parent / 'installation.json'
    record = json.loads(metadata.read_bytes())
    certificate = subprocess.check_output(['openssl', 'x509', '-in', args.certificate, '-outform', 'DER'], timeout=30)
    require(proof['sourceRevision'] == record['finiteRevision'] == os.environ['GITHUB_SHA']
            and record['validationOnly'] is False and not record.get('migrationRehearsal', False)
            and record['payload'] == proof['image']
            and record['payloadTag'] == 'ghcr.io/closure-labs/finite:' + proof['profile']
            and hashlib.sha256(certificate).hexdigest() == proof['bootCertificateDerSha256'],
            'Production ISO metadata does not match the independently checked production input')
    iso_hash = ISO['file_sha256'](iso)
    sums = (iso.parent / 'SHA256SUMS').read_text().splitlines()
    require(f'{iso_hash}  {iso.name}' in sums
            and f'{ISO["file_sha256"](metadata)}  installation.json' in sums, 'Production ISO checksums differ')
    require(os.access('/dev/kvm', os.R_OK | os.W_OK), 'KVM is unavailable on the qualification runner')
    state = args.state.resolve()
    state.mkdir(mode=0o700)
    inputs = state / 'observer'
    inputs.mkdir()
    for name in ('production-observer-setup.sh', 'validation-guest.py', 'validation-guest.service', 'serial_records.py'):
        shutil.copyfile(HERE / name, inputs / name)
    observer = state / 'observer.raw'
    ISO['prepare_readonly_inputs'](observer, inputs, 0)
    firmware = Path(os.environ['FINITE_VM_FIRMWARE_DIR'])
    variables, disk = state / 'vars.fd', state / 'target.qcow2'
    guid = ISO['MOK_GUID']
    subprocess.run(['virt-fw-vars', '--input', firmware / 'OVMF_VARS_4M.ms.fd', '--output', variables,
                    '--add-mok', guid, args.certificate, '--add-mok', guid, args.module_certificate],
                   check=True, timeout=30)
    subprocess.run(['qemu-img', 'create', '-f', 'qcow2', disk, '64G'], check=True, timeout=30)
    command = ISO['qemu_arguments'](firmware, variables, disk, ISO['DISK_SERIAL'])
    setup = [*command, *ISO['install_media'](iso), '-smbios', 'type=1,serial=finite-production-install',
             '-drive', f'if=none,id=observation,format=raw,file={observer},readonly=on',
             '-device', 'virtio-blk-pci,drive=observation,serial=FINITEOBSERVATION']
    password = secrets.token_hex(16)
    # The default installer prints its generated key. Keep this transcript in
    # the private VM scratch area, outside both retained Actions artifacts.
    with (state / 'live-serial.log').open('xb') as log:
        with ISO['Guest'](setup, log, 2400) as guest:
            try:
                grub_rescue(guest)
            finally:
                # Copy only the transcript that precedes the generated LUKS key.
                shutil.copyfile(log.name, args.evidence / 'live-preinstall-serial.log')
            print('The ISO shim and GRUB reached the live installer console', flush=True)
            try:
                recovery = install(guest, password)
            except RuntimeError:
                with Path(log.name).open('rb') as transcript:
                    diagnostics = installer_diagnostics(transcript)
                report = json.dumps(diagnostics)
                (args.evidence / 'installer-diagnostics.json').write_text(report + '\n')
                print('Native installer checkpoint ' + report, flush=True)
                raise
    print('Booting the installed production UKI with its generated recovery key', flush=True)
    monitor = state / 'qmp.sock'
    boot = [*command, '-smbios', 'type=1,serial=finite-production-boot', '-qmp', f'unix:{monitor},server=on,wait=off']
    with (args.evidence / 'production-boot-serial.log').open('xb') as log:
        with ISO['Guest'](boot, log, 900) as guest:
            unlock(guest, monitor, state / 'screen.ppm', recovery, wait_seconds=UNLOCK_DELAY_SECONDS)
            facts = guest.record('FINITE_NATIVE_FRESH_BOOT')
            guest.shutdown()
    ISO['validate_boot_facts'](facts, proof)
    require(facts['installedUkiSha256'] in {uki['sha256'] for uki in proof['ukis']},
            'Running UKI bytes differ from the independently verified production UKIs')
    report = {'schema': 1, 'scope': 'production candidate and fresh encrypted installation',
              'validationOnly': False, 'image': proof['image'], 'sourceRevision': proof['sourceRevision'],
              'isoSha256': iso_hash, 'freshAccepted': True, 'recoveryKeyUnlock': True,
              'unlockPromptDelaySeconds': UNLOCK_DELAY_SECONDS,
              'bootCertificateDerSha256': proof['bootCertificateDerSha256'], 'vcpu': 2,
              'memoryMiB': ISO['MEMORY_MIB'], 'hostReserveMiB': ISO['RESERVE_MIB'], **facts}
    if args.graphical_unlock:
        report['graphicalUnlockBoots'] = qualify_graphical_boots(command, state, args.evidence, recovery, proof, facts)
    if any((args.candidate_archive, args.predecessor_archive, args.predecessor_proof)):
        require(all((args.candidate_archive, args.predecessor_archive, args.predecessor_proof)),
                'Production lifecycle requires both exact archives and the predecessor proof')
        lifecycle = qualify_publication_lifecycle(args, state, command, recovery, proof, facts)
        (args.evidence / 'production-lifecycle.json').write_text(json.dumps(lifecycle, indent=2) + '\n')
    (args.evidence / 'production-acceptance.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('iso', 'production-input', 'certificate', 'module-certificate', 'state', 'evidence'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--graphical-unlock', action='store_true')
    for name in ('candidate-archive', 'predecessor-archive', 'predecessor-proof'):
        parser.add_argument('--' + name, type=Path)
    try:
        qualify(parser.parse_args())
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'Exact production qualification stopped: {error}')
