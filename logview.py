"""Read bounded pages of a local daemon log without blocking on a full-file scan."""
import datetime
import io
import os
import re
import stat
import subprocess
import time
from collections import deque

import global_mod as g
from console import _wrap_line


CHUNK = 65536
MAX_LINE = 16384
COLORS = {'error': 3, 'warning': g.PALE_YELLOW_PAIR, 'block': 1, 'net': 2, 'wallet': 4}
ALIASES = {'errors': 'error', 'warnings': 'warning', 'warn': 'warning',
           'blocks': 'block', 'new blocks': 'block', 'network': 'net'}
STAMP = re.compile(r'^(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)')


def category(text):
    if re.search(r'\b(error|fatal|exception|panic)\b', text):
        return 'error'
    if re.search(r'\b(warning|warn)\b', text):
        return 'warning'
    if 'updatetip:' in text or 'new best=' in text or 'new block' in text:
        return 'block'
    if 'wallet' in text:
        return 'wallet'
    if '[net]' in text or 'peer=' in text or 'connection from' in text:
        return 'net'
    return ''


def _decode(data):
    suffix = ' [line truncated]' if len(data) > MAX_LINE else ''
    return data[:MAX_LINE].rstrip(b'\r').decode('utf-8', 'replace') + suffix


def lines(stream, start, end, reverse=False):
    """Yield (start, end, text), with (position, position, None) at chunk boundaries."""
    if not reverse:
        stream.seek(start)
        pos = start
        while pos < end:
            data = stream.readline(min(end - pos, CHUNK))
            if not data:
                return
            first = data
            pos += len(data)
            while pos < end and not data.endswith(b'\n'):
                yield pos, pos, None
                data = stream.readline(min(end - pos, CHUNK))
                if not data:
                    return
                pos += len(data)
            yield start, pos, _decode(first.rstrip(b'\n'))
            start = pos
        return

    pos = line_end = end
    rest = b''
    while pos > start:
        size = min(CHUNK, pos - start)
        pos -= size
        stream.seek(pos)
        chunk = stream.read(size)
        right = len(chunk)
        while True:
            i = chunk.rfind(b'\n', 0, right)
            if i < 0:
                rest = (chunk[:right] + rest)[:MAX_LINE + 1]
                break
            left = pos + i + 1
            if left < end:
                yield left, line_end, _decode(chunk[i+1:right] + rest)
            rest = b''
            line_end = left
            right = i
        yield pos, pos, None
    if start < end:
        yield start, line_end, _decode(rest)


def line_offset(stream, end, number):
    """Yield fractions of the file skipped, then return the physical line's offset."""
    stream.seek(0)
    remaining = number - 1
    while remaining and stream.tell() < end:
        start = stream.tell()
        chunk = stream.read(min(CHUNK, end - start))
        if not chunk:
            return end
        count = chunk.count(b'\n')
        if count >= remaining:
            offset = 0
            for _ in range(remaining):
                offset = chunk.index(b'\n', offset) + 1
            return start + offset
        remaining -= count
        yield (start + len(chunk)) / end
    return stream.tell()


def target(value):
    """Parse physical line numbers or timestamps as printed in the log."""
    value = value.strip().replace('T', ' ').rstrip('Z')
    if value.isdecimal() and int(value) > 0:
        return int(value)
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%H:%M:%S', '%H:%M'):
        try:
            return datetime.datetime.strptime(value, fmt).strftime(fmt)
        except ValueError:
            pass
    raise ValueError('Enter a line number (1+), HH:MM[:SS] or YYYY-MM-DD [HH:MM[:SS]].')


class Journal:
    """Only keep the recent journal in memory. Never create a copy on disk."""
    def __init__(self, unit):
        self.unit = unit
        self.process = None
        self.entries = deque()
        self.size = 0
        self.partial = b''

    def close(self):
        if self.process is not None:
            proc, self.process = self.process, None
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            proc.stdout.close()

    def read(self):
        if self.process is None:
            if os.name != 'posix':
                raise OSError('journalctl requires a local systemd host')
            self.entries.clear()
            self.size = 0
            self.partial = b''
            self.process = subprocess.Popen(
                ['journalctl', '--no-pager', '--output=short-iso', '--lines=10000',
                 '--follow', '--unit=' + self.unit], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            os.set_blocking(self.process.stdout.fileno(), False)
        count = 0
        for _ in range(8):
            data = self.process.stdout.read(CHUNK)
            if data is None:
                break
            if not data:
                msg = self.entries[-1].decode('utf-8', 'replace').strip() if self.entries else ''
                raise OSError('journalctl stopped. ' + msg)
            parts = (self.partial + data).split(b'\n')
            self.partial = parts.pop()[:MAX_LINE + 1]
            for part in parts:
                entry = part[:MAX_LINE + 1] + b'\n'
                self.entries.append(entry)
                self.size += len(entry)
                count += 1
                while self.size > 2 * 1024 * 1024 or len(self.entries) > 10000:
                    self.size -= len(self.entries.popleft())
        return count


class LogView:
    """A scrollable window of wrapped rows. File offsets always refer to physical lines."""
    def __init__(self, path=None, unit=None):
        self.path = path
        self.journal = Journal(unit) if unit else None
        self.snapshot = b''
        self.width, self.height = 77, 18
        self.follow = True
        self.new = 0
        self.query = self.filter = self.error = self.notice = ''
        self.rows = []
        self.top = self.size = self.end = 0
        self.identity = None
        self.signature = b''
        self.scan = None
        self.scan_progress = None
        self.older = self.newer = False
        self.next_poll = 0
        self.tail_start = 0

    def close(self):
        self.cancel()
        if self.journal:
            self.journal.close()
            self.identity = None

    def cancel(self):
        if self.scan:
            self.scan.close()
            self.scan = None
            self.scan_progress = None

    def resize(self, width, height):
        if (width, height) != (self.width, self.height):
            self.width, self.height = width, height
            if self.follow:
                self._start('tail')
            elif self.rows:
                self._start('from', self.rows[self.top][0])

    def _open(self):
        if self.journal:
            return io.BytesIO(self.snapshot)
        return open(self.path, 'rb')

    def _check(self):
        if self.journal:
            count = self.journal.read()
            if self.identity is None or self.follow and count:
                self.identity = 'journal'
                self.snapshot = b''.join(self.journal.entries)
                self.size = self.end = len(self.snapshot)
                self._start('tail')
            elif not self.follow:
                self.new += count
            return
        if not self.path:
            return
        if not stat.S_ISREG(os.stat(self.path).st_mode):
            raise OSError('Log source must be a regular file')
        with self._open() as stream:
            info = os.fstat(stream.fileno())
            identity = info.st_dev, info.st_ino
            size = info.st_size
            reset = self.identity != identity or size < self.size
            if not reset and self.signature:
                stream.seek(self.size - len(self.signature))
                reset = stream.read(len(self.signature)) != self.signature
            if not reset and self.size == size:
                return
            if reset:
                if self.identity is not None:
                    self.notice = 'Log rotated or truncated'
                self.follow = True
                self.new = 0
                self.identity = identity
                self.rows = []
                self.top = 0
                self.end = size
                self._start('tail')
            elif self.follow:
                self.end = size
                self._start('append', self.tail_start)
            else:
                stream.seek(self.size)
                added = stream.read(min(size - self.size, 8 * CHUNK))
                self.new += added.count(b'\n')
                size = self.size + len(added)
                if size < info.st_size:
                    self.next_poll = 0
            self.size = size
            stream.seek(max(0, size - 64))
            self.signature = stream.read(min(size, 64))

    def poll(self, force=False):
        now = time.monotonic()
        if not force and not self.scan and now < self.next_poll:
            return False
        try:
            if not self.scan and (force or now >= self.next_poll):
                self.next_poll = now + 0.5
                self._check()
                self.error = ''
            # Yield to ncurses between chunks, even when a search has no matches.
            while self.scan and time.monotonic() - now < 0.008:
                self.scan_progress = next(self.scan, None)
                if self.scan_progress is None:
                    self.scan = None
        except (OSError, ValueError) as error:
            self.close()
            self.error = str(error)
            self.identity = None
            self.next_poll = now + 2
        return True

    def live(self):
        self.cancel()
        self.follow = True
        self.new = 0
        self.notice = ''
        self.end = self.size
        if self.journal:
            self.snapshot = b''.join(self.journal.entries)
            self.size = self.end = len(self.snapshot)
        self._start('tail')
        self.next_poll = 0

    def search(self, query):
        self.query = query.strip()
        self.rows = []
        self.top = 0
        self.live()

    def set_filter(self, value):
        name = value.strip().casefold()
        self.filter = '' if name == 'all' else ALIASES.get(name, name)
        self.rows = []
        self.top = 0
        self.live()

    def jump(self, value):
        try:
            dest = target(value)
        except ValueError as error:
            self.notice = str(error)
            return
        self.follow = False
        self.notice = ''
        self._start('jump', dest)

    def home(self):
        self.follow = False
        self.notice = ''
        self._start('from', 0)

    def scroll(self, delta):
        if self.scan:
            return
        self.follow = False
        self.notice = ''
        top = self.top + delta
        if top < 0 and self.older and self.rows:
            self._start('older', top)
        elif top + self.height > len(self.rows) and self.newer and self.rows:
            self._start('newer', top)
        else:
            self.top = max(0, min(top, len(self.rows) - self.height))

    def _start(self, action, arg=0):
        self.cancel()
        if self.identity is not None:
            self.scan = self._load(action, arg)
            self.scan_progress = 0.0

    def _load(self, action, arg):
        reverse = action in ('older', 'tail', 'append')
        start, end = 0, self.end
        if action == 'older':
            end = self.rows[0][0]
        elif action == 'newer':
            start = self.rows[-1][1]
        elif action in ('append', 'from'):
            start = arg
        # A scan can finish early once enough matches fill the page. Measure
        # the fraction of the original byte range examined, including skipped lines.
        total = end - start
        found = []
        remaining = max(64, self.height * 2)
        query = self.query.casefold()
        dest = arg if action == 'jump' else None
        with self._open() as stream:
            if isinstance(dest, int):
                start = yield from line_offset(stream, end, dest)
                dest = None
            if isinstance(dest, str) and ':' in dest and '-' not in dest:
                # A bare clock time refers to the last dated day in the log.
                left = end
                for i, (left, _, text) in enumerate(lines(stream, 0, end, True)):
                    if i % 256 == 255 or text is None:
                        yield (end - left) / (2 * end)
                    if text is not None:
                        match = STAMP.match(text)
                        if match:
                            dest = match[1] + ' ' + dest
                            break
                # Count only the part actually read backwards before the forward pass.
                total += end - left
            if action in ('tail', 'append'):
                self.tail_start = end
            number = 0
            for left, right, text in lines(stream, start, end, reverse):
                if text is not None:
                    number += 1
                if text is None or number % 256 == 0:
                    unread = left - start if reverse else end - right
                    yield (total - unread) / total
                    if text is None:
                        continue
                if number == 1 and action in ('tail', 'append'):
                    stream.seek(end - 1)
                    if stream.read(1) != b'\n':
                        self.tail_start = left
                if isinstance(dest, str):
                    match = STAMP.match(text)
                    if not match or ' '.join(match.groups()) < dest:
                        continue
                    dest = None
                lower = text.casefold()
                if query and query not in lower:
                    continue
                kind = category(lower)
                if self.filter:
                    if self.filter in COLORS:
                        if self.filter != kind and '[%s]' % self.filter not in lower:
                            continue
                    elif self.filter not in lower:
                        continue
                rows = [(left, right, row, COLORS.get(kind, 0)) for row in _wrap_line(text, self.width)]
                found.extend(reversed(rows) if reverse else rows)
                remaining -= len(rows)
                if remaining <= 0:
                    break
        if reverse:
            found.reverse()
        if action == 'jump' and not found:
            self.notice = 'No matching line at or after this position'
            return
        if action == 'older':
            self.top = max(0, len(found) + arg)
            self.rows = found + self.rows
            self.older = remaining <= 0 and self.rows[0][0] > 0
            self._trim(False)
        elif action == 'newer':
            self.rows.extend(found)
            self.newer = remaining <= 0 and self.rows[-1][1] < end
            self.top = max(0, min(len(self.rows) - self.height, arg))
            self._trim(True)
        elif action == 'append' and remaining > 0:
            # Replace a partial final line. For larger bursts replace the whole
            # window below, so scrolling up can load the intervening records.
            while self.rows and self.rows[-1][0] >= start:
                self.rows.pop()
            self.rows.extend(found)
            self.top = max(0, len(self.rows) - self.height)
            self._trim(True)
        else:
            self.rows = found
            self.top = max(0, len(found) - self.height) if reverse else 0
            self.older = bool(found and found[0][0] and ((reverse and remaining <= 0) or start or action == 'jump'))
            self.newer = bool(found and not reverse and remaining <= 0 and found[-1][1] < end)

    def _trim(self, front):
        """Keep a few screens on each side, without splitting a wrapped record."""
        limit = max(192, 6 * self.height)
        if len(self.rows) <= limit:
            return
        cut = min(self.top, len(self.rows) - limit) if front else max(self.top + self.height, limit)
        while 0 < cut < len(self.rows) and self.rows[cut-1][0] == self.rows[cut][0]:
            cut += -1 if front else 1
        if front and cut:
            self.older = True
            del self.rows[:cut]
            self.top -= cut
        elif not front and cut < len(self.rows):
            self.newer = True
            del self.rows[cut:]
