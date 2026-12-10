"""Drive the stock Dakota MokManager screens on the qualification VM console."""

import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time


# Dakota stable pins Fedora shim 16.1. MokManager.c and lib/console.c at
# https://github.com/rhboot/shim/tree/16.1 define these prompts and selection order.
COUNTDOWN = 'press any key to perform mok management'
MENU = 'perform mok management'
ENROLL = 'enroll mok'
PROBLEMS = ('failed to enroll keys', 'password doesn t match', 'invalid password length',
            'password limit reached', 'failed to reboot')
MAX_SCREEN_BYTES = 32 * 1024 * 1024
PPM_HEADER = re.compile(rb'P6\n([1-9][0-9]{0,4}) ([1-9][0-9]{0,4})\n255\n')
MONOCHROME = bytes(255 if value < 128 else 0 for value in range(256))
ENTRY_TEXT = (('countdown-text', COUNTDOWN), ('management-text', MENU),
              ('continue-boot-text', 'continue boot'), ('enroll-mok-text', ENROLL))
MOK_VARIABLES = ('MokNew', 'MokAuth', 'MokTimeout')


def summarize_variables(snapshot, shim_guid):
    if (not isinstance(snapshot, dict) or snapshot.get('version') != 2
            or not isinstance(snapshot.get('variables'), list)):
        return 'unavailable'
    mok = {}
    for variable in snapshot['variables']:
        if not isinstance(variable, dict):
            return 'unavailable'
        name = variable.get('name')
        if variable.get('guid') != shim_guid or name not in MOK_VARIABLES:
            continue
        if name in mok:
            return 'unavailable'
        mok[name] = variable.get('data')

    timeout = 'absent'
    if 'MokTimeout' in mok:
        raw = mok['MokTimeout']
        timeout = 'invalid'
        if isinstance(raw, str) and re.fullmatch(r'[0-9a-fA-F]{8}', raw):
            seconds = int.from_bytes(bytes.fromhex(raw), 'little', signed=True)
            if seconds < 0:
                timeout = 'indefinite'
            elif seconds == 0:
                timeout = 'zero'
            else:
                timeout = 'countdown'
    new = 'present' if 'MokNew' in mok else 'absent'
    auth = 'present' if 'MokAuth' in mok else 'absent'
    return f'MokNew={new}, MokAuth={auth}, MokTimeout={timeout}'


def firmware_state(path, shim_guid):
    """Read v25.12's JSON privately and return only fixed diagnostic labels."""
    try:
        if not 0 < path.stat().st_size <= 4 * 1024 * 1024:
            return 'unavailable'
        snapshot = subprocess.run(['virt-fw-vars', '--input', str(path), '--output-json', '-'],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=15, check=True)
        return summarize_variables(json.loads(snapshot.stdout), shim_guid)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 'unavailable'


def words(text):
    return ' ' + ' '.join(re.findall(r'[a-z0-9]+', text.lower().replace('m0k', 'mok'))) + ' '


def displayed(screen, *phrases):
    return all(f' {phrase} ' in screen for phrase in phrases)


def enrollment_menu(screen):
    return displayed(screen, MENU, ENROLL, 'enroll key from disk')


def key_list(screen):
    # The right bracket in [Enroll MOK] can be read as an I on the EFI font.
    title = displayed(screen, ENROLL) or displayed(screen, 'enroll moki')
    return title and displayed(screen, 'view key 0', 'continue')


def contrast_view(screenshot, size):
    with screenshot.open('rb') as ppm:
        header = PPM_HEADER.match(ppm.read(64))
        if not header:
            return None
        width, height = map(int, header.groups())
        raster_bytes = width * height * 3
        if size != header.end() + raster_bytes or size > MAX_SCREEN_BYTES:
            return None
        ppm.seek(header.end())
        rgb = ppm.read(raster_bytes + 1)
        if len(rgb) != raster_bytes:
            return None
    # The red channel separates OVMF's light gray text from both regular
    # blue and highlighted black backgrounds. Feed the PGM through stdin.
    return f'P5\n{width} {height}\n255\n'.encode('ascii') + rgb[::3].translate(MONOCHROME)


def recognize(source, image=None):
    recognized = subprocess.check_output(
        ['tesseract', str(source), 'stdout', '--psm', '11'], input=image,
        stderr=subprocess.DEVNULL, timeout=10,
        env={**os.environ, 'OMP_THREAD_LIMIT': '1'},
    )
    return words(recognized.decode('utf-8', errors='replace'))


class Console:
    def __init__(self, guest, channel, screenshot):
        self.guest = guest
        self.channel = channel
        self.screenshot = screenshot
        self.entry_text = set()
        self.reboot_requested = False
        self.rebooted = False

    def message(self):
        raw = self.channel.readline(65537)
        if not raw or len(raw) > 65536 or not raw.endswith(b'\n'):
            raise RuntimeError('Missing or oversized Dakota QMP message')
        try:
            message = json.loads(raw)
        except ValueError as error:
            raise RuntimeError('Invalid Dakota QMP message') from error
        if not isinstance(message, dict):
            raise RuntimeError('Invalid Dakota QMP message')
        event = message.get('event')
        details = message.get('data', {})
        if (event in ('RESET', 'SHUTDOWN') and details.get('guest') is True
                and details.get('reason') == 'guest-reset'):
            # With -no-reboot QEMU emits SHUTDOWN for the firmware's reset
            # request. Ordinary poweroff and host requests do not qualify.
            if not self.reboot_requested:
                raise RuntimeError('Dakota rebooted before MokManager confirmation')
            self.rebooted = True
        return message

    def command(self, name, **args):
        self.channel.write(json.dumps({'execute': name, 'arguments': args}).encode() + b'\n')
        self.channel.flush()
        while True:
            message = self.message()
            if 'return' in message or self.rebooted:
                return
            if 'error' in message:
                raise RuntimeError(f'Dakota QMP rejected {name}')

    def keys(self, *keys):
        for key in keys:
            self.command('send-key', **{'hold-time': 40, 'keys': [{'type': 'qcode', 'data': key}]})
            time.sleep(0.10)

    def screen(self, prompt, matches, *, timeout=30):
        deadline = min(self.guest.deadline, time.monotonic() + timeout)
        while time.monotonic() < deadline:
            self.guest.check_failure()
            self.command('screendump', filename=str(self.screenshot))
            size = self.screenshot.stat().st_size
            if not 0 < size <= MAX_SCREEN_BYTES:
                raise RuntimeError('Invalid Dakota MokManager screenshot size')
            screen = recognize(self.screenshot)
            if not matches(screen):
                contrast = contrast_view(self.screenshot, size)
                if contrast is not None:
                    # Share observed phrases without joining partial phrases
                    # from two readings of the same frame.
                    screen += '\n' + recognize('stdin', contrast)
            if prompt == 'entry prompt':
                self.entry_text.update(label for label, phrase in ENTRY_TEXT if displayed(screen, phrase))
            if any(displayed(screen, failure) for failure in PROBLEMS):
                raise RuntimeError(f'Dakota MokManager rejected enrollment during {prompt}')
            if matches(screen):
                return screen
            if not self.guest.read_console(0.25):
                raise RuntimeError(f'Dakota exited while waiting for MokManager {prompt}')
        raise RuntimeError(f'Timed out waiting for Dakota MokManager {prompt}')

    def wait_for_reboot(self):
        deadline = min(self.guest.deadline, time.monotonic() + 45)
        try:
            while not self.rebooted and time.monotonic() < deadline:
                self.message()
        except TimeoutError:
            pass
        if not self.rebooted:
            raise RuntimeError('Dakota MokManager did not reboot the guest')


def enroll(guest, monitor, scratch):
    """Enroll through the displayed VM prompts and observe a guest-origin reset."""
    monitor = Path(monitor)
    deadline = min(guest.deadline, time.monotonic() + 20)
    with tempfile.TemporaryDirectory(prefix='mok-console-', dir=scratch) as temporary, \
            socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(10)
        while not monitor.is_socket() and time.monotonic() < deadline:
            if not guest.read_console(0.25):
                raise RuntimeError('Dakota exited before opening its QEMU monitor')
        if not monitor.is_socket():
            raise RuntimeError('Timed out waiting for the Dakota QEMU monitor')
        connection.connect(str(monitor))
        with connection.makefile('rwb') as channel:
            console = Console(guest, channel, Path(temporary).resolve() / 'screen.ppm')
            if 'QMP' not in console.message():
                raise RuntimeError('Invalid Dakota QMP greeting')
            console.command('qmp_capabilities')

            try:
                screen = console.screen('entry prompt', lambda view: displayed(view, COUNTDOWN)
                                        or enrollment_menu(view), timeout=180)
            finally:
                print('Dakota MokManager entry OCR: ' + (', '.join(sorted(console.entry_text)) or 'none'),
                      flush=True)
            if displayed(screen, COUNTDOWN):
                console.keys('spc')
                console.screen('enrollment menu', enrollment_menu)
            # Continue boot is selected initially. Enroll MOK is the next item.
            console.keys('down', 'ret')

            screen = console.screen('key list', key_list)
            keys = set(re.findall(r'\bview key ([0-9]+)\b', screen))
            if keys != {'0'}:
                raise RuntimeError('Dakota MokManager did not show exactly one queued key')
            # Continue follows Dakota's single queued certificate.
            console.keys('down', 'ret')

            console.screen('enrollment confirmation', lambda view: displayed(view, 'enroll the key', 'no', 'yes'))
            console.keys('down', 'ret')
            console.screen('password prompt', lambda view: displayed(view, 'password'))
            console.keys(*'dakota', 'ret')

            console.screen('reboot menu', lambda view: displayed(view, MENU, 'reboot')
                           and not displayed(view, 'continue boot'))
            connection.settimeout(20)
            console.reboot_requested = True
            console.keys('ret')
            console.wait_for_reboot()
