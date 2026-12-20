"""Session state and ncurses rendering for Bitcoin address results."""
import curses
import time

import global_mod as g


def visible(state):
    return state['mode'] == 'tx' and state.get('show_results', False)


def start(state, address, refresh=False):
    previous = state.get('address_search', {})
    search = dict(id=previous.get('id', 0) + 1, address=address, rows=[], positions={},
                  cursor=0, offset=0, running=True, started=time.monotonic(),
                  status='Checking address and block filter index')
    if refresh and previous.get('rows'):
        search['restore'] = previous['rows'][previous['cursor']]['txid']
    state['address_search'] = search
    state['show_results'] = True
    state['search_queue'].put({'id': search['id'], 'address': address})


def cancel(state):
    search = state['address_search']
    if search['running']:
        state['search_queue'].put({'cancel': search['id']})
        search.update(running=False, status='Cancelled. Results may be incomplete. R to retry.')


def receive(state, event):
    search = state.get('address_search')
    if not search or event['address_result'] != search['id'] or not search['running']:
        return
    for key in ('status', 'scanned', 'total', 'error'):
        if key in event:
            search[key] = event[key]
    for row in event.get('rows', ()):
        txid = row['txid']
        if txid not in search['positions']:
            search['positions'][txid] = len(search['rows'])
            search['rows'].append(row)
    restore = search.get('restore')
    center = restore in search['positions']
    if center:
        search['cursor'] = search['positions'][restore]
        search.pop('restore')
    if event.get('finished'):
        search['running'] = False
        search.pop('restore', None)
    if visible(state):
        draw(state, center=center)


def _shorten(text, width):
    if len(text) <= width:
        return text
    left = (width - 3) // 2
    return text[:left] + '...' + text[-(width - left - 3):]


def _status(search):
    if search.get('opening'):
        return 'Loading transaction...'
    if not search['running']:
        return search['status']
    elapsed = int(time.monotonic() - search['started'])
    text = search['status']
    if search.get('total'):
        fraction = min(1, search['scanned'] / search['total'])
        bar = ('#' * int(fraction * 10)).ljust(10, '-')
        text += ' [{}] {:.1%} {:,}/{:,}'.format(bar, fraction, search['scanned'], search['total'])
    return '{}  {:02d}:{:02d}'.format(text, *divmod(elapsed, 60))


def draw(state, center=False):
    search = state['address_search']
    rows = search['rows']
    width = g.x - 2
    capacity = state['y'] - 5
    g.viewport_height = capacity + 1
    win = curses.newwin(state['y'] - 1, g.x, 0, 0)
    count = '{:,} tx'.format(len(rows))
    available = width - len(count) - 1
    address = search['address']
    label = 'Address: ' if len(address) + 9 <= available else ''
    win.addstr(0, 1, label + _shorten(address, available - len(label)), curses.A_BOLD)
    g.addstr_rjust(win, 0, count, curses.A_BOLD, 1)
    color = curses.color_pair(3 if search.get('error') else 5)
    win.addstr(1, 1, _status(search).replace('\n', ' ')[:width], color)
    header = '{:>7}  {:10}  {:>8}  {:>18}  '.format('#', 'Date', 'Block', 'Net BTC')
    win.addstr(2, 1, header + 'Transaction ID', curses.A_BOLD)

    cursor = search['cursor']
    offset = cursor - capacity // 2 if center else search['offset']
    offset = max(0, min(offset, cursor, len(rows) - capacity))
    offset = max(offset, cursor - capacity + 1)
    search['offset'] = offset
    for index in range(offset, min(offset + capacity, len(rows))):
        row = rows[index]
        date = time.strftime('%Y-%m-%d', time.localtime(row['time'])) if 'time' in row else ''
        height = row['height']
        block = 'Mempool' if height is None else '{:,}'.format(height)
        amount = row['net']
        text = '{:7,}  {:10}  {:>8}  {:+18.8f}  '.format(index + 1, date, block, amount)
        text += _shorten(row['txid'], width - len(text))
        pair = 5 if height is None else (1 if amount > 0 else 3 if amount < 0 else 0)
        style = curses.color_pair(pair)
        if index == cursor:
            style |= curses.A_REVERSE | curses.A_BOLD
        win.addstr(index - offset + 3, 1, text[:width], style)
    if not rows and not search['running'] and not search.get('error'):
        win.addstr(3, 1, 'No transactions found in the scanned range.')
    escape = 'stop' if search['running'] else 'back'
    if search.get('opening'):
        hint = 'Esc: cancel opening transaction'
    elif rows:
        hint = 'Up/Dn PgUp/Dn Home/End  g:row  Enter:view  R:refresh  Shift+G:find  Esc:' + escape
    else:
        hint = 'G: new search   R: refresh   Esc: ' + escape
    win.addstr(state['y'] - 2, 1, hint[:width], curses.A_BOLD | curses.color_pair(5))
    win.refresh()
