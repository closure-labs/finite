"""Private QMP display and input for the graphical Dakota qualification."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time


HEADER = re.compile(rb'P6\n([1-9][0-9]{0,4}) ([1-9][0-9]{0,4})\n255\n')
MAX_BYTES = 32 * 1024 * 1024
CONTRAST = bytes(max(0, min(255, (225 - value) * 3)) for value in range(256))
# The light-background pass above collapses most dark GTK surfaces to
# white. Keep midtones and text edges for the installer's switch rows.
MIDTONES = bytes(max(0, min(255, (value - 50) * 255 // 150)) for value in range(256))
BUTTON = bytes(max(0, min(255, (248 - value) * 2)) for value in range(256))
BUTTON_EDGE = re.compile(rb'([\x10-\x96])\1{7,}')
PUNCTUATION = {' ': 'spc', '-': 'minus', ',': 'comma'}


def devices():
    # Keep -display none. QMP sees the guest framebuffer, no VNC server.
    return ['-device', 'virtio-vga,xres=1280,yres=800',
            '-device', 'qemu-xhci,id=guiusb', '-device', 'usb-tablet,bus=guiusb.0']


def read_frame(path):
    with path.open('rb') as stream:
        header = HEADER.match(stream.read(64))
        if not header:
            raise RuntimeError('Invalid graphical VM screenshot header')
        width, height = map(int, header.groups())
        size = width * height * 3
        if size > MAX_BYTES or width > 4096 or height > 4096:
            raise RuntimeError('Oversized graphical VM screenshot')
        stream.seek(header.end())
        rgb = stream.read(size + 1)
        if len(rgb) != size:
            raise RuntimeError('Invalid graphical VM screenshot length')
        return width, height, rgb[1::3]


def button_view(width, green):
    # Tesseract can discard the entire rounded rectangle. Isolate light
    # lettering flanked by solid accent or GDM field backgrounds instead.
    result = bytearray([255]) * len(green)
    for start in range(0, len(green), width):
        row = green[start:start + width]
        previous = None
        for edge in BUTTON_EDGE.finditer(row):
            if (previous and edge[1] == previous[1]
                    and edge.start() - previous.end() <= 320):
                end = previous.end()
                result[start + end:start + edge.start()] = row[end:edge.start()].translate(BUTTON)
            previous = edge
    return result


def recognize(width, height, view, psm='11'):
    """Double pixels for small desktop fonts and read individual OCR word boxes."""
    doubled = bytearray(2 * len(view))
    doubled[::2] = doubled[1::2] = view
    data = f'P5\n{2 * width} {2 * height}\n255\n'.encode() + b''.join(
        doubled[i:i + 2 * width] * 2 for i in range(0, len(doubled), 2 * width))
    try:
        tsv = subprocess.check_output(
            ['tesseract', 'stdin', 'stdout', '--psm', psm, 'tsv'], input=data,
            stderr=subprocess.DEVNULL, timeout=15, env={**os.environ, 'OMP_THREAD_LIMIT': '1'})
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError('Graphical VM text recognition failed') from None
    lines = {}
    for row in tsv.decode('utf-8', 'replace').splitlines():
        cells = row.split('\t', 11)
        if len(cells) != 12 or cells[0] != '5':
            continue
        try:
            x, y, w, h = map(int, cells[6:10])
        except ValueError:
            continue
        if not (0 <= x < x + w <= 2 * width and 0 <= y < y + h <= 2 * height):
            continue
        for token in words(cells[11]):
            lines.setdefault(tuple(cells[1:5]), []).append((token, x, y, x + w, y + h))
    return list(lines.values())


def words(text):
    return re.findall(r'[a-z0-9]+', text.lower())


class Screen:
    def __init__(self, width, height, lines, green=None):
        self.width = width
        self.height = height
        self._lines = lines
        # GDM's low-contrast password placeholder can be split by its
        # cursor. Retain only this field for an on-demand single-line pass.
        x, y = width // 2 - 155, height // 2 + 18
        self._field = None
        if green and x >= 0 and y + 57 <= height:
            self._field = b''.join(green[i * width + x:i * width + x + 310]
                                   for i in range(y, y + 57))

    def points(self, phrase):
        """Prefer standalone labels. Never splice words from unrelated lines or OCR passes."""
        tokens = words(phrase)
        if not tokens:
            return []
        labels, mentions = [], []
        for line in self._lines:
            for i in range(len(line) - len(tokens) + 1):
                span = line[i:i + len(tokens)]
                if [word[0] for word in span] != tokens:
                    continue
                x = (min(word[1] for word in span) + max(word[3] for word in span)) // 4
                y = (min(word[2] for word in span) + max(word[4] for word in span)) // 4
                matches = labels if len(span) == len(line) else mentions
                if not any(abs(px - x) <= 8 and abs(py - y) <= 8 for px, py in matches):
                    matches.append((x, y))
        return sorted(labels or mentions, key=lambda point: (point[1], point[0]))

    def point(self, phrase):
        matches = self.points(phrase)
        return matches[-1] if matches else None

    def has(self, *phrases):
        return all(self.point(phrase) is not None for phrase in phrases)

    def gdm_password(self):
        if any(abs(x - self.width // 2) < 155 and 0 < y - self.height // 2 < 90
               for x, y in self.points('Password')):
            return True
        return self._field is not None and Screen(
            310, 57, recognize(310, 57, self._field, psm='7')).has('Password')


def check_label(label):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}', label):
        raise ValueError('Invalid graphical VM step label')


class Console:
    def __init__(self, guest, channel, path, *, installer=False):
        self.guest = guest
        self.channel = channel
        self.path = path
        self.size = None
        self.installer = installer

    def pause(self, seconds):
        until = time.monotonic() + seconds
        while True:
            self.guest.check_failure()
            now = time.monotonic()
            if now >= self.guest.deadline:
                raise RuntimeError('Graphical VM deadline expired')
            if now >= until:
                return
            if not self.guest.read_console(min(0.25, until - now, self.guest.deadline - now)):
                raise RuntimeError('Graphical VM exited early')

    def message(self):
        raw = self.channel.readline(65537)
        if not raw.endswith(b'\n') or len(raw) > 65536:
            raise RuntimeError('Missing or oversized graphical VM response')
        try:
            msg = json.loads(raw)
        except ValueError:
            raise RuntimeError('Malformed graphical VM response') from None
        if not isinstance(msg, dict):
            raise RuntimeError('Invalid graphical VM response')
        return msg

    def command(self, name, **args):
        self.pause(0)
        self.channel.write(json.dumps({'execute': name, 'arguments': args}).encode() + b'\n')
        self.channel.flush()
        while True:
            msg = self.message()
            if 'return' in msg:
                return
            if 'event' not in msg:
                raise RuntimeError('Graphical VM command rejected')
            self.pause(0)

    def step(self, label):
        check_label(label)
        self.pause(0)
        print(f'Dakota graphical VM reached {label}', flush=True)

    def screen(self):
        try:
            self.command('screendump', filename=str(self.path))
            width, height, green = read_frame(self.path)
        finally:
            self.path.unlink(missing_ok=True)
        self.size = width, height
        lines = recognize(width, height, green.translate(CONTRAST))
        self.pause(0.02)
        lines.extend(recognize(width, height, button_view(width, green)))
        self.pause(0.02)
        if self.installer:
            # Same private frame. Preserve separate word boxes for every
            # pass so two partial labels can never prove a single phrase.
            lines.extend(recognize(width, height, green.translate(MIDTONES)))
            self.pause(0.02)
        return Screen(width, height, lines, green)

    def wait(self, label, predicate, timeout=120):
        check_label(label)
        until = min(self.guest.deadline, time.monotonic() + timeout)
        while time.monotonic() < until:
            frame = self.screen()
            if predicate(frame):
                self.step(label)
                return frame
            self.pause(0.5)
        raise RuntimeError(f'Timed out waiting for graphical VM step {label}')

    def keys(self, *keys):
        self.command('send-key', **{'hold-time': 40,
                                    'keys': [{'type': 'qcode', 'data': key} for key in keys]})
        self.pause(0.12)

    def type_text(self, text):
        if not re.fullmatch(r'[A-Za-z0-9 ,\-]+', text):
            raise ValueError('Unsupported graphical VM text')
        for char in text:
            if char.isupper():
                self.keys('shift', char.lower())
            else:
                self.keys(PUNCTUATION.get(char, char))

    def move(self, x, y):
        if not self.size or not (0 <= x < self.size[0] and 0 <= y < self.size[1]):
            raise ValueError('Pointer outside graphical VM display')
        self.command('input-send-event', events=[
            {'type': 'abs', 'data': {'axis': axis, 'value': int((coord + 0.5) * 32768 / size)}}
            for axis, coord, size in zip('xy', (x, y), self.size)])
        self.pause(0.15)

    def button(self, name):
        for down in (True, False):
            self.command('input-send-event', events=[
                {'type': 'btn', 'data': {'button': name, 'down': down}}])
            self.pause(0.1)

    def click(self, x, y):
        self.move(x, y)
        self.button('left')

    def scroll(self, direction, point):
        if direction not in ('up', 'down'):
            raise ValueError('Invalid graphical VM scroll direction')
        if not self.size:
            raise RuntimeError('Cannot scroll before graphical VM display detection')
        # The dialog need not be centred. Wheel events must land in
        # the scrolled content, never over a fixed header or footer.
        self.move(*point)
        for _ in range(4):
            self.button('wheel-' + direction)
        self.pause(0.6)


@contextmanager
def open_console(guest, monitor, *, installer=False):
    monitor = Path(monitor).resolve()
    with tempfile.TemporaryDirectory(prefix='gui-', dir=monitor.parent) as directory, \
            socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(10)
        deadline = min(guest.deadline, time.monotonic() + 20)
        while not monitor.is_socket() and time.monotonic() < deadline:
            guest.check_failure()
            if not guest.read_console(0.25):
                raise RuntimeError('Graphical VM exited before opening its monitor')
        if not monitor.is_socket():
            raise RuntimeError('Missing graphical VM monitor')
        connection.connect(str(monitor))
        with connection.makefile('rwb') as channel:
            ui = Console(guest, channel, Path(directory) / 'screen.ppm', installer=installer)
            if 'QMP' not in ui.message():
                raise RuntimeError('Invalid graphical VM greeting')
            ui.command('qmp_capabilities')
            yield ui
