#!/usr/bin/env python
import curses
import time
from contextlib import suppress

import global_mod as g


# PDCurses defines these keys directly. ncurses assigns terminal-specific
# codes to the extended terminfo capabilities kLFT5 and kRIT5.
_WORD_LEFT = getattr(curses, 'CTL_LEFT', -2)
_WORD_RIGHT = getattr(curses, 'CTL_RIGHT', -3)
_INSERT_SPACE = (curses.KEY_SIC, getattr(curses, 'SHF_IC', None), getattr(curses, 'CTL_INS', None))
_EXTENDED_KEYS = {b'kLFT5': _WORD_LEFT, b'kRIT5': _WORD_RIGHT,
                  b'kIC': curses.KEY_SIC, b'kIC5': curses.KEY_SIC}
_ESCAPE_KEYS = {
    '[1;5D': _WORD_LEFT, '[1;5C': _WORD_RIGHT,
    '[5D': _WORD_LEFT, '[5C': _WORD_RIGHT,
    '[D': curses.KEY_LEFT, '[C': curses.KEY_RIGHT,
    '[A': curses.KEY_UP, '[B': curses.KEY_DOWN,
    '[H': curses.KEY_HOME, 'OH': curses.KEY_HOME,
    '[F': curses.KEY_END, 'OF': curses.KEY_END,
    '[1~': curses.KEY_HOME, '[4~': curses.KEY_END,
    '[7~': curses.KEY_HOME, '[8~': curses.KEY_END,
    '[2~': curses.KEY_IC, '[3~': curses.KEY_DC,
    '[2;2~': curses.KEY_SIC, '[2;5~': curses.KEY_SIC,
}


def _read_key(window, masked):
    # Read a whole character in masked fields, including UTF-8 passphrases.
    # Each character occupies exactly one mask cell even for wide glyphs.
    key = window.get_wch() if masked else window.getch()
    if isinstance(key, str):
        if key.isprintable() or ord(key) >= 160:
            return key
        key = ord(key)
    if 0 <= key < 256 and chr(key).isprintable():
        return chr(key)
    if key > curses.KEY_MAX:
        return _EXTENDED_KEYS.get(curses.keyname(key), key)
    if key != 27:
        return key

    # Some terminals send escape sequences absent from their terminfo entry.
    # A standalone Escape still cancels the input.
    window.timeout(30)
    try:
        prefix = window.getch()
        if prefix not in (ord('['), ord('O')):
            if prefix != -1:
                curses.ungetch(prefix)
            return 27
        sequence = chr(prefix)
        for _ in range(8):
            key = window.getch()
            if not 32 <= key <= 126:
                return -1
            sequence += chr(key)
            if key >= 64:  # final byte of a terminal control sequence
                return _ESCAPE_KEYS.get(sequence, -1)
        return -1
    finally:
        window.timeout(-1)


def _edit_line(window, capacity, limit, password_char, history, prompt, complete):
    text = ""
    cursor = start = 0
    history_index = len(history)
    overwrite = False
    tabs = 0
    margin = len(prompt)
    while True:
        # Keep the character under the cursor visible, with room for the
        # cursor just past the last character at the end of the line.
        if cursor < start:
            start = cursor
        elif cursor >= start + capacity:
            start = cursor - capacity + 1
        start = min(start, max(0, len(text) - capacity))
        visible = text[start:start + capacity]
        window.move(0, margin)
        window.clrtoeol()
        if visible:
            window.addstr(password_char * len(visible) if password_char else visible)
        window.move(0, margin + cursor - start)
        window.refresh()

        key = _read_key(window, bool(password_char))
        if key in (curses.KEY_ENTER, 10, 13):
            return text
        if key == 27:
            window.move(0, margin)
            window.clrtoeol()
            return ""

        if key == 9 and complete is not None:
            if not tabs:
                original_text, original_cursor = text, cursor
            text, cursor = complete(original_text, original_cursor, tabs)
            tabs += 1
            continue
        tabs = 0

        if key == curses.KEY_IC:
            overwrite = not overwrite
            marker = "= " if overwrite and prompt == "> " else prompt
            window.addstr(0, 0, marker, curses.A_BOLD | (curses.A_REVERSE if overwrite else curses.A_BLINK))
            with suppress(curses.error):
                curses.curs_set(2 if overwrite else 1)
        elif key == curses.KEY_LEFT:
            cursor = max(0, cursor - 1)
        elif key == curses.KEY_RIGHT:
            cursor = min(len(text), cursor + 1)
        elif key == curses.KEY_HOME:
            cursor = 0
        elif key == curses.KEY_END:
            cursor = len(text)
        elif key == _WORD_LEFT:
            while cursor and text[cursor - 1].isspace():
                cursor -= 1
            while cursor and not text[cursor - 1].isspace():
                cursor -= 1
        elif key == _WORD_RIGHT:
            while cursor < len(text) and not text[cursor].isspace():
                cursor += 1
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
        elif key in (curses.KEY_BACKSPACE, 8, 127) and cursor:
            text = text[:cursor - 1] + text[cursor:]
            cursor -= 1
        elif key == curses.KEY_DC:
            text = text[:cursor] + text[cursor + 1:]
        elif key == curses.KEY_UP and history_index > 0:
            if history_index == len(history):
                draft = text, cursor
            history_index -= 1
            text = history[history_index]
            cursor = len(text)
        elif key == curses.KEY_DOWN and history_index < len(history):
            history_index += 1
            if history_index == len(history):
                text, cursor = draft
            else:
                text = history[history_index]
                cursor = len(text)
        elif key in _INSERT_SPACE or isinstance(key, str):
            replace = overwrite and isinstance(key, str) and cursor < len(text)
            if replace or limit is None or len(text) < limit:
                char = key if isinstance(key, str) else " "
                after = cursor + 1 if replace else cursor
                text = text[:cursor] + char + text[after:]
                cursor += 1


def getstr(w, y, x, password_char="", history=None, complete=None, prompt="> ", clear_on_exit=False):
    """Read one line. w includes the prompt and cursor, or is None for unlimited input."""
    width = g.x - x if w is None else min(w, g.x - x)
    prompt = prompt[:width - 2]
    capacity = width - len(prompt) - 1
    limit = None if w is None else w - len(prompt) - 1
    window = curses.newwin(1, width, y, x)
    window.keypad(True)
    oldcursor = None
    with suppress(curses.error):
        oldcursor = curses.curs_set(1)
    try:
        window.addstr(prompt, curses.A_BOLD + curses.A_BLINK)
        result = _edit_line(window, capacity, limit, password_char, history or (), prompt, complete)
        if clear_on_exit:
            window.erase()
        else:
            window.addstr(0, 0, prompt, curses.A_BOLD + curses.color_pair(3))
        window.refresh()
        return result
    finally:
        window.keypad(False)
        if oldcursor is not None:
            with suppress(curses.error):
                curses.curs_set(oldcursor)

'''
  This class provides some basic support for user keyboard input
  and makes user interaction somewhat more coherent.
'''
class UserInput(object):
    
    _window = None
    _title = ""
    _y = 0
    
    def __init__(self, window, title, attribs=None):
        self._window = window
        self._title = title
        self._window.clear()
        self._draw_title(attribs)
        
    def _draw_title(self, attribs=None):
        if g.testnet:
            color = curses.color_pair(2)
        else:
            color = curses.color_pair(1)
        self._window.addstr(0, 1, g.rpc_deamon + "-ncurses " + g.version + " - " + self._title, (color + curses.A_BOLD) if attribs == None else attribs)
        self._window.refresh()
        self.nextline()
    
    def nextline(self):
        self._y += 1
        
    def addline(self, string = "", attribs = None, y = -1, x = 1):
        y_here = self._y if y == -1 else y
        self._window.addstr(y_here, x, string, curses.A_BOLD if attribs == None else attribs)
        self._window.refresh()
        self._y = y_here + 1
    
    def getstr(self, maxwidth=-1, y=-1, x=1, password_char=""):
        width = None if maxwidth == -1 else maxwidth + 3
        result = getstr(width, self._y if y == -1 else y, x, password_char)
        self.nextline()
        return result

    def getpasswdstr(self, maxwidth=-1, y=-1, x=1):
        return self.getstr(maxwidth, y, x, password_char="*")

    def continue_yesno(self, defaultyes=True, message=""):
        self.addline(("OK, do you want to continue? " if message == "" else message) + ("[Y/n]" if defaultyes else "[y/N]"), curses.color_pair(5) + curses.A_BOLD)
        result = self.getstr(3)
        if len(result.strip()) > 0:
            if result[0].upper() == 'Y':
                return True
            else:
                return False
        else:
            return True if defaultyes else False
    
    def continue_enter(self, message=""):
        self.addline(("Please press ENTER to continue..." if message == "" else message), curses.color_pair(5) + curses.A_BOLD)
        result = self.getstr(1)
        return True
    
    def addmessageline(self, string, attribs=None, timetowait=-1, y=-1, x=1):
        y_here = self._y + 1 if y == -1 else y
        y_here = min(y_here, g.y - 2)
        self._window.addstr(y_here, x, string[:g.x - x - 1], curses.color_pair(1) + curses.A_BOLD if attribs == None else attribs)
        self._window.refresh()
        self.pause(timetowait)
        self._y = y_here + 1
        
    def clear(self):
        self._window.clear()
        self._window.refresh()

    def pause(self, timetowait = -1):
        time.sleep(2.5 if timetowait == -1 else timetowait)

  
