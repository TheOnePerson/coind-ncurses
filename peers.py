"""Peer list, selection and read-only connection details."""
from collections import Counter
import curses
import time

import footer
import global_mod as g
import peer_info
from console import _wrap_line


REFRESH_SECONDS = 10
LIST_HEADER = 4
DETAIL_HEADER = 2
FILTERS = ('All', 'IPv4', 'IPv6', 'Tor', 'Inbound', 'Outbound')
SORTS = ('ID', 'Network', 'Duration', 'Ping', 'Recv', 'Sent')
SORT_FIELDS = {'ID': 'id', 'Duration': 'conntime', 'Ping': 'pingtime',
               'Recv': 'bytesrecv', 'Sent': 'bytessent'}


class PeerView:
    def __init__(self):
        self.peers = []
        self.rows = []
        self.cursor = self.offset = 0
        self.filter = 'All'
        self.sort = 'ID'
        self.detail = None
        self.detail_top = 0
        self.disconnected_at = None
        self.updated = None
        self.error = None
        self.pending = False
        self.next_refresh = 0

    def _order(self, peer):
        # Older connections and larger transfers first. Missing fields sort last.
        if self.sort == 'Network':
            value = peer_info.NETWORKS.index(peer_info.network(peer))
        else:
            value = peer.get(SORT_FIELDS[self.sort])
        if value is not None and self.sort in ('Recv', 'Sent'):
            value = -value
        return value is None, value, peer.get('id') or 0

    def rebuild(self, filtering=False):
        previous = peer_info.identity(self.rows[self.cursor]) if self.rows else None
        rows = self.peers
        if self.filter != 'All':
            category = peer_info.direction if self.filter in ('Inbound', 'Outbound') else peer_info.network
            rows = [peer for peer in rows if category(peer) == self.filter]
        self.rows = sorted(rows, key=self._order)
        # Preserve both the connection and its position on screen where possible.
        fallback = 0 if filtering else min(self.cursor, max(0, len(self.rows) - 1))
        target = next((i for i, peer in enumerate(self.rows)
                       if peer_info.identity(peer) == previous), fallback)
        self.offset = max(0, self.offset + target - self.cursor)
        self.cursor = target

    def receive(self, peers, error=None):
        self.pending = False
        self.error = error
        if error is not None:
            return
        self.peers = peers
        self.rebuild()
        if self.detail is not None and self.disconnected_at is None:
            # Never substitute the neighbouring row for a lost connection.
            current = self.rows[self.cursor] if self.rows else None
            if (current is None or peer_info.identity(current) != peer_info.identity(self.detail)
                    or current.get('conntime') != self.detail.get('conntime')):
                # IDs can be reused if the daemon restarted.
                self.disconnected_at = self.updated
            else:
                self.detail = current
        self.updated = time.time()

    def cycle_filter(self):
        # Keep a selected network available even when its last peer leaves.
        networks = {peer_info.network(peer) for peer in self.peers}
        filters = FILTERS + tuple(net for net in peer_info.NETWORKS if net not in FILTERS
                                  and (net in networks or net == self.filter))
        self.filter = filters[(filters.index(self.filter) + 1) % len(filters)]
        self.rebuild(filtering=True)

    def cycle_sort(self):
        self.sort = SORTS[(SORTS.index(self.sort) + 1) % len(SORTS)]
        self.rebuild()

    def open_detail(self, step=0):
        if not self.rows:
            return
        target = self.cursor + step
        if self.disconnected_at is not None:
            # J/K navigate either side of the gap left by the missing peer.
            previous = self._order(self.detail)
            gap = next((i for i, peer in enumerate(self.rows)
                        if self._order(peer) >= previous), len(self.rows))
            target = gap - 1 if step < 0 else gap
        if 0 <= target < len(self.rows):
            self.cursor = target
            self.detail = self.rows[target]
            self.detail_top = 0
            self.disconnected_at = None

    def move(self, key):
        detail = self.detail is not None
        height = g.y - 1 - (DETAIL_HEADER if detail else LIST_HEADER)
        position = self.detail_top if detail else self.cursor
        if key == curses.KEY_HOME:
            target = 0
        elif key == curses.KEY_END:
            target = len(_detail_lines(self.detail, time.time())) if detail else len(self.rows) - 1
        else:
            step = height if key in (curses.KEY_PPAGE, curses.KEY_NPAGE) else 1
            target = position + (-step if key in (curses.KEY_UP, curses.KEY_PPAGE) else step)
        if detail:
            self.detail_top = max(0, target)
        elif self.rows:
            self.cursor = max(0, min(target, len(self.rows) - 1))
            if key in (curses.KEY_PPAGE, curses.KEY_NPAGE):
                self.offset += self.cursor - position


def refresh(state, rpc_queue):
    view = state['peer_view']
    if state.get('online') is not False and rpc_queue is not None and not view.pending:
        rpc_queue.put('getpeerinfo')
        view.pending = True
        view.next_refresh = time.monotonic() + REFRESH_SECONDS


def tick(state, window, rpc_queue):
    if time.monotonic() >= state['peer_view'].next_refresh:
        refresh(state, rpc_queue)
    draw_window(state, window, rpc_queue)


def handle_key(key, state, window, rpc_queue):
    view = state['peer_view']
    if key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_HOME, curses.KEY_END,
               curses.KEY_PPAGE, curses.KEY_NPAGE):
        view.move(key)
    elif view.detail is not None:
        if key == 27:
            view.detail = view.disconnected_at = None
        elif key in (ord('j'), ord('J'), ord('k'), ord('K')):
            view.open_detail(-1 if key in (ord('j'), ord('J')) else 1)
        else:
            return False
    elif key in (curses.KEY_ENTER, 10, 13):
        view.open_detail()
    elif key in (ord('i'), ord('I')):
        view.cycle_filter()
    elif key in (ord('s'), ord('S')):
        view.cycle_sort()
    else:
        return False
    draw_window(state, window, rpc_queue)
    return True


def _layout(rows, sort, now):
    """Reserve numeric widths, then share remaining space between address and client."""
    id_width = max((len(str(peer.get('id', ''))) for peer in rows), default=0)
    oldest = min((peer.get('conntime') or now for peer in rows), default=now)
    widths = {'ID': min(10, max(5, id_width)), 'Dir': 3, 'Net': 5, 'Address': 21,
              'Client': 11, 'Recv': 8, 'Sent': 8, 'Ping': 7,
              'Duration': max(8, len(peer_info.duration(oldest, now))), 'Headers': 8}
    space = g.x - 5  # Margin, scroll and selection markers, gap, right margin.
    if sum(widths.values()) + len(widths) - 1 > space:
        del widths['Headers']
    if sum(widths.values()) + len(widths) - 1 > space:
        # Always show the value being sorted, even on an 80-column terminal.
        for field in ('Recv', 'Sent'):
            if sort != field:
                del widths[field]
        if sort in ('Recv', 'Sent') and sum(widths.values()) + len(widths) - 1 > space:
            del widths['Ping']
    gap = 2 if sum(widths.values()) + 2 * (len(widths) - 1) <= space else 1
    extra = space - sum(widths.values()) - gap * (len(widths) - 1)
    longest = max((len(peer.get('addr') or '') for peer in rows), default=0)
    address_extra = max(0, min((extra + 1) // 2, longest - widths['Address']))
    widths['Address'] += address_extra
    widths['Client'] += extra - address_extra
    return widths, gap


def _cell(name, value, width):
    # One terminal cell per character, including for untrusted user agents.
    value = ''.join(c if ' ' <= c <= '~' else '?' for c in value)
    if len(value) > width:
        if name == 'Address':
            # Leave room for the .onion suffix and port even at 79 columns.
            tail = max(14, (width - 3) // 2)
            value = value[:width - tail - 3] + '...' + value[-tail:]
        else:
            value = value[:width - 3] + '...'
    if name in ('Dir', 'Net', 'Address', 'Client'):
        return value.ljust(width)
    return value.rjust(width)


def _row(win, y, layout, fields=None):
    widths, gap = layout
    x = 4
    for name, width in widths.items():
        if fields is None:
            value, style = name, curses.A_BOLD | curses.color_pair(5)
        else:
            value = fields[name]
            style = curses.color_pair(2) if name == 'Net' and value == 'Tor' else 0
        win.addstr(y, x, _cell(name, value, width), style)
        x += width + gap


def _header(win, y, text, hint, style=0, hint_style=curses.A_BOLD):
    if hint:
        g.addstr_rjust(win, y, hint, hint_style, 1)
    space = g.x - len(hint) - 3
    if len(text) > space:
        text = text.replace('   ', ' ').replace(': ', ':')
    win.addstr(y, 1, text[:space], style)


def _markers(win, first, top, count):
    if top:
        win.addstr(first, 1, '^')
    if top + g.y - first - 1 < count:
        win.addstr(g.y - 2, 1, 'v')


def _draw_list(win, view, now, status):
    yellow = curses.A_BOLD | curses.color_pair(5)
    count = len(view.rows)
    total = str(count) if view.filter == 'All' else '%d of %d' % (count, len(view.peers))
    directions = Counter(map(peer_info.direction, view.rows))
    title = 'Connected peers: %s   In: %d   Out: %d   %s' % (
        total, directions['Inbound'], directions['Outbound'], status)
    _header(win, 0, title, '(P: refresh)', curses.A_BOLD)
    nets = Counter(map(peer_info.network, view.rows))
    summary = '   '.join('%s: %d' % (name, nets[name]) for name in peer_info.NETWORKS
                         if nets[name] or name in ('IPv4', 'IPv6', 'Tor'))
    _header(win, 1, summary, '(I: filter, S: sort)', hint_style=yellow)
    order = {'Duration': ' desc', 'Ping': ' asc', 'Recv': ' desc', 'Sent': ' desc'}
    options = 'Filter: %s  Sort: %s%s' % (view.filter, view.sort, order.get(view.sort, ''))
    _header(win, 2, options, '(Up/Dn PgUp/PgDn Home/End, Enter: view)', hint_style=yellow)
    layout = _layout(view.rows, view.sort, now)
    _row(win, LIST_HEADER - 1, layout)
    if not count:
        if view.updated is None:
            text = 'Waiting for peer information...' if view.pending else 'No peer information loaded.'
        else:
            text = 'No matching peers.' if view.peers else 'No connected peers.'
        win.addstr(LIST_HEADER, 3, text)
        return
    height = g.y - LIST_HEADER - 1
    view.offset = max(0, view.cursor - height + 1, min(view.offset, view.cursor, count - height))
    for index in range(view.offset, min(count, view.offset + height)):
        y = LIST_HEADER + index - view.offset
        if index == view.cursor:
            win.addstr(y, 2, '>', curses.A_REVERSE | curses.A_BOLD)
        _row(win, y, layout, peer_info.columns(view.rows[index], now))
    _markers(win, LIST_HEADER, view.offset, count)


def _detail_lines(peer, now):
    lines = []
    for label, value in peer_info.details(peer, now):
        if value is None:
            if lines:
                lines.append(('', False))
            lines.append((label, True))
        elif label == 'Address' and len(value) > g.x - 22:
            # Keep even a full onion address with port copyable at 79 columns.
            lines.append((label, False))
            lines.extend(('  ' + part, False) for part in _wrap_line(value, g.x - 6))
        else:
            for part in _wrap_line(str(value), g.x - 22):
                lines.append(('%-18s%s' % (label, part), False))
                label = ''
    # Avoid scrolling solely for the blank separators between sections.
    height = g.y - DETAIL_HEADER - 1
    if len(lines) > height:
        compact = [line for line in lines if line[0]]
        if len(compact) <= height:
            return compact
    return lines


def _draw_detail(win, view, now, status):
    title = 'Peer #%s' % view.detail.get('id', '-')
    _header(win, 0, title, '(J/K: prev/next, P: refresh, Esc: back)', curses.A_BOLD)
    if view.disconnected_at is not None:
        win.addstr(0, len(title) + 4, 'Disconnected', curses.A_BOLD | curses.color_pair(3))
        now = view.disconnected_at
        status = 'Last snapshot: ' + time.strftime('%H:%M:%S', time.localtime(now))
    lines = _detail_lines(view.detail, now)
    height = g.y - DETAIL_HEADER - 1
    hint = '(Up/Down PgUp/PgDn Home/End)' if len(lines) > height else ''
    _header(win, 1, status, hint, hint_style=curses.A_BOLD | curses.color_pair(5))
    view.detail_top = max(0, min(view.detail_top, len(lines) - height))
    for y, (text, heading) in enumerate(lines[view.detail_top:view.detail_top + height], DETAIL_HEADER):
        if text:
            win.addstr(y, 3, text, curses.A_BOLD | curses.color_pair(2) if heading else 0)
    _markers(win, DETAIL_HEADER, view.detail_top, len(lines))


def draw_window(state, window, rpc_queue=None):
    view = state['peer_view']
    win = curses.newwin(g.y - 1, g.x, 0, 0)
    now = time.time()
    status = 'Refresh: %ds' % REFRESH_SECONDS
    if state.get('online') is False or view.error:
        now = view.updated or now
        status = 'Offline' if state.get('online') is False else 'Refresh failed'
    if view.detail is None:
        _draw_list(win, view, now, status)
    else:
        _draw_detail(win, view, now, status)
    win.refresh()
    footer.draw_window(state, rpc_queue)
