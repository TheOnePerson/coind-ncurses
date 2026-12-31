#!/usr/bin/env python
import curses, binascii, re, textwrap, time
from bisect import bisect_right

import global_mod as g
import getstr
import footer
import tx_search


def request(state, rpc_queue, payload, focus_output=None):
    state['pending_txid'] = payload['txid']
    state['focus_output'] = focus_output
    rpc_queue.put(payload)


def follow_output(state):
    detail = state['tx']
    if not detail['outputs'] or 'spend' in state:
        return
    output = detail['outputs'][detail['out_cursor']]
    if output.get('spent') == 'unspendable':
        state['tx_notice'] = 'This output cannot be spent.'
        return
    if state.get('spend_queue') is None:
        state['rpc_error'] = 'Output lookup unavailable.'
        return
    serial = state['spend_serial'] = state.get('spend_serial', 0) + 1
    state['spend'] = dict(id=serial, status='Looking for spending transaction')
    source = dict(id=serial, txid=detail['txid'], vout=output['n'],
                  script=output['scriptPubKey'].get('hex'), blockhash=detail.get('blockhash'))
    if output.get('spender'):
        source['spender'] = output['spender']
    state['spend_queue'].put(source)


def cancel_spend(state):
    active = state.pop('spend', None)
    if active:
        state['spend_queue'].put({'cancel': active['id']})


def cancel_pending(state):
    # The RPC may already be running. Ignore its reply after returning to a list.
    cancel_spend(state)
    state['pending_txid'] = None
    state.pop('focus_output', None)
    if 'tx' in state:
        state['tx']['loaded'] = 1


def select_row(state, index):
    detail = state['tx']
    capacity = (state['y'] - 4) // 2 - 1
    if detail['mode'] == 'inputs':
        detail['cursor'] = index
        detail['offset'] = index - capacity // 2
        draw_inputs(state)
    else:
        _wrap_outputs(detail)
        detail['out_cursor'] = index
        detail['out_offset'] = detail['out_starts'][index] - capacity // 2
        draw_outputs(state)


def scroll(state, direction, page=False, edge=False):
    detail = state.get('tx')
    if not detail:
        return
    inputs = detail['mode'] == 'inputs'
    count = len(detail['vin'] if inputs else detail['outputs'])
    if not count:
        return
    capacity = (state['y'] - 4) // 2 - 1
    step = direction * (capacity if page else 1)
    if inputs:
        cursor = detail['cursor']
        target = max(0, min(cursor + (direction * count if edge else step), count - 1))
        if page:
            detail['offset'] += target - cursor
        detail['cursor'] = target
        draw_inputs(state)
        return

    _wrap_outputs(detail)
    starts = detail['out_starts']
    cursor, offset = detail['out_cursor'], detail['out_offset']
    if edge:
        cursor = count - 1 if direction > 0 else 0
        offset = starts[-1] - capacity if direction > 0 else 0
    elif page:
        # Move by a screenful of text from the first (PgDn) or last (PgUp)
        # visible line of the output. This avoids skipping wrapped lines.
        if direction > 0:
            line = min(starts[-1] - 1, max(starts[cursor], offset) + step)
        else:
            line = max(0, min(starts[cursor + 1], offset + capacity) - 1 + step)
        cursor = bisect_right(starts, line) - 1
        offset += step
    elif ((direction > 0 and starts[cursor + 1] > offset + capacity)
          or (direction < 0 and starts[cursor] < offset)):
        # A long script can fill several screens on its own.
        offset += direction
    else:
        cursor = max(0, min(cursor + direction, count - 1))
    detail.update(out_cursor=cursor, out_offset=offset)
    draw_outputs(state)


def _scroll_marks(win, offset, capacity, count):
    if offset:
        win.addstr(1, 1, '^')
    if offset + capacity < count:
        win.addstr(capacity, 1, 'v')


def _pane_header(win, detail, name, cursor, count):
    active = detail['mode'] == name
    style = curses.A_BOLD | curses.color_pair(3 if active else 5)
    label = '{}: [{:,}/{:,}]'.format(name, cursor + 1 if count else 0, count)
    if name == 'outputs' and count:
        label += ' vout:{}'.format(detail['outputs'][cursor]['n'])
    if active:
        hint = '(Up/Dn, PgUp/PgDn, Home/End, g: row, Enter: view)'
    else:
        hint = '(Tab: switch to)'
    if len(label) + len(hint) + 3 > g.x:
        label = label.split(' vout:')[0]
    if len(label) + len(hint) + 3 > g.x:
        label = label.replace(',', '')
    win.addstr(0, 1, label, style)
    g.addstr_rjust(win, 0, hint, style, 1)


def _selection(win, y, offset, capacity, count):
    marked = (y == 1 and offset) or (y == capacity and offset + capacity < count)
    win.addstr(y, 2 if marked else 1, '>', curses.A_REVERSE | curses.A_BOLD)


def draw_transaction_rows(window, listing, txids, number_format, center=False):
    """Keep the selected transaction visible in a block or mempool list."""
    rows = window.getmaxyx()[0] - 1  # The first line holds the list header.
    cursor = max(0, min(listing.get('cursor', 0), len(txids) - 1))
    offset = cursor - rows // 2 if center else listing.get('offset', 0)
    # Fill the page near either end, then keep the cursor on screen after a resize.
    offset = max(0, min(offset, len(txids) - rows))
    offset = max(cursor - rows + 1, min(offset, cursor))
    listing.update(cursor=cursor, offset=offset)

    for index in range(offset, min(offset + rows, len(txids))):
        y = index - offset + 1
        if index == cursor:
            window.addstr(y, 1, ">", curses.A_REVERSE | curses.A_BOLD)
        elif y == 1 and offset:
            window.addstr(y, 1, "^")
        elif y == rows and index + 1 < len(txids):
            window.addstr(y, 1, "v")
        window.addstr(y, 3, format(index + 1, number_format) + ": " + txids[index])


def output_destination(script):
    if script.get('address'):
        return script['address']
    if script.get('addresses') and script.get('type') == 'pubkeyhash':
        return script['addresses'][0]
    return script.get('asm', script.get('hex', ''))


def _address_hint(state):
    if state.get('search_queue') is None:
        return ''
    return ' or a Bitcoin Cash address' if g.coinmode == 'BCH' else ' or a Bitcoin address'


def can_open_block(detail):
    return (detail.get('confirmations', 0) > 0 and
            (detail.get('blockheight') is not None or bool(detail.get('blockhash'))))


def _transaction_status(detail):
    confirmations = detail.get('confirmations')
    if confirmations is None:
        return 'unconfirmed / mempool'
    location = 'mempool'
    if confirmations > 0:
        height = detail.get('blockheight')
        location = 'Block {:,d}'.format(height) if height is not None else 'Block ?'
    return '{:,d} conf / {}'.format(confirmations, location)


def _summary_hints(detail, navigation, room):
    def group(hints):
        return '(' + ', '.join(hints) + ')' if hints else ''

    # Move whole shortcuts to line two, keeping the block jump beside the block.
    upper, lower = [], ['V: verbose', 'Shift+G: find']
    if can_open_block(detail):
        lower.append('Shift+B: block')
    while lower and len(group(lower)) > room:
        upper.append(lower.pop(0))
    if not upper:
        return group(navigation), group(lower)
    for hint in navigation:
        if len(group(lower + [hint])) <= room:
            lower.append(hint)
        else:
            upper.append(hint)
    return group(upper), group(lower)


def _draw_summary(win, state, amount, back):
    detail = state['tx']
    status = _transaction_status(detail)
    full = dated = status
    if 'time' in detail:
        stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(detail['time']))
        full = stamp + ' / ' + status
        dated = stamp[:10] + ' / ' + status
    navigation = []
    if len(state.get('txid_history', [])) > 1:
        navigation.append('J: back')
    if back:
        navigation.append('Esc: ' + back)
    compact = ['J/Esc: back'] if len(navigation) == 2 else navigation

    # Reserve both margins and a column between data and shortcuts. Shorten
    # the timestamp only if long amounts and return hints cannot coexist.
    width = g.x - 3
    nbytes = detail['size']
    sizes = ('{} bytes ({:.2f} KB)'.format(nbytes, nbytes / 1024),
             '{} bytes'.format(nbytes), '{} B'.format(nbytes))
    for line, hints in ((full, navigation), (full, compact), (dated, compact),
                        (status, compact), (status.replace(',', ''), compact)):
        upper, lower = _summary_hints(detail, hints, width - len(line))
        space = width - len(upper)
        if len(sizes[-1]) + 1 + len(amount) <= space:
            break
    size = next(label for label in sizes if len(label) + 1 + len(amount) <= space)
    # Align the amount with the end of the txid when space permits.
    summary = size + ' ' + amount.rjust(min(70, space) - len(size) - 1)
    win.addstr(1, 1, summary, curses.A_BOLD)
    if upper:
        g.addstr_rjust(win, 1, upper, curses.A_BOLD, 1)
    win.addstr(2, 1, line, curses.A_BOLD)
    g.addstr_rjust(win, 2, lower, curses.A_BOLD, 1)


def draw_window(state, window, rpc_queue):
    # TODO: add transaction locktime, add sequence to inputs
    window.clear()
    window.refresh()
    if tx_search.visible(state):
        tx_search.draw(state)
        footer.draw_window(state, rpc_queue)
        return
    win_header = curses.newwin(3, g.x, 0, 0)
    back = state.get('tx_origin') or ('results' if state.get('address_search') else None)

    unit = g.coin_unit
    if g.testnet:
        unit = g.coin_unit_test
    if 'tx' in state:
        win_header.addstr(0, 1, "txid: " + state['tx']['txid'], curses.A_BOLD)

        output_string = ''
        if 'total_outputs' in state['tx']:
            output_string = "%.8f" % state['tx']['total_outputs'] + " " + unit
            if 'total_inputs' in state['tx']:
                if state['tx']['total_inputs'] == 'coinbase':
                    fee = float(0)
                    output_string += " (coinbase)"
                else: # Verbose mode only
                    try:
                        if float(state['tx']['total_inputs']) == 0:
                            fee = float(0)
                        else:			    
                            fee = float(state['tx']['total_inputs']) - float(state['tx']['total_outputs'])
                    except:
                        fee = float(state['tx']['total_inputs']) - float(state['tx']['total_outputs'])
                    output_string += " + " + "%.8f" % fee + " " + unit + " fee"
            else:
                output_string += " + unknown fee"
        _draw_summary(win_header, state, output_string, back)

        draw_inputs(state)
        draw_outputs(state)

    else:
        if state.get('pending_txid'):
            g.addstr_cjust(win_header, 0, "...waiting for transaction information being processed...", curses.A_BOLD + curses.color_pair(3))
        else:
            win_header.addstr(0, 1, "No transaction loaded.", curses.A_BOLD)
            win_header.addstr(1, 1, 'Press G to enter a transaction ID' + _address_hint(state) + '.', curses.A_BOLD)
        if back:
            win_header.addstr(2, 1, 'Esc: return to ' + back, curses.A_BOLD)

    win_header.refresh()
    footer.draw_window(state, rpc_queue)

def draw_inputs(state):
    window_height = (state['y'] - 4) // 2
    window_width = state['x']
    win_inputs = curses.newwin(window_height, window_width, 3, 0)
    capacity = window_height - 1
    detail = state['tx']
    cursor = detail['cursor'] = max(0, min(detail['cursor'], len(detail['vin']) - 1))
    _pane_header(win_inputs, detail, 'inputs', cursor, len(detail['vin']))
    offset = min(detail['offset'], cursor, len(detail['vin']) - capacity)
    offset = detail['offset'] = max(0, offset, cursor - capacity + 1)
    _scroll_marks(win_inputs, offset, capacity, len(detail['vin']))

    for index in range(offset, offset+window_height-1):
        if index < len(state['tx']['vin']):
            if 'txid' in state['tx']['vin'][index]:

                buffer_string = state['tx']['vin'][index]['txid'] + ":" + "%03d" % state['tx']['vin'][index]['vout']
                if 'prev_tx' in state['tx']['vin'][index]:
                    vout = state['tx']['vin'][index]['prev_tx']

                    if 'value' in vout:
                        destination = output_destination(vout['scriptPubKey'])
                        if len(destination) > window_width - 37:
                            destination = "..." + destination[-(window_width - 40):]
                        buffer_string = "% 14.8f" % vout['value'] + ": " + destination.ljust(34)

                        length = len(buffer_string)
                        if length + 72 < window_width:
                            buffer_string += " " + state['tx']['vin'][index]['txid'] + ":" + "%03d" % state['tx']['vin'][index]['vout']
                        else:
                            buffer_string += " " + state['tx']['vin'][index]['txid'][:(window_width-length-14)] + "[...]:" + "%03d" % state['tx']['vin'][index]['vout']

                y = index + 1 - offset
                if index == cursor and detail['mode'] == 'inputs':
                    _selection(win_inputs, y, offset, capacity, len(detail['vin']))
                win_inputs.addstr(y, 3, buffer_string[:window_width - 4])

            elif 'coinbase' in state['tx']['vin'][index]:
                if index == cursor and detail['mode'] == 'inputs':
                    _selection(win_inputs, index + 1 - offset, offset, capacity, len(detail['vin']))
                coinbase = "[coinbase] " + state['tx']['vin'][index]['coinbase']
                coinbase_string = " [strings] " + binascii.unhexlify(state['tx']['vin'][index]['coinbase']).decode('ascii', 'ignore')

                # strip non-ASCII characters
                coinbase_string = ''.join([x for x in coinbase_string if 31 < ord(x) < 127])

                # The second row can be the bottom line of a small terminal.
                for y, line in enumerate((coinbase, coinbase_string), index + 1 - offset):
                    if len(line) > window_width - 4:
                        line = line[:window_width - 8] + " ..."
                    win_inputs.addstr(y, 3, line)

    win_inputs.refresh()

def _wrap_outputs(detail):
    if detail.get('wrap_width') == g.x:
        return
    lines, starts = [], [0]
    labels = {'confirmed': ' [SPENT]', 'unconfirmed': ' [UNCONFIRMED SPEND]',
              'unspendable': ' [UNSPENDABLE]', False: ' [UNSPENT]'}
    for row, output in enumerate(detail['outputs'], 1):
        text = '{:3d}.{:14.8f}: {}'.format(row, output['value'], output_destination(output['scriptPubKey']))
        text += labels.get(output.get('spent'), '')
        lines.extend(textwrap.wrap(text, g.x - 5))
        starts.append(len(lines))
    detail.update(vout_string=lines, out_starts=starts, wrap_width=g.x)


def draw_outputs(state):
    detail = state['tx']
    window_height = (state['y'] - 4) // 2
    capacity = window_height - 1
    win = curses.newwin(window_height, g.x, 3 + window_height, 0)
    _wrap_outputs(detail)
    lines = detail['vout_string']
    starts = detail['out_starts']
    count = len(detail['outputs'])
    cursor = detail['out_cursor'] = max(0, min(detail['out_cursor'], count - 1))
    _pane_header(win, detail, 'outputs', cursor, count)
    if not count:
        win.refresh()
        return
    # Keep the whole selection visible whenever it fits. If it is taller than
    # the pane, let the user scroll between its first and last screenful.
    lo, hi = sorted((starts[cursor], starts[cursor + 1] - capacity))
    offset = max(lo, min(detail['out_offset'], hi))
    offset = detail['out_offset'] = max(0, min(offset, len(lines) - capacity))
    _scroll_marks(win, offset, capacity, len(lines))
    if detail['mode'] == 'outputs':
        _selection(win, max(0, starts[cursor] - offset) + 1, offset, capacity, len(lines))
    for y, line in enumerate(lines[offset:offset + capacity], 1):
        index = bisect_right(starts, offset + y - 1) - 1
        spent = detail['outputs'][index].get('spent')
        color = curses.color_pair(1 if spent is False else 3) if spent is not None else 0
        win.addstr(y, 3, line[:g.x - 4], color)
    win.refresh()


def draw_input_window(state, window, rpc_queue, allow_row=False):
    hint = _address_hint(state)
    pattern = r'[0-9a-z]{14,90}'
    if g.coinmode == 'BCH':
        pattern = r'(?:(?:bitcoincash|bchtest|bchreg):)?' + pattern
    detail = state.get('tx')
    count = 0
    if allow_row and detail and not tx_search.visible(state):
        count = len(detail['vin'] if detail['mode'] == 'inputs' else detail['outputs'])
    prompt = ' Transaction ID' + hint
    if count:
        prompt = ' Row 1-{:,d}, txid'.format(count) + (' or address' if hint else '')
    value = getstr.getstr(None, state['y'] - 1, 0, prompt=prompt + ' (Esc cancels): ',
                          clear_on_exit=True).strip()
    if not value:
        footer.draw_window(state, rpc_queue)
        return
    if re.fullmatch('[0-9a-fA-F]{64}', value):
        if tx_search.visible(state):
            state.pop('tx_origin', None)
        state['show_results'] = False
        request(state, rpc_queue, {'txid': value.lower()})
    elif count and re.fullmatch('[0-9,]{1,13}', value):
        row = int(value.replace(',', '') or '0')
        if 1 <= row <= count and (value.isdecimal() or value == format(row, ',d')):
            select_row(state, row - 1)
        else:
            state['rpc_error'] = 'Invalid row. Enter a number from 1 to {:,d}.'.format(count)
        footer.draw_window(state, rpc_queue)
        return
    elif state.get('search_queue') is not None and re.fullmatch(pattern, value, re.IGNORECASE | re.ASCII):
        tx_search.start(state, value)
    else:
        state['rpc_error'] = 'Invalid input. Enter a 64-digit hex txid' + hint + '.'
    draw_window(state, window, rpc_queue)
