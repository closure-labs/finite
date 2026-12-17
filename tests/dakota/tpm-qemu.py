"""Check the shared TPM launcher on each stock and UKI runner."""
import json
import os
from pathlib import Path
import runpy
import select
import subprocess

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = runpy.run_path(str(ROOT / 'scripts/dakota/qualify-dakota-iso.py'))['TPM_QEMU']


def filters(proc):
    lines = (proc / 'status').read_text().splitlines()
    return int(next(line.split()[1] for line in lines if line.startswith('Seccomp_filters:')))


def main():
    # Start the main loop with no guest, disk or network. The launcher must
    # add a filter even on runners that already restrict io_uring.
    command = [*LAUNCHER, '-machine', 'none', '-nodefaults', '-nic', 'none',
               '-display', 'none', '-S', '-qmp', 'stdio']
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as qemu:
        try:
            if not select.select([qemu.stdout], [], [], 15)[0]:
                raise RuntimeError('Timed out starting the Dakota QEMU monitor')
            greeting = qemu.stdout.readline()
            if not greeting or 'QMP' not in json.loads(greeting):
                raise RuntimeError('The Dakota QEMU monitor did not start')
            proc = Path('/proc') / str(qemu.pid)
            if filters(proc) <= filters(Path('/proc/self')):
                raise RuntimeError('Missing QEMU process filter')
            descriptors = {os.readlink(fd) for fd in (proc / 'fd').iterdir()}
            if any('io_uring' in target for target in descriptors) or 'anon_inode:[eventpoll]' not in descriptors:
                raise RuntimeError('Expected QEMU to use epoll without io_uring')
            qemu.communicate(b'{"execute":"qmp_capabilities"}\n{"execute":"quit"}\n', timeout=10)
            if qemu.returncode:
                raise RuntimeError('The Dakota QEMU monitor failed to shut down')
            print('Verified the Dakota QEMU process filter and epoll fallback')
        finally:
            if qemu.poll() is None:
                qemu.kill()


if __name__ == '__main__':
    main()
