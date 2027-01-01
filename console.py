#!/usr/bin/env python
import curses
import pprint
import unicodedata
from collections import deque

import global_mod as g
import getstr
import footer
from console_commands import DEFAULT_COMMANDS, complete_command, prepare_request

def draw_header(editing=False, private=False):
    win_header = curses.newwin(1, g.x, 0, 0)
    if private:
        hint = "Private input  (Enter: accept, Esc: cancel command)"
    elif editing:
        hint = "(Tab: complete/cycle, Ins: >/=, Ctrl+Left/Right: by word, Up/Down: history, Esc)"
        if len(hint) > g.x - 2:
            hint = hint.replace(': ', ':')
    else:
        hint = "(G: enter command, E: erase output)"
    g.addstr_rjust(win_header, 0, hint, curses.A_BOLD + curses.color_pair(5), 1)
    win_header.refresh()

def draw_window(state, window, rpc_queue):
    window.clear()
    window.refresh()
    draw_header()

    if len(state['console']['rbuffer']):
        draw_buffer(state)

    footer.draw_window(state, rpc_queue)

def _wrap_line(line, width):
    """Keep whitespace and split long values even when there are no word breaks."""
    if '\t' in line:
        line = line.expandtabs()
    if not line.isprintable():
        # Escape control characters that could move the cursor or stop addstr.
        line = ''.join(repr(c)[1:-1] if unicodedata.category(c) in ('Cc', 'Cs') else c
                       for c in line)
    start = 0
    while True:
        # ASCII hashes and raw transactions can span thousands of rows.
        end = start + width
        if not line.isascii():
            end = start
            cells = 0
            while end < len(line):
                char = line[end]
                if not unicodedata.combining(char):
                    cells += 2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1
                if cells > width:
                    break
                end += 1
        if end >= len(line):
            yield line[start:]
            return
        space = line.rfind(' ', start, end)
        if space > start and not line[start:space].isspace():
            end = space + 1
        yield line[start:end]
        start = end


def draw_buffer(state):
    height = g.y - 3
    width = g.x - 2  # Left margin and a free last column for curses.
    if height < 1 or width < 2:
        return
    win_buffer = curses.newwin(height, g.x, 1, 0)
    history = state['console']
    command_style = curses.color_pair(2 if state.get('testnet') else 1) | curses.A_BOLD
    # Keep only the visible page and the rows scrolled off the bottom.
    rows = deque(maxlen=height + history['offset'])
    for command, item in zip(history['cbuffer'], history['rbuffer']):
        rows.extend((row, command_style) for row in _wrap_line('>> ' + command, width))
        if isinstance(item, str):
            # Some nodes return literal \n in help text.
            output = item.replace('\\n', '\n') if command.partition(' ')[0] == 'help' else item
        else:
            output = pprint.pformat(item, width=width)
        for line in output.splitlines() or ['']:
            rows.extend((row, curses.A_NORMAL) for row in _wrap_line(line, width))

    # Clamp scrolling at the oldest row, including after a resize.
    history['offset'] = max(0, len(rows) - height)
    first_y = max(0, height - len(rows))
    for y, (text, style) in zip(range(first_y, height), rows):
        win_buffer.addstr(y, 1, text, style)
    win_buffer.refresh()

def draw_input_box(state, rpc_queue):
    row = state['y'] - 2
    names = state['console'].get('commands', DEFAULT_COMMANDS)

    def complete(text, cursor, step):
        return complete_command(text, cursor, step, names)

    def ask(name):
        draw_header(private=True)
        return getstr.getstr(None, row, 1, password_char='*', prompt=name[:g.x // 2] + ': ',
                             clear_on_exit=True)

    draw_header(editing=True)
    try:
        line = getstr.getstr(None, row, 1, history=state['console']['cbuffer'],
                             complete=complete, clear_on_exit=True).strip()
        if not line:
            return
        request = prepare_request(line, ask)
    except ValueError as error:
        state['rpc_error'] = '%s. Press G to try again.' % error
        footer.draw_window(state, rpc_queue)
        return
    finally:
        draw_header()
    if request is not None:
        rpc_queue.put(request)
        footer.draw_window(state, rpc_queue)
