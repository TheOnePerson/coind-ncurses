"""Shared navigation and terminal layout for the Peers and Forks views."""
import curses

import global_mod as g
from console import _wrap_line


LIST_HEADER = 4
DETAIL_HEADER = 2


def header(win, y, text, hint, style=0, hint_style=curses.A_BOLD):
    if hint:
        g.addstr_rjust(win, y, hint, hint_style, 1)
    space = g.x - len(hint) - 3
    if len(text) > space:
        text = text.replace('   ', ' ')
    if len(text) > space:
        text = text.replace(': ', ':')
    win.addstr(y, 1, text[:space], style)


def _markers(win, first, top, count):
    if top:
        win.addstr(first, 1, '^')
    if top + g.y - first - 1 < count:
        win.addstr(g.y - 2, 1, 'v')


class ListView:
    def __init__(self):
        self.rows = []
        self.cursor = self.offset = 0
        self.detail = None
        self.detail_top = self.detail_count = 0

    def replace_rows(self, rows, identity, filtering=False):
        """Keep the selected item on the same screen line when possible."""
        previous = identity(self.rows[self.cursor]) if self.rows else None
        self.rows = rows
        target = None
        if previous is not None:
            target = next((i for i, row in enumerate(rows) if identity(row) == previous), None)
        found = target is not None
        if not found:
            target = 0 if filtering else min(self.cursor, max(0, len(rows) - 1))
        self.offset = max(0, self.offset + target - self.cursor)
        self.cursor = target
        return found

    def move(self, key):
        detail = self.detail is not None
        height = g.y - 1 - (DETAIL_HEADER if detail else LIST_HEADER)
        position = self.detail_top if detail else self.cursor
        if key == curses.KEY_HOME:
            target = 0
        elif key == curses.KEY_END:
            target = self.detail_count if detail else len(self.rows) - 1
        else:
            step = height if key in (curses.KEY_PPAGE, curses.KEY_NPAGE) else 1
            target = position + (-step if key in (curses.KEY_UP, curses.KEY_PPAGE) else step)
        if detail:
            self.detail_top = max(0, min(target, self.detail_count - height))
        elif self.rows:
            self.cursor = max(0, min(target, len(self.rows) - 1))
            if key in (curses.KEY_PPAGE, curses.KEY_NPAGE):
                self.offset += self.cursor - position

    def handle_key(self, key):
        if key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_HOME, curses.KEY_END,
                   curses.KEY_PPAGE, curses.KEY_NPAGE):
            self.move(key)
        elif self.detail is not None:
            if key == 27:
                self.close_detail()
            elif key in (ord('j'), ord('J'), ord('k'), ord('K')):
                self.open_detail(-1 if key in (ord('j'), ord('J')) else 1)
            else:
                return False
        elif key in (curses.KEY_ENTER, 10, 13):
            self.open_detail()
        elif key in (ord('i'), ord('I')):
            self.cycle_filter()
        elif key in (ord('s'), ord('S')):
            self.cycle_sort()
        else:
            return False
        return True

    def close_detail(self):
        self.detail = None

    def visible_rows(self, win):
        height = g.y - LIST_HEADER - 1
        count = len(self.rows)
        self.offset = max(0, self.cursor - height + 1, min(self.offset, self.cursor, count - height))
        _markers(win, LIST_HEADER, self.offset, count)
        for index in range(self.offset, min(count, self.offset + height)):
            y = LIST_HEADER + index - self.offset
            if index == self.cursor:
                win.addstr(y, 2, '>', curses.A_REVERSE | curses.A_BOLD)
            yield y, self.rows[index]

    def draw_fields(self, win, status, fields, label_width=18):
        """Lay out section headings and labelled values below the detail title."""
        lines = []
        width = g.x - label_width - 4
        for label, value in fields:
            if value is None:
                if lines:
                    lines.append(('', False))
                lines.append((label, True))
                continue
            value = str(value)
            if len(value) > width and ' ' not in value:
                # Keep long hashes and onion addresses copyable at 79 columns.
                lines.append((label, False))
                lines.extend(('  ' + part, False) for part in _wrap_line(value, g.x - 6))
            else:
                for part in _wrap_line(value, width):
                    lines.append((label.ljust(label_width) + part, False))
                    label = ''

        height = g.y - DETAIL_HEADER - 1
        if len(lines) > height:
            compact = [line for line in lines if line[0]]
            if len(compact) <= height:
                lines = compact
        self.detail_count = len(lines)
        hint = '(Up/Down PgUp/PgDn Home/End)' if len(lines) > height else ''
        header(win, 1, status, hint, hint_style=curses.A_BOLD | curses.color_pair(5))
        self.detail_top = max(0, min(self.detail_top, len(lines) - height))
        for y, (text, heading) in enumerate(lines[self.detail_top:self.detail_top + height], DETAIL_HEADER):
            if text:
                win.addstr(y, 3, text, curses.A_BOLD | curses.color_pair(2) if heading else 0)
        _markers(win, DETAIL_HEADER, self.detail_top, len(lines))
