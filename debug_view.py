"""Debug menu. The local log remains usable while the RPC worker reconnects."""
import curses
import time

import diagnostics
import footer
import getstr
import global_mod as g
from console import _wrap_line
from logview import LogView

_STATUS_REFRESH_SECONDS = 5


def _log(state):
    settings = state.get('debug_options', {})
    if 'log' not in state:
        state['log'] = LogView(settings.get('path'), settings.get('unit'))
    log = state['log']
    # The daemon may create its log after the viewer has already started.
    if log.error and settings.get('log_paths') and time.monotonic() >= log.next_poll:
        log.path = diagnostics.log_path(settings['log_paths'])
    return log


def leave(state):
    if 'log' in state:
        log = state['log']
        if log.journal:
            log.close()
        elif log.scan:
            log.cancel()
            log.identity = None
        log.next_poll = 0


def close(state):
    if 'log' in state:
        state['log'].close()


def _status(state, rpc_queue):
    now = time.monotonic()
    data = state.get('diagnostics', {})
    source = (data.get('logpath'), (data.get('getblockchaininfo') or {}).get('chain'))
    refresh = now >= state.get('next_diagnostics', 0)
    if not refresh and source == state.get('host_source'):
        return False
    state['host_source'] = source
    state['host_rows'] = diagnostics.host_rows(
        state.get('debug_options', {}), state.setdefault('host_samples', {}),
        logpath=source[0], chain=source[1])
    if refresh:
        state['next_diagnostics'] = now + _STATUS_REFRESH_SECONDS
    if refresh and state.get('online') and not state.get('diagnostics_pending'):
        rpc_queue.put('diagnostics')
        state['diagnostics_pending'] = True
    return True


def tick(state, window, rpc_queue):
    if state.get('debug_status'):
        dirty = _status(state, rpc_queue)
    else:
        dirty = _log(state).poll()
    if state.pop('debug_redraw', False) or dirty:
        draw_window(state, window, rpc_queue, update=False)


def _line(win, y, text, color=0, bold=False):
    # Also sanitize paths, search expressions, RPC warnings and journal messages.
    row = next(_wrap_line(text, g.x - 2))
    win.addstr(y, 1, row, curses.color_pair(color) | (curses.A_BOLD if bold else 0))


def _draw_header(win, log=None):
    if log is None:
        title = 'Debug / Status'
        hints = '(Tab: Log, R: refresh, Esc: back)'
    else:
        title = 'Debug / Log'
        hints = '(Tab: Status, Esc: cancel)' if log.scan else '(Tab: Status, Esc: back)'
        mode = 'LIVE' if log.follow else 'PAUSED   +%d line%s' % (log.new, '' if log.new == 1 else 's')
        x = 1 + len(title) + 4
        win.addstr(0, x, mode, curses.A_BOLD | curses.color_pair(1 if log.follow else 5))
        scan = '  scanning...'
        if log.scan and x + len(mode) + len(scan) < g.x - len(hints) - 1:
            win.addstr(0, x + len(mode), scan, curses.A_BOLD)
    win.addstr(0, 1, title, curses.A_BOLD)
    g.addstr_rjust(win, 0, hints, curses.A_BOLD, 1)


def _draw_hint(win, y, text):
    g.addstr_rjust(win, y, text, curses.A_BOLD | curses.color_pair(5), 1)


def _scroll_markers(win, first_row, above, below):
    if above:
        win.addstr(first_row, 0, '^', curses.color_pair(5))
    if below:
        win.addstr(g.y - 2, 0, 'v', curses.color_pair(5))


def _draw_status(win, state):
    height = g.y - 3
    rows = [(part, color) for text, color in diagnostics.status_rows(state)
            for part in _wrap_line(text, g.x - 2)]
    top = max(0, min(state.get('debug_top', 0), len(rows) - height))
    state['debug_top'] = top
    _draw_header(win)
    _line(win, 1, 'Refresh: %ds' % _STATUS_REFRESH_SECONDS, 5, bold=True)
    if len(rows) > height:
        _draw_hint(win, 1, '(Up/Down  PgUp/PgDn  Home/End)')
    end = min(len(rows), top + height)
    for y, (text, color) in enumerate(rows[top:end], 2):
        _line(win, y, text, color, color == 2)
    _scroll_markers(win, 2, top > 0, end < len(rows))


def _log_hints(width, scanning=False):
    navigation = 'Up/Down  PgUp/PgDn  Home:first  End:live  Space:pause/resume'
    actions = '/:search  I:filter  G:line/time  R:refresh'
    if scanning:
        actions += '  Esc:cancel scan'
    combined = '(%s  %s)' % (navigation, actions)
    if len(combined) <= width:
        return (combined,)
    return '(%s)' % navigation, '(%s)' % actions


def _draw_log(win, state, log, hints):
    settings = state.get('debug_options', {})
    _draw_header(win, log)
    if log.journal:
        source = 'journal: %s  (recent %d lines)' % (log.journal.unit, len(log.journal.entries))
    else:
        source = str(log.path or 'No local log selected')
    prefix = diagnostics.size(log.size) + '   '
    space = g.x - len(prefix) - 2
    if len(source) > space:
        source = '...' + source[-(space - 3):]
    _line(win, 1, prefix + source, 2)
    filters = 'Filter: %s    Search: %s' % (log.filter or 'all', log.query or '-')
    _line(win, 2, log.notice or filters, 5 if log.notice else 0)
    for y, hint in enumerate(hints, 3):
        _draw_hint(win, y, hint)

    first_row = 3 + len(hints)
    height = g.y - 1 - first_row
    if log.error:
        message = log.error + '  (retrying automatically, check --logfile or --journal)'
    elif not log.path and not log.journal:
        message = ('Logging disabled.' if settings.get('local') else 'Remote RPC cannot read debug.log.')
        message += ' Select a local file with --logfile PATH or use --journal UNIT.'
    elif not log.rows:
        if log.scan:
            message = 'Scanning...'
        else:
            message = 'No matching lines' if log.size else 'Waiting for log entries...'
    else:
        message = ''
    if message:
        for i, part in zip(range(height), _wrap_line(message, log.width)):
            _line(win, first_row + i, part, 3 if log.error else 5)
    else:
        for y, (_, _, row, color) in enumerate(log.rows[log.top:log.top+height], first_row):
            _line(win, y, row, color)
        _scroll_markers(win, first_row, log.top or log.older, log.top + height < len(log.rows) or log.newer)


def draw_window(state, window, rpc_queue, update=True):
    win = curses.newwin(g.y - 1, g.x, 0, 0)
    if state.get('debug_status'):
        if update:
            _status(state, rpc_queue)
        _draw_status(win, state)
    else:
        log = _log(state)
        hints = _log_hints(g.x - 2)
        log.resize(g.x - 2, g.y - 4 - len(hints))
        if update:
            log.poll()
        if log.scan:
            # The temporary cancel hint must not resize the reader and restart its scan.
            hints = _log_hints(log.width, scanning=True)
        _draw_log(win, state, log, hints)
    win.refresh()
    footer.draw_window(state, rpc_queue)


def handle_key(key, state, window, rpc_queue):
    status = state.get('debug_status', False)
    log = None if status else _log(state)
    height = g.y - 3 if status else log.height
    movement = {curses.KEY_UP: -1, curses.KEY_DOWN: 1,
                curses.KEY_PPAGE: -height, curses.KEY_NPAGE: height}
    if key == 9:
        leave(state)
        state['debug_status'] = not status
        state['next_diagnostics'] = 0
    elif status:
        if key in movement:
            state['debug_top'] = state.get('debug_top', 0) + movement[key]
        elif key in (curses.KEY_HOME, curses.KEY_END):
            state['debug_top'] = 0 if key == curses.KEY_HOME else 10**9
        elif key in (ord('r'), ord('R')):
            state['next_diagnostics'] = 0
        else:
            return False
    else:
        if key in movement:
            log.scroll(movement[key])
        elif key == curses.KEY_HOME:
            log.home()
        elif key == curses.KEY_END:
            log.live()
        elif key == ord(' '):
            if log.follow:
                log.follow = False
            else:
                log.live()
        elif key in (ord('r'), ord('R')):
            log.next_poll = 0
            log.notice = ''
        elif key == 27 and log.scan:
            log.cancel()
            log.notice = 'Scan cancelled. End: reload latest matches'
        elif key in map(ord, '/iIgG'):
            action, prompt = {
                '/': (log.search, 'Search (* clears): '),
                'i': (log.set_filter, 'Filter (all/error/warning/block/net/wallet/[category]): '),
                'g': (log.jump, 'Line or [YYYY-MM-DD] HH:MM[:SS]: '),
            }[chr(key).lower()]
            value = getstr.getstr(None, g.y - 1, 0, prompt=prompt, clear_on_exit=True)
            if value:
                action('' if key == ord('/') and value == '*' else value)
        else:
            return False
    draw_window(state, window, rpc_queue)
    return True
