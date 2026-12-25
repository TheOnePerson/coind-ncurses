"""Session state and ncurses rendering for address results."""
import curses
import time

import global_mod as g


def visible(state):
    return state['mode'] == 'tx' and state.get('show_results', False)


def start(state, address, refresh=False, wallet_entry=None):
    previous = state.get('address_search', {})
    if refresh:
        wallet_entry = previous.get('wallet_entry')
    bch = g.coinmode == 'BCH'
    search = dict(id=previous.get('id', 0) + 1, address=address, rows=[], positions={}, bch=bch,
                  cursor=0, offset=0, running=True, started=time.monotonic(),
                  status='Checking Bitcoin Cash address' if bch else 'Checking address and block filter index')
    if wallet_entry is not None:
        # Show known credits and spends immediately, including while the node indexes.
        search['wallet_entry'] = wallet_entry
        search['rows'] = list(wallet_entry.get('activity', []))
        search['positions'] = {row['txid']: i for i, row in enumerate(search['rows'])}
        search['unverified'] = set(search['positions'])
        if state.get('search_queue') is None:
            search.update(running=False, status='Wallet history only')
            if wallet_entry.get('amount_out') is None:
                search['status'] += ' (some spending transactions may be unavailable)'
    if refresh and previous.get('rows'):
        search['restore'] = previous['rows'][previous['cursor']]['txid']
    state['address_search'] = search
    state['show_results'] = True
    if search['running']:
        state['search_queue'].put({'id': search['id'], 'address': address})


def cancel(state):
    search = state['address_search']
    if search['running']:
        state['search_queue'].put({'cancel': search['id']})
        search.update(running=False, status='Cancelled. Results may be incomplete. R to retry.')


def _merge_rows(search, event):
    rows = search['rows']
    positions = search['positions']
    pending = search.get('unverified')
    selected = rows[search['cursor']]['txid'] if rows else None
    for row in event.get('rows', ()):
        txid = row['txid']
        if txid not in positions:
            positions[txid] = len(rows)
            rows.append(row)
        elif pending and txid in pending:
            if row.get('unspent'):
                # The remaining outputs may be only part of the wallet payment.
                known = rows[positions[txid]]
                row = dict(known, height=row['height'], blockhash=row['blockhash'])
            rows[positions[txid]] = row
            pending.remove(txid)

    if pending is None:
        return
    # A complete scan supersedes the wallet snapshot (e.g. a replaced mempool tx).
    # Keep local history when only part of the chain was available.
    if event.get('complete'):
        rows[:] = [row for row in rows if row['txid'] not in pending]
        pending.clear()
    if event.get('finished') or (event.get('rows') and event['rows'][0].get('height') is None):
        rows.sort(key=lambda r: (r.get('height') is None and not r.get('confirmations'),
                                 r.get('height') or 0, r.get('time', 0)), reverse=True)
        search['positions'] = {row['txid']: i for i, row in enumerate(rows)}
        old = search['cursor']
        search['cursor'] = search['positions'].get(selected, min(old, max(0, len(rows) - 1)))
        search['offset'] = max(0, search['offset'] + search['cursor'] - old)


def receive(state, event):
    search = state.get('address_search')
    if not search or event['address_result'] != search['id'] or not search['running']:
        return
    for key in ('status', 'scanned', 'total', 'error'):
        if key in event:
            search[key] = event[key]
    _merge_rows(search, event)
    restore = search.get('restore')
    center = restore in search['positions']
    if center:
        search['cursor'] = search['positions'][restore]
        search.pop('restore')
    if event.get('finished'):
        search['running'] = False
        search.pop('restore', None)
        if search.get('error') and search.get('unverified'):
            search['status'] = 'Wallet results. ' + search['status']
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
    unit = g.coin_unit_test if state.get('testnet') else g.coin_unit
    amount_label = 'UTXO / net ' if search.get('bch') else 'Net '
    header = '{:>7}  {:10}  {:>8}  {:>18}  '.format('#', 'Date', 'Block', amount_label + unit)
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
        if height is not None:
            block = '{:,}'.format(height)
        elif row.get('confirmations'):
            block = 'Conf.'
        else:
            block = 'Pending' if 'confirmations' in row else 'Mempool'
        amount = row['net']
        text = '{:7,}  {:10}  {:>8}  {:+18.8f}  '.format(index + 1, date, block, amount)
        text += _shorten(row['txid'], width - len(text))
        pair = 5 if height is None and not row.get('confirmations') else (1 if amount > 0 else 3 if amount < 0 else 0)
        style = curses.color_pair(pair)
        if index == cursor:
            style |= curses.A_REVERSE | curses.A_BOLD
        win.addstr(index - offset + 3, 1, text[:width], style)
    if not rows and not search['running'] and not search.get('error'):
        empty = ('No matching unspent outputs or mempool transactions.' if search.get('bch')
                 else 'No transactions found in the scanned range.')
        win.addstr(3, 1, empty)
    escape = 'wallet' if 'wallet_entry' in search else ('stop' if search['running'] else 'back')
    refresh = 'R:refresh  ' if state.get('search_queue') is not None else ''
    if search.get('opening'):
        hint = 'Esc: cancel opening transaction'
    elif rows:
        hint = 'Up/Dn PgUp/Dn Home/End  g:row Enter:view ' + refresh + 'Shift+G:find Esc:' + escape
    else:
        hint = 'G: new search   ' + refresh + 'Esc: ' + escape
    win.addstr(state['y'] - 2, 1, hint[:width], curses.A_BOLD | curses.color_pair(5))
    win.refresh()
