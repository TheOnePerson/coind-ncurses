"""Known chain tips, their divergence from the active chain and header details."""
from collections import Counter
import curses
import time

import footer
import global_mod as g
from list_view import LIST_HEADER, ListView, header


SORTS = ('Height', 'Length', 'Fork point', 'Status')
VALIDATION = {
    'active': 'Tip of the active chain',
    'valid-fork': 'Fully validated side branch',
    'headers-only': 'Valid headers, some block data missing',
    'valid-headers': 'Block data available, validation incomplete',
    'invalid': 'Branch contains an invalid block',
    'parked': 'Branch contains a parked block',
}
STATUS_COLORS = {'active': 1, 'invalid': 3, 'headers-only': g.PALE_YELLOW_PAIR,
                 'valid-headers': g.PALE_YELLOW_PAIR, 'parked': g.PALE_YELLOW_PAIR}


def _status(tip):
    name = tip.get('status')
    return name if isinstance(name, str) and name.isascii() and name.isprintable() and name else 'unknown'


def fork_point(tip):
    height, length = tip.get('height'), tip.get('branchlen')
    if height is not None and length and 0 < length <= height and _status(tip) != 'active':
        return height - length


def _number(value):
    return format(value, ',') if value is not None else '-'


def _blocks(delta):
    return '{:+,d} {}'.format(delta, 'block' if abs(delta) == 1 else 'blocks')


def format_hash(blockhash, width):
    """Preserve the identifying suffix. Dots only stand for omitted non-padding digits."""
    if width <= 0:
        return ''
    if not blockhash:
        return '-'
    digits = blockhash.lstrip('0')
    zeros = len(blockhash) - len(digits)
    prefix = '[0*%d]' % zeros if zeros else ''
    if len(prefix) + len(digits) <= width:
        return prefix + digits
    if not digits:
        return blockhash[:width]
    if len(digits) <= width:
        return digits
    # Reserve at least the last eight digits before spending space on the count.
    if width < len(prefix) + 3 + 8:
        prefix = ''
    if width <= 3:
        return digits[-width:]
    available = width - len(prefix) - 3
    return prefix + '...' + digits[-available:]


class ForkView(ListView):
    def __init__(self):
        super().__init__()
        self.tips = []
        self.active = {}
        self.counts = Counter()
        self.points = Counter()
        self.filter = 'All'
        self.sort = 'Height'
        self.updated = None
        self.revision = 0
        self.pending = set()
        self.details = {}

    def _order(self, tip):
        height = tip.get('height')
        if self.sort == 'Status':
            value = _status(tip)
        elif self.sort == 'Fork point':
            value = fork_point(tip)
        elif self.sort == 'Length':
            value = tip.get('branchlen')
        else:
            value = height
        # The default order starts with the active chain, even during sync.
        active_first = self.sort == 'Height' and _status(tip) == 'active'
        if value is not None and self.sort != 'Status':
            value = -value
        return not active_first, value is None, value, -(height or 0), tip.get('hash') or ''

    def rebuild(self, filtering=False):
        rows = [tip for tip in self.tips if self.filter == 'All' or _status(tip) == self.filter]
        rows.sort(key=self._order)
        found = self.replace_rows(rows, lambda tip: tip.get('hash'), filtering)
        if self.detail is not None:
            # Never display a neighbouring branch as if it were the same tip.
            if found:
                self.detail = self.rows[self.cursor]
            else:
                self.close_detail()

    def receive(self, tips):
        self.tips = tips
        self.active = next((tip for tip in tips if _status(tip) == 'active'), {})
        self.counts = Counter(map(_status, tips))
        self.points = Counter(map(fork_point, tips))
        # Size numeric columns once for the whole list so the hash stays put while scrolling.
        height = max((tip.get('height') or 0 for tip in tips), default=0)
        length = max((tip.get('branchlen') or 0 for tip in tips), default=0)
        self.widths = (max(6, len(_number(height))), max(6, len(_number(length))),
                       max(10, len(_number(height))), 13)
        self.updated = time.time()
        self.revision += 1
        self.pending.clear()
        self.rebuild()
        # Keep a scrolled detail page in place while reloading. A reorg can
        # change the fork point even if the selected tip hash is unchanged.
        selected = self.detail.get('hash') if self.detail else None
        previous = self.details.get(selected)
        self.details.clear()
        if previous and previous.get('fork_point') == fork_point(self.detail):
            self.details[selected] = previous

    def cycle_filter(self):
        statuses = set(self.counts)
        if self.filter != 'All':
            statuses.add(self.filter)
        filters = ['All'] + [name for name in VALIDATION if name in statuses]
        filters.extend(sorted(statuses.difference(VALIDATION)))
        self.filter = filters[(filters.index(self.filter) + 1) % len(filters)]
        self.rebuild(filtering=True)

    def cycle_sort(self):
        self.sort = SORTS[(SORTS.index(self.sort) + 1) % len(SORTS)]
        self.rebuild()

    def open_detail(self, step=0):
        target = self.cursor + step
        if 0 <= target < len(self.rows):
            self.cursor = target
            self.detail = self.rows[target]
            self.detail_top = 0

    def request_detail(self, rpc_queue):
        blockhash = self.detail.get('hash')
        if not blockhash or blockhash in self.pending:
            return
        if self.details.get(blockhash, {}).get('revision') == self.revision:
            return
        self.pending.add(blockhash)
        rpc_queue.put({'fork_detail': blockhash, 'revision': self.revision,
                       'fork_point': fork_point(self.detail)})

    def receive_detail(self, result):
        blockhash = result['fork_detail']
        if result['revision'] != self.revision or blockhash not in self.pending:
            return False
        self.pending.remove(blockhash)
        self.details[blockhash] = result
        return self.detail is not None and blockhash == self.detail.get('hash')


def handle_key(key, state, window, rpc_queue):
    if not state['fork_view'].handle_key(key):
        return False
    draw_window(state, window, rpc_queue)
    return True


def _summary(counts):
    groups = [('Active', counts['active']), ('Valid', counts['valid-fork']),
              ('Headers', counts['headers-only'] + counts['valid-headers']),
              ('Invalid', counts['invalid']), ('Parked', counts['parked']),
              ('Other', sum(n for name, n in counts.items() if name not in VALIDATION))]
    return '   '.join('%s: %d' % (name, count) for name, count in groups if count)


def _row(win, y, widths, tip=None):
    if tip is None:
        values = ('Height', 'Length', 'Fork point', 'Status')
        style = curses.A_BOLD | curses.color_pair(5)
    else:
        status = _status(tip)
        values = (_number(tip.get('height')), _number(tip.get('branchlen')),
                  _number(fork_point(tip)), status)
        color = STATUS_COLORS.get(status)
        style = curses.color_pair(color) if color else 0
        if status in ('active', 'invalid'):
            style |= curses.A_BOLD
    x = 4
    for i, (value, width) in enumerate(zip(values, widths)):
        win.addstr(y, x, value[:width].rjust(width) if i < 3 else value[:width], style)
        x += width + 2
    text = 'Tip hash' if tip is None else format_hash(tip.get('hash'), g.x - x - 1)
    win.addstr(y, x, text, style)


def _draw_list(win, view, status):
    yellow = curses.A_BOLD | curses.color_pair(5)
    total = str(len(view.tips)) if view.filter == 'All' else '%d of %d' % (len(view.rows), len(view.tips))
    title = 'Chain tips: %s   Active: %s   %s' % (total, _number(view.active.get('height')), status)
    header(win, 0, title, '(F: refresh)', curses.A_BOLD)
    header(win, 1, _summary(view.counts), '(I: filter, S: sort)', hint_style=yellow)
    options = 'Filter: %s   Sort: %s' % (view.filter, view.sort)
    hint = '(Up/Dn PgUp/PgDn Home/End, Enter: view)'
    if view.sort != 'Status' and len(options) + len(hint) + 8 <= g.x:
        options += ' desc'
    header(win, 2, options, hint, hint_style=yellow)
    _row(win, LIST_HEADER - 1, view.widths)
    if not view.rows:
        text = 'No matching tips.' if view.tips else 'No chain tips returned.'
        win.addstr(LIST_HEADER, 3, text)
    for y, tip in view.visible_rows(win):
        _row(win, y, view.widths, tip)


def _detail_fields(view):
    tip = view.detail
    status, height = _status(tip), tip.get('height')
    blockhash = tip.get('hash')
    point = fork_point(tip)
    result = view.details.get(blockhash, {})
    yield 'Branch information', None
    yield 'Status', status
    yield 'Validation', VALIDATION.get(status, 'Unknown status')
    yield 'Height', _number(height)
    if status != 'active':
        yield 'Branch length', _number(tip.get('branchlen'))
        if point is not None:
            yield 'Last common block', _number(point)
            yield 'First forked block', _number(point + 1)
            count = view.points[point]
            yield 'Same fork point', '1 known tip' if count == 1 else '%d known tips' % count

        active = view.active.get('height')
        if active is not None and height is not None:
            yield 'Chain comparison', None
            if point is not None:
                yield _number(point), ''
                yield '  |-- Active chain', '%s  ->  %s' % (_blocks(active - point), _number(active))
                yield '  +-- Selected fork', '%s  ->  %s' % (_blocks(height - point), _number(height))
            else:
                yield 'Active height', _number(active)
            yield 'Height difference', _blocks(height - active)
        if result.get('common_hash'):
            yield 'Common block hash', result['common_hash']

    yield 'Tip information', None
    yield 'Hash', blockhash or '-'
    info = result.get('header')
    if not info:
        yield 'Block header', 'Loading...' if blockhash in view.pending else 'Unavailable'
        return
    timestamp = info.get('time')
    if timestamp is not None:
        yield 'Block time (UTC)', time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(timestamp))
    yield 'Difficulty', _number(info.get('difficulty'))
    yield 'Chainwork', info.get('chainwork') or '-'
    yield 'Version', str(info.get('version', '-'))
    yield 'Nonce', _number(info.get('nonce'))
    # A header without block data can report nTx=0.
    yield 'Transactions', _number(info.get('nTx') or None)
    yield 'Merkle root', info.get('merkleroot') or '-'
    yield 'Previous block', info.get('previousblockhash') or '-'


def draw_window(state, window, rpc_queue=None):
    view = state['fork_view']
    win = curses.newwin(g.y - 1, g.x, 0, 0)
    loading = 'forks' in state.get('loading', {})
    offline = state.get('online') is False
    if view.updated is None:
        if loading:
            win.addstr(0, 1, 'Loading chain tips...', curses.A_BOLD)
        else:
            win.addstr(0, 1, 'No chain tip information loaded.', curses.A_BOLD | curses.color_pair(3))
            win.addstr(1, 1, 'Press F to refresh.', curses.A_BOLD)
    else:
        status = 'Updated: ' + time.strftime('%H:%M:%S', time.localtime(view.updated))
        if offline:
            status = 'Offline   ' + status
        elif loading:
            status = 'Refreshing...'
        if view.detail is None:
            _draw_list(win, view, status)
        else:
            if not offline and not loading and rpc_queue is not None:
                view.request_detail(rpc_queue)
            if view.detail.get('hash') in view.pending:
                status = 'Loading block header...'
            title = 'Chain tip #%d of %d' % (view.cursor + 1, len(view.rows))
            header(win, 0, title, '(J/K: prev/next, F: refresh, Esc: back)', curses.A_BOLD)
            view.draw_fields(win, status, _detail_fields(view), label_width=22)
    win.refresh()
    footer.draw_window(state, rpc_queue)
