#!/usr/bin/env python3
"""Shared KVM guest helpers for GNOME and native production qualification."""
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time

from serial_records import EVIDENCE_NAME, MAX_RECORD_BYTES

MEMORY_MIB = 3072
RESERVE_MIB = 3072
DISK_SERIAL = 'FINITEQUALIFICATION'
MOK_GUID = '605dab50-e046-4300-abb6-3dd810dd8b23'
GUEST_FAILURE = re.compile(rb'(?:Installation stopped:|Kernel panic|FINITE_NATIVE_FRESH_BOOT_FAILED|'
                           rb'FINITE_MIGRATION_FAILED)[^\r\n]*\r*\n')
KERNEL_MESSAGE = re.compile(rb'\[ *\d+\.\d{6}\] [^\r\n]*\r?\n')


def available_mib():
    return next(int(line.split()[1]) // 1024 for line in Path('/proc/meminfo').read_text().splitlines()
                if line.startswith('MemAvailable:'))


def file_sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def install_media(iso, *, prioritize=True):
    # The hybrid ISO includes a GPT ESP for disk/USB boot. OVMF's optical
    # path failed to read GRUB from the larger development ISO.
    device = 'virtio-blk-pci,drive=media,serial=FINITEINSTALLMEDIA'
    if prioritize:
        device += ',bootindex=1'
    return ['-drive', f'if=none,id=media,format=raw,readonly=on,file={iso}',
            '-device', device]


def qemu_arguments(firmware, vars_file, disk, disk_serial):
    return ['-enable-kvm', '-machine', 'q35,smm=on', '-cpu', 'host', '-smp', '2',
            '-m', str(MEMORY_MIB), '-display', 'none', '-serial', 'stdio', '-monitor', 'none',
            '-no-reboot', '-nic', 'none',
            '-global', 'driver=cfi.pflash01,property=secure,value=on',
            '-drive', f'if=pflash,format=raw,readonly=on,file={firmware / "OVMF_CODE_4M.secboot.fd"}',
            '-drive', f'if=pflash,format=raw,file={vars_file}',
            '-drive', f'if=none,id=target,format=qcow2,file={disk}',
            '-device', f'virtio-blk-pci,drive=target,serial={disk_serial}']


def prepare_readonly_inputs(media, directory, capacity):
    with media.open('xb') as stream:
        stream.truncate(capacity + 512 * 1024**2)
    subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-d', directory, media], check=True, timeout=900)


class Guest:
    def __init__(self, arguments, log, timeout, *, launcher=('qemu-system-x86_64',)):
        if available_mib() < MEMORY_MIB + RESERVE_MIB:
            raise RuntimeError('Host lacks the 3 GiB guest budget plus 3 GiB reserve')
        self.deadline = time.monotonic() + timeout
        self.output = b''
        self.log = log
        record_path = Path(log.name).with_suffix('.records.jsonl')
        with record_path.open('xb'):
            pass
        channel = ['-chardev', f'file,id=finite-evidence,path={record_path}',
                   '-device', 'virtio-serial-pci,id=finite-evidence-bus',
                   '-device', f'virtserialport,bus=finite-evidence-bus.0,chardev=finite-evidence,name={EVIDENCE_NAME}']
        self.process = subprocess.Popen(['nice', '-n', '19', *launcher, *arguments, *channel],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.records = record_path.open('rb')
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=15)
        finally:
            self.selector.close()
            self.records.close()
            self.process.stdin.close()
            self.process.stdout.close()

    def read_console(self, timeout):
        if available_mib() < RESERVE_MIB:
            raise RuntimeError('Host fell below the 3 GiB available-memory reserve')
        if self.selector.select(timeout=timeout):
            data = os.read(self.process.stdout.fileno(), 65536)
            if not data:
                return False
            self.log.write(data)
            self.log.flush()
            self.output = (self.output + data)[-262144:]
        return True

    def check_failure(self):
        if GUEST_FAILURE.search(self.output):
            raise RuntimeError('Guest reported a failure. See the serial log.')

    def expect(self, expression, *, filter_kernel_messages=False, timeout=None):
        deadline = self.deadline if timeout is None else min(self.deadline, time.monotonic() + timeout)
        while time.monotonic() < deadline:
            output = self.output
            if filter_kernel_messages:
                # printk can interrupt a prompt mid-word. Keep the saved raw
                # UART transcript and check it for fatal lines before acting.
                output = KERNEL_MESSAGE.sub(b'', output)
            match = re.search(expression, output)
            if match:
                if filter_kernel_messages:
                    self.check_failure()
                self.output = output[match.end():]
                return match
            self.check_failure()
            if not self.read_console(timeout=1):
                raise RuntimeError('QEMU exited while waiting for guest output: ' + repr(expression))
        raise RuntimeError('Timed out waiting for guest output: ' + repr(expression))

    def expect_unlock(self):
        return self.expect(rb'(?i)(?:please )?(?:enter passphrase|password for|unlock disk)[^\r\n]{0,200}:',
                           filter_kernel_messages=True)

    def send(self, value):
        self.send_bytes(value.encode() + b'\r')

    def send_bytes(self, value):
        self.process.stdin.write(value)
        self.process.stdin.flush()

    def record(self, marker, *, timeout=None):
        payload = bytearray()
        console_open = True
        deadline = self.deadline if timeout is None else min(self.deadline, time.monotonic() + timeout)
        while time.monotonic() < deadline:
            chunk = self.records.readline(MAX_RECORD_BYTES + 1 - len(payload))
            payload.extend(chunk)
            if len(payload) > MAX_RECORD_BYTES:
                raise ValueError('VM evidence record exceeds 64 KiB')
            if chunk.endswith(b'\n'):
                receipt = json.loads(payload)
                if receipt['marker'] != marker or not isinstance(receipt['value'], dict):
                    raise ValueError('Unexpected VM evidence record while waiting for ' + marker)
                return receipt['value']
            self.check_failure()
            if not console_open:
                raise RuntimeError('QEMU exited while waiting for VM evidence: ' + marker)
            console_open = self.read_console(timeout=0.25)
        raise RuntimeError('Timed out waiting for VM evidence: ' + marker)

    def shutdown(self):
        while time.monotonic() < self.deadline:
            if not self.read_console(timeout=1):
                if self.process.wait(timeout=10) != 0:
                    raise RuntimeError('QEMU exited unsuccessfully after shutdown')
                return
        raise RuntimeError('Timed out waiting for clean guest shutdown')


def validate_boot_facts(facts, seal):
    zfs_provided = facts.get('zfsProvided')
    expected_modules = ['zfs', 'v4l2loopback'] if zfs_provided else ['v4l2loopback']
    if (facts['profile'] != seal['profile'] or facts['bootableRootDigest'] != seal['bootableRootDigest']
            or any(facts.get(key) is not True for key in (
                'secureBoot', 'selinuxEnforcing', 'encryptedRoot', 'efiUpdaterSucceeded'))
            or type(zfs_provided) is not bool or facts.get('signedModules') != expected_modules
            or facts.get('espBytes') != 600 * 1024**2 or facts.get('xbootldrBytes') != 4 * 1024**3):
        raise ValueError('Observed guest acceptance differs from the exact native seal or required boot facts')
