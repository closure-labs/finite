"""Prove a pinned Dakota image or pinned VM tools are ready for review."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

from prepare import load, replace, run, section

CAMERA = 'scripts/dakota/xps9350-webcam/'
LIB = '/usr/lib/x86_64-linux-gnu'
OLD_CAMERA = '9afb50fe1a932cba63357807a3f334e290d02387e1df9118135c91b61f3279de'
OLD_BASE = '91a44e54c2187412d8f348f5ba1590b9055ea0108c1d57f76e2adfe549ec54ff'
OLD_VERSION = 'v0.8.0+finite-stop29065'
LAUNCHER = 'scripts/dakota/tpm-qemu.py'


def stock_image(image, script):
    return run('podman', 'run', '--rm', '--pull=never', '--network=none', '--read-only', '--cap-drop=all',
               '--security-opt=no-new-privileges', '-i', '--entrypoint', '/usr/bin/bash', image, '-s', '--', LIB,
               data=script)


def use_stock_camera(camera, base, version):
    if (not all(re.fullmatch('[0-9a-f]{64}', value) for value in (camera, base)) or
            not re.fullmatch(r'v0\.8\.[0-9]+[a-zA-Z0-9.+~-]*', version) or 'finite' in version):
        raise ValueError('Unexpected stock camera identity')
    build, check, install, prepare, docs = [CAMERA + name for name in (
        'ci-libcamera.sh', 'ci-libcamera-check.sh', 'install.sh', 'prepare-webcam', 'README.md')]
    phase = 'scripts/dakota/qualify-iso-phase.sh'
    replace(build, 'Check the rebuilt library', 'Check the stock library')
    section(build, 'built=$(nix build', 'id=$(podman pull', '')
    replace(build, '[[ $id =~ ^[0-9a-f]{64}$ ]]', '''[[ $id =~ ^[0-9a-f]{64}$ ]]
podman run --rm --pull=never --network=none --read-only --cap-drop=all \\
    --security-opt=no-new-privileges --entrypoint /usr/bin/cat "$id" \\
    "/usr/lib/x86_64-linux-gnu/$soname" > "$work/$soname"''')
    for path in (check, install):
        replace(path, OLD_CAMERA, camera)
        replace(path, OLD_BASE, base)
    for path in (check, phase, docs):
        replace(path, OLD_VERSION, version)
    replace(install, '    # Check the patch without running a supplied shared object as root.',
            '    cmp -- "$stage/libcamera.so.0.8" "$libdir/libcamera.so.0.8" || die "expected stock libcamera"')
    replace(prepare, 'system_lib=/usr/lib/x86_64-linux-gnu\n', '')
    section(prepare, '# The patched SONAME', 'if [[ ! -d /sys/module/intel_cvs ]]; then',
            '# Remove the former WirePlumber override, including on upgraded systems.\nclear_override\n\n')
    replace(docs, 'patched libcamera', 'stock libcamera')
    section(docs, '- `ci-libcamera.nix`', '- `camera-signing.py`',
            '- `ci-libcamera.sh` checks the stock library from the verified base, including\n'
            '  its ABI, dependencies, relocations and pending-request stop fix.\n')
    section(docs, ' Retire the library override', '\n\n## Optional local override', '')
    section(docs, 'Build the camera library', 'sudo bash install.sh',
            'Use the exact stock library from this deployment.\n\n```sh\n'
            'cp /usr/lib/x86_64-linux-gnu/libcamera.so.0.8 out/\n')
    section(docs, 'WirePlumber uses the patched library', 'The OV02C10',
            'WirePlumber uses the system library without an override. ')
    replace(docs, 'finite-stop29065|Using tuning file', 'libcamera version|Using tuning file')
    return [build, check, install, prepare, phase, docs]


def camera_candidate():
    if OLD_VERSION not in Path(CAMERA + 'ci-libcamera-check.sh').read_text():
        return
    pin = load('sources/dakota.json')
    if pin['image'] != 'ghcr.io/projectbluefin/dakota' or not re.fullmatch('sha256:[0-9a-f]{64}', pin['digest']):
        raise ValueError('Expected a digest-pinned Dakota image')
    image = run('podman', 'pull', '--quiet', 'docker://' + pin['image'] + '@' + pin['digest'], timeout=1800)
    if not re.fullmatch('[0-9a-f]{64}', image):
        raise ValueError('Unexpected Dakota image ID')
    output = stock_image(image, '''set -euo pipefail
cd "$1"
sha256sum libcamera.so.0.8 libcamera-base.so.0.8
/usr/bin/cam --version
''')
    camera, base, version = output.splitlines()
    if camera.split()[0] == OLD_CAMERA:
        print('The pinned image still has the pre-fix library')
        return
    files = use_stock_camera(camera.split()[0], base.split()[0], version.removeprefix('libcamera version '))
    for path in files[:-1]:
        run('bash', '-n', path)
    # Existing checks include nm, ldd -r, exact SONAME and both installed
    # digests. A new SONAME needs a separately reviewed kit migration.
    print(pin['digest'], output)
    print(stock_image(image, Path(CAMERA + 'ci-libcamera-check.sh').read_text()))
    run(sys.executable, '-I', 'tests/dakota/iso-installer.py', 'Installer.test_webcam_driver_selection_without_hardware')
    return files


def unfilter_tpm():
    test = 'tests/dakota/tpm-qemu.py'
    providers = 'tests/dakota/uki-providers.py'
    docs = 'docs/dakota-physical-pilot.md'
    section(LAUNCHER, '"""Start a TPM-equipped', '    os.execvp(',
            '"""Start a TPM-equipped Dakota test VM with the default QEMU event loop."""\n'
            'import os\nimport sys\n\n\ndef main(arguments):\n')
    section(test, '    # Start the main loop', '    command =', '')
    section(test, '            if filters(proc)', '            qemu.communicate(',
            "            if filters(proc) != filters(Path('/proc/self')):\n"
            "                raise RuntimeError('Unexpected QEMU process filter')\n")
    replace(test, 'import os\n', '')
    replace(test, 'Verified the Dakota QEMU process filter and epoll fallback',
            'Verified the default Dakota QEMU launcher')
    replace(providers, 'import errno\n', '')
    section(providers, '    def test_qemu_filter_only', '            execute.assert_called_once_with(',
            """    def test_qemu_uses_default_event_loop(self):
        with patch.dict(sys.modules, seccomp=None), patch.object(os, 'execvp') as execute:
            launch = runpy.run_path(str(ROOT / 'scripts/dakota/tpm-qemu.py'))['main']
            args = ['-tpmdev', 'emulator,id=tpm0,chardev=chrtpm', '-device', 'tpm-tis,tpmdev=tpm0']
            launch(args)
""")
    replace(providers, 'test_filtered_signed_boot_still_requires_pcr11', 'test_signed_boot_still_requires_pcr11')
    section(docs, 'Both stock and Foundation UKI jobs verify QEMU', 'On the first installed boot,',
            'Both stock and Foundation UKI jobs use the default QEMU event loop for TPM boots.\n'
            'The launcher checks still run before guest qualification. Recovery boots omit the TPM.\n\n')
    return [LAUNCHER, test, providers, docs]


@contextmanager
def process(command, **kwargs):
    with subprocess.Popen(command, **kwargs) as child:
        try:
            yield child
        finally:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()


def boot_tpm(env, work):
    firmware = Path(env['FINITE_VM_FIRMWARE_DIR'])
    variables = shutil.copyfile(firmware / 'OVMF_VARS_4M.ms.fd', work / 'vars.fd')
    code = firmware / 'OVMF_CODE_4M.secboot.fd'
    state, sock, log = work / 'state', work / 'tpm.sock', work / 'swtpm.log'
    state.mkdir()
    # Keep all TPM state disposable. Require a measured boot command in
    # addition to forward firmware progress, not merely a live QMP monitor.
    with process(['swtpm', 'socket', '--tpm2', '--tpmstate', f'dir={state}', '--ctrl',
                  f'type=unixio,path={sock}', '--flags', 'not-need-init', '--log', f'file={log},level=5'],
                 env=env) as daemon:
        deadline = time.monotonic() + 10
        while not sock.is_socket():
            if daemon.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError('Disposable TPM failed to start')
            time.sleep(0.1)
        accel = 'kvm' if os.access('/dev/kvm', os.R_OK | os.W_OK) else 'tcg'
        command = ['/usr/bin/python3', '-I', LAUNCHER, '-machine', f'q35,accel={accel},smm=on',
                   '-m', '512', '-nographic', '-monitor', 'none', '-nic', 'none', '-no-reboot',
                   '-drive', f'if=pflash,format=raw,unit=0,file={code},readonly=on',
                   '-drive', f'if=pflash,format=raw,unit=1,file={variables}',
                   '-chardev', f'socket,id=chrtpm,path={sock}', '-tpmdev', 'emulator,id=tpm0,chardev=chrtpm',
                   '-device', 'tpm-tis,tpmdev=tpm0']
        console = work / 'boot.log'
        with console.open('wb') as output, process(command, env=env, stdout=output, stderr=output) as qemu:
            deadline = time.monotonic() + 90
            while qemu.poll() is None and time.monotonic() < deadline:
                text = console.read_bytes()
                if b'BdsDxe:' in text or b'No bootable' in text:
                    if not any('io_uring' in os.readlink(fd) for fd in Path(f'/proc/{qemu.pid}/fd').iterdir()):
                        raise RuntimeError('Runner did not exercise io_uring')
                    # TPM2_CC_PCR_Extend is 0x00000182 in the TPM packet.
                    if not re.search(r'(?i)\b80 02 00 00 .. .. 00 00 01 82\b', log.read_text()):
                        raise RuntimeError('No TPM2 PCR extension observed')
                    return
                time.sleep(0.5)
        raise RuntimeError('TPM firmware boot failed or timed out')


def tpm_candidate():
    if 'io_uring_setup' not in Path(LAUNCHER).read_text():
        return
    tools = runpy.run_path('scripts/ci/vm_tools.py')
    env = tools['provision']('nix')
    identity = tools['identity'](env)
    print(json.dumps(identity['executables']['qemu-system-x86_64']))
    files = unfilter_tpm()
    run(sys.executable, '-I', files[2])
    print(run('/usr/bin/python3', '-I', files[1], env=env))
    for attempt in range(5):
        with tempfile.TemporaryDirectory() as directory:
            boot_tpm(env, Path(directory))
            print('Measured firmware boot passed', attempt + 1)
    return files


def candidate(identifier):
    ref, state, recipe = {
        'finite-camera': ('patchwork:29065', 'MERGED', camera_candidate),
        'finite-tpm': ('gitlab:qemu-project/qemu#4581', 'CLOSED', tpm_candidate),
    }[identifier]
    record = json.loads(os.environ['WATCH_RECORD'])
    if record['id'] != identifier or record['eligible'] is not True:
        raise ValueError('Mismatched upstream record')
    if [item['status'] for item in record['evidence'] if item['ref'] == ref] != [state]:
        raise ValueError('Missing or ambiguous upstream evidence')
    return recipe()
