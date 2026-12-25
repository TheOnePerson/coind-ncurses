#!/usr/bin/env python
import curses, binascii, re, textwrap, time

import global_mod as g
import getstr
import footer
import tx_search


def request(state, rpc_queue, payload):
    state['pending_txid'] = payload['txid']
    rpc_queue.put(payload)


def cancel_pending(state):
    # The RPC may already be running. Ignore its reply after returning to a list.
    state['pending_txid'] = None
    if 'tx' in state:
        state['tx']['loaded'] = 1


def scroll(state, direction, page=False):
    detail = state.get('tx')
    if not detail:
        return
    capacity = (state['y'] - 4) // 2 - 1
    step = direction * (capacity if page else 1)
    if detail['mode'] == 'inputs':
        cursor = detail['cursor']
        target = max(0, min(cursor + step, len(detail['vin']) - 1))
        if page:
            detail['offset'] += target - cursor
        detail['cursor'] = target
        draw_inputs(state)
    else:
        detail['out_offset'] += step
        draw_outputs(state)


def _scroll_marks(win, offset, capacity, count):
    if offset:
        win.addstr(1, 1, '^')
    if offset + capacity < count:
        win.addstr(capacity, 1, 'v')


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
        win_header.addstr(1, 1, str(state['tx']['size']) + " bytes (" + "{:.2f}".format(float(state['tx']['size'])/1024.0) + " KB)       ", curses.A_BOLD)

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
            win_header.addstr(1, 26, output_string.rjust(45), curses.A_BOLD)

        if 'time' in state['tx']:
            output_string = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(state['tx']['time']))
        else:
            output_string = ""
        if 'confirmations' in state['tx']:
            output_string += ("" if not len(output_string) else " / ") + "{:,d}".format(int(state['tx']['confirmations'])) + " conf"
        else:
            output_string += ("" if not len(output_string) else " / ") + "unconfirmed"
        hint = 'V:verbose  G:find'
        if len(state.get('txid_history', [])) > 1:
            hint += '  J:back'
        if back:
            hint += '  Esc:' + back
        win_header.addstr(2, 1, output_string[:g.x - len(hint) - 3], curses.A_BOLD)
        g.addstr_rjust(win_header, 2, hint, curses.A_BOLD, 1)

        draw_inputs(state)
        draw_outputs(state)

    else:
        if rpc_queue.qsize() > 0:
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
    if state['tx']['mode'] == 'inputs':
        win_inputs.addstr(0, 1, "inputs: [" + str(len(state['tx']['vin'])) + "]", curses.A_BOLD + curses.color_pair(3))
        g.addstr_rjust(win_inputs, 0, "(Up/Dn PgUp/PgDn: select, Enter:view)", curses.A_BOLD + curses.color_pair(3), 1)
    else:
        win_inputs.addstr(0, 1, "inputs: [" + str(len(state['tx']['vin'])) + "]", curses.A_BOLD + curses.color_pair(5))
        g.addstr_rjust(win_inputs, 0, "(TAB: switch to)", curses.A_BOLD + curses.color_pair(5), 1)

    capacity = window_height - 1
    detail = state['tx']
    cursor = detail['cursor']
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
                if index == cursor:
                    marked = (y == 1 and offset) or (y == capacity and index + 1 < len(detail['vin']))
                    win_inputs.addstr(y, 2 if marked else 1, ">", curses.A_REVERSE + curses.A_BOLD)
                win_inputs.addstr(y, 3, buffer_string[:window_width - 4])

            elif 'coinbase' in state['tx']['vin'][index]:
                coinbase = "[coinbase] " + state['tx']['vin'][index]['coinbase']
                coinbase_string = " [strings] " + binascii.unhexlify(state['tx']['vin'][index]['coinbase']).decode('ascii', 'ignore')

                # strip non-ASCII characters
                coinbase_string = ''.join([x for x in coinbase_string if 31 < ord(x) < 127])

                # The second row can be the bottom line of a small terminal.
                for y, line in enumerate((coinbase, coinbase_string), index + 1 - offset):
                    if len(line) > window_width - 2:
                        line = line[:window_width - 6] + " ..."
                    win_inputs.addstr(y, 1, line)

    win_inputs.refresh()

def draw_outputs(state):
    detail = state['tx']
    window_height = (state['y'] - 4) // 2
    capacity = window_height - 1
    win = curses.newwin(window_height, g.x, 3 + window_height, 0)
    if 'outputs' in detail and detail.get('wrap_width') != g.x:
        detail['vout_string'] = [line for output in detail['outputs']
                                 for line in textwrap.wrap(output, g.x - 5)]
        detail['wrap_width'] = g.x
    lines = detail['vout_string']
    count = len(detail.get('outputs', lines))
    active = detail['mode'] == 'outputs'
    style = curses.A_BOLD | curses.color_pair(3 if active else 5)
    win.addstr(0, 1, 'outputs: [{}]'.format(count), style)
    hint = '(Up/Dn PgUp/PgDn: scroll)' if active else '(TAB: switch to)'
    g.addstr_rjust(win, 0, hint, style, 1)

    offset = detail['out_offset'] = max(0, min(detail['out_offset'], len(lines) - capacity))
    _scroll_marks(win, offset, capacity, len(lines))
    for y, line in enumerate(lines[offset:offset + capacity], 1):
        if '[UNSPENT]' in line:
            color = curses.color_pair(1)
        elif '[SPENT]' in line or '[UNCONFIRMED SPEND]' in line:
            color = curses.color_pair(3)
        else:
            color = 0
        win.addstr(y, 3, line[:g.x - 4], color)
    win.refresh()


def draw_input_window(state, window, rpc_queue):
    hint = _address_hint(state)
    pattern = r'[0-9a-z]{14,90}'
    if g.coinmode == 'BCH':
        pattern = r'(?:(?:bitcoincash|bchtest|bchreg):)?' + pattern
    value = getstr.getstr(None, state['y'] - 1, 0, prompt=' Transaction ID' + hint + ' (Esc cancels): ',
                          clear_on_exit=True).strip()
    if not value:
        footer.draw_window(state, rpc_queue)
        return
    if re.fullmatch('[0-9a-fA-F]{64}', value):
        if tx_search.visible(state):
            state.pop('tx_origin', None)
        state['show_results'] = False
        request(state, rpc_queue, {'txid': value.lower()})
    elif state.get('search_queue') is not None and re.fullmatch(pattern, value, re.IGNORECASE | re.ASCII):
        tx_search.start(state, value)
    else:
        state['rpc_error'] = 'Invalid input. Enter a 64-digit hex txid' + hint + '.'
    draw_window(state, window, rpc_queue)
