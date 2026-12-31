#/usr/bin/env python
import curses
from functools import partial

import global_mod as g
import getstr
import process
import tx
import tx_search
import block
import mempool
import monitor
import peers
import wallet
import console
import net
import forks
import footer
import debug_view
import splash

def change_mode(state, window, mode, rpc_queue=None, refresh=False):
    if mode not in g.modes:
        return False

    if mode == 'debug' and state['mode'] != 'debug':
        state['debug_previous'] = state['mode']
    if state['mode'] == 'debug' and mode != 'debug':
        debug_view.leave(state)
    state['mode'] = mode
    process.load_view(state, rpc_queue, refresh=refresh)

    if mode == 'home':
        monitor.draw_window(state, window, rpc_queue)
    elif mode == 'tx':
        tx.draw_window(state, window, rpc_queue)
    elif mode == 'peers':
        peers.draw_window(state, window, rpc_queue)
    elif mode == 'wallet':
        wallet.draw_window(state, window, rpc_queue)
    elif mode == 'mempool':
        mempool.draw_window(state, window, rpc_queue)
    elif mode == 'block':
        block.draw_window(state, window, rpc_queue)
    elif mode == 'console':
        console.draw_window(state, window, rpc_queue)
    elif mode == 'net':
        net.draw_window(state, window, rpc_queue)
    elif mode == 'forks':
        forks.draw_window(state, window, rpc_queue)
    elif mode == 'debug':
        debug_view.draw_window(state, window, rpc_queue)
    
def step_mode(state, window, rpc_queue, direction):
    pages = [mode for mode in g.modes if mode != 'quit']
    if state['mode'] in pages:
        index = (pages.index(state['mode']) + direction) % len(pages)
        change_mode(state, window, pages[index], rpc_queue)

def key_w(state, window, rpc_queue):
    if g.wallet_support:
        change_mode(state, window, 'wallet', rpc_queue, refresh=True)

def key_a(state, window, rpc_queue):
    if state['mode'] == 'wallet':
        if 'wallet' in state:
            state['wallet']['mode'] = 'addresses'
            rpc_queue.put('getwalletinfo')
            rpc_queue.put('listreceivedbyaddress')
            wallet.draw_window(state, window, rpc_queue)

def key_e(state, window, rpc_queue):
    if state['mode'] == 'wallet':
        if 'wallet' in state:
            if state['wallet']['mode'] == 'tx':
                state['wallet']['mode'] = 'exporttx'
                wallet.draw_window(state, window, rpc_queue)

    elif state['mode'] == 'console':
        state['console']['cbuffer'] = []
        state['console']['rbuffer'] = []
        state['console']['offset'] = 0
        console.draw_window(state, window, rpc_queue)

def key_l(state, window, rpc_queue):
    if state['mode'] == 'wallet':
        if 'wallet' in state:
            state['wallet']['mode'] = 'backupwallet'
            wallet.draw_window(state, window, rpc_queue)
    elif state['mode'] == "block":
        go_to_latest_block(state, window, rpc_queue)

def key_p(state, window, rpc_queue):
    change_mode(state, window, 'peers', rpc_queue)

def key_m(state, window, rpc_queue):
    change_mode(state, window, 'mempool', rpc_queue, refresh=True)

def key_f(state, window, rpc_queue):
    change_mode(state, window, 'forks', rpc_queue, refresh=True)

def key_shift_b(state, window, rpc_queue):
    if state['mode'] == 'tx' and state.get('pending_txid'):
        return
    detail = state.get('tx')
    if state['mode'] != 'tx' or tx_search.visible(state) or not detail:
        change_mode(state, window, 'block', rpc_queue)
        return
    if not tx.can_open_block(detail):
        state['tx_notice'] = 'No block available for this transaction.'
        footer.draw_window(state, rpc_queue)
        return

    height, blockhash = detail.get('blockheight'), detail.get('blockhash')
    cached = state['blocks'].get(str(height))
    if cached and (not blockhash or cached['hash'] == blockhash):
        state.get('loading', {}).pop('block', None)
        process.select_block(state, height, detail['txid'])
    else:
        if state.get('online') is False:
            return
        # Mark the exact request as pending before change_mode can load the tip.
        method = 'getblock' if blockhash else 'getblockhash'
        state.setdefault('loading', {})['block'] = method
        state['blocks']['loaded'] = 0
        rpc_queue.put({method: blockhash or height, 'focus_txid': detail['txid']})
    change_mode(state, window, 'block', rpc_queue)


def _transaction_list(state):
    if tx_search.visible(state):
        search = state['address_search']
        return search, search['rows'], tx_search.draw
    if state['mode'] == 'mempool':
        pool = state.get('mempool', {})
        return pool, pool.get('transactions'), mempool.draw_transactions
    blocks = state['blocks']
    if 'block' in state.get('loading', {}):
        return blocks, None, block.draw_transactions
    current = blocks.get(str(blocks.get('browse_height')), {})
    return blocks, current.get('tx'), block.draw_transactions


def _move_transaction(state, direction, page=False):
    listing, txids, draw = _transaction_list(state)
    if not txids:
        return
    listing.pop('restore', None)
    # One header line and two rows of overlap when paging in either direction.
    step = direction * (max(1, g.viewport_height - 3) if page else 1)
    cursor = listing['cursor']
    target = max(0, min(cursor + step, len(txids) - 1))
    if target != cursor:
        if page:
            listing['offset'] = max(0, listing['offset'] + target - cursor)
        listing['cursor'] = target
        draw(state)


def _jump_to_transaction(state, rpc_queue, listing, count, draw):
    prompt = ' Go to transaction row (1-{:,d}, Esc to cancel): '.format(count)
    text = getstr.getstr(None, state['y'] - 1, 0, prompt=prompt, clear_on_exit=True).strip()
    if text:
        # Accept plain digits or the thousands separators shown in the list.
        try:
            row = int(text.replace(',', ''))
        except ValueError:
            row = 0
        if 1 <= row <= count and (text.isdecimal() or text == format(row, ',d')):
            listing.pop('restore', None)
            listing['cursor'] = row - 1
            draw(state, center=True)
        else:
            state['rpc_error'] = 'Invalid row. Press g and enter a number from 1 to {:,d}.'.format(count)
    footer.draw_window(state, rpc_queue)


def key_g(state, window, rpc_queue, shift=False):
    if tx_search.visible(state) and not shift and state['address_search']['rows']:
        listing, rows, draw = _transaction_list(state)
        _jump_to_transaction(state, rpc_queue, listing, len(rows), draw)
    elif state['mode'] == 'tx':
        tx.draw_input_window(state, window, rpc_queue, allow_row=not shift)
    elif state['mode'] in ('mempool', 'block'):
        listing, txids, draw = _transaction_list(state)
        if state['mode'] == 'block' and (shift or txids is None):
            state['mode'] = "block-input"
            block.draw_input_window(state, window, rpc_queue)
        elif txids:
            _jump_to_transaction(state, rpc_queue, listing, len(txids), draw)
    elif state['mode'] == "console":
        console.draw_input_box(state, rpc_queue)

def key_r(state, window, rpc_queue):
    if tx_search.visible(state) and state.get('search_queue') is not None:
        tx_search.start(state, state['address_search']['address'], refresh=True)
        tx.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'wallet':
        if 'wallet' in state:
            state['wallet']['mode'] = 'newaddress'
            wallet.draw_window(state, window, rpc_queue)

def key_x(state, window, rpc_queue):
    if state['mode'] == 'wallet':
        if 'wallet' in state:
            state['wallet']['mode'] = 'settxfee'
            wallet.draw_window(state, window, rpc_queue)

def key_s(state, window, rpc_queue):
    if state['mode'] == 'wallet':
        if 'wallet' in state:
            state['wallet']['mode'] = 'sendtoaddress'
            state['newtransaction'] = {}
            wallet.draw_window(state, window, rpc_queue)

def go_to_latest_block(state, window, rpc_queue):
    if state['mode'] == 'block' and 'mininginfo' in state:
        state['blocks'].update(browse_height=state['mininginfo']['blocks'], cursor=0, offset=0)
        state.get('loading', {}).pop('block', None)
        change_mode(state, window, 'block', rpc_queue)

def key_escape(state, window, rpc_queue):
    if state['mode'] != 'tx':
        return
    search = state.get('address_search')
    if tx_search.visible(state):
        if search.get('opening'):
            search.pop('opening')
        elif 'wallet_entry' in search:
            tx_search.cancel(state)
            state['show_results'] = False
            change_mode(state, window, 'wallet', rpc_queue)
            return
        elif search['running']:
            tx_search.cancel(state)
            state['show_results'] = bool(search['rows'])
        else:
            state['show_results'] = False
    elif state.get('tx_origin'):
        # Restore the cached list directly. Its normal shortcut would reload it.
        origin = state.pop('tx_origin')
        tx.cancel_pending(state)
        change_mode(state, window, origin, rpc_queue)
        return
    elif search:
        tx.cancel_pending(state)
        state['show_results'] = True
    else:
        return
    tx.draw_window(state, window, rpc_queue)


def list_edge(state, window, rpc_queue, end=False):
    if state['mode'] in ('mempool', 'block') or tx_search.visible(state):
        listing, rows, draw = _transaction_list(state)
        if rows:
            listing.pop('restore', None)
            listing['cursor'] = len(rows) - 1 if end else 0
            draw(state, center=True)
    elif state['mode'] == 'wallet' and 'wallet' in state:
        wallet.scroll(state, 1 if end else -1, edge=True)
    elif state['mode'] == 'tx':
        tx.scroll(state, 1 if end else -1, edge=True)


def scroll_down(state, window, rpc_queue):
    if state['mode'] in ('mempool', 'block') or tx_search.visible(state):
        _move_transaction(state, 1)
    elif state['mode'] == 'tx':
        tx.scroll(state, 1)

    elif state['mode'] == "forks":
        if 'chaintips' in state and 'chaintips_offset' in state:
            window_height = state['y'] - 5
            if state['chaintips_offset'] < (len(state['chaintips']) - window_height):
                state['chaintips_offset'] += 1
                forks.draw_tips(state)

    elif state['mode'] == "wallet":
        wallet.scroll(state, 1)

    elif state['mode'] == "console":
        if state['console']['offset'] > 0:
            state['console']['offset'] -= 1
            console.draw_buffer(state)

def scroll_up(state, window, rpc_queue):
    if state['mode'] in ('mempool', 'block') or tx_search.visible(state):
        _move_transaction(state, -1)
    elif state['mode'] == 'tx':
        tx.scroll(state, -1)

    elif state['mode'] == "forks":
        if 'chaintips' in state and 'chaintips_offset' in state:
            if state['chaintips_offset'] > 0:
                state['chaintips_offset'] -= 1
                forks.draw_tips(state)

    elif state['mode'] == "wallet":
        wallet.scroll(state, -1)

    elif state['mode'] == "console":
        state['console']['offset'] += 1
        console.draw_buffer(state)

def scroll_up_page(state, window, rpc_queue):
    if state['mode'] == "console":
        window_height = state['y'] - 3 - 2
        state['console']['offset'] += window_height
        console.draw_buffer(state)

    elif state['mode'] in ('mempool', 'block') or tx_search.visible(state):
        _move_transaction(state, -1, page=True)
    elif state['mode'] == 'wallet':
        wallet.scroll(state, -1, page=True)
    elif state['mode'] == 'tx':
        tx.scroll(state, -1, page=True)

def scroll_down_page(state, window, rpc_queue):
    if state['mode'] == "console":
        window_height = state['y'] - 3 - 2
        if state['console']['offset'] > window_height:
            state['console']['offset'] -= window_height
        else:
            state['console']['offset'] = 0
        console.draw_buffer(state)

    elif state['mode'] in ('mempool', 'block') or tx_search.visible(state):
        _move_transaction(state, 1, page=True)
    elif state['mode'] == 'wallet':
        wallet.scroll(state, 1, page=True)
    elif state['mode'] == 'tx':
        tx.scroll(state, 1, page=True)

def toggle_submode(state, window, rpc_queue):
    if state['mode'] == 'tx' and not tx_search.visible(state):
        if 'tx' in state:
            if 'mode' in state['tx']:
                if state['tx']['mode'] == 'inputs':
                    state['tx']['mode'] = 'outputs'
                else:
                    state['tx']['mode'] = 'inputs'
                tx.draw_window(state, window, rpc_queue)

def load_transaction(state, window, rpc_queue):
    if tx_search.visible(state):
        search = state['address_search']
        if search['rows'] and not search.get('opening'):
            row = search['rows'][search['cursor']]
            search['opening'] = row['txid']
            request = {'txid': row['txid'], 'blockhash': row['blockhash'], 'search_id': search['id']}
            if row.get('height') is not None:
                request['blockheight'] = row['height']
            rpc_queue.put(request)
            tx_search.draw(state)
        return
    if state['mode'] == 'tx':
        detail = state.get('tx', {})
        if not detail.get('loaded') or state.get('pending_txid'):
            return
        if detail['mode'] == 'outputs':
            tx.follow_output(state)
            footer.draw_window(state, rpc_queue)
        elif detail['vin']:
            source = detail['vin'][detail['cursor']]
            if 'txid' in source:
                detail['loaded'] = 0
                request = {'txid': source['txid']}
                for entry in reversed(state.get('txid_history', [])):
                    if entry['txid'] == source['txid'] and entry.get('blockhash'):
                        request['blockhash'] = entry['blockhash']
                        break
                tx.request(state, rpc_queue, request, focus_output=source['vout'])
            elif 'coinbase' in source:
                state['tx_notice'] = 'A coinbase input has no previous transaction.'
            footer.draw_window(state, rpc_queue)
        return

    if state['mode'] == 'wallet':
        data = state.get('wallet', {})
        if data.get('mode') == 'addresses' and data.get('addresses'):
            entry = data['addresses'][data['cursor']]
            tx_search.start(state, entry['address'], wallet_entry=entry)
            change_mode(state, window, 'tx', rpc_queue)
            return
        if data.get('mode') != 'tx' or not data.get('transactions'):
            return
        entry = data['transactions'][data['cursor']]
        request = {'txid': entry['txid'], 'blockhash': entry.get('blockhash')}
        if entry.get('blockheight') is not None:
            request['blockheight'] = entry['blockheight']
    elif state['mode'] in ('block', 'mempool'):
        listing, txids, _ = _transaction_list(state)
        if not txids:
            return
        request = {'txid': txids[listing['cursor']]}
        if state['mode'] == 'block':
            if not listing.get('browse_height'):  # Block zero is not indexed.
                return
            request['blockhash'] = listing[str(listing['browse_height'])]['hash']
            request['blockheight'] = listing['browse_height']
    else:
        return

    state['tx_origin'] = state['mode']
    state['show_results'] = False
    tx.request(state, rpc_queue, request)
    change_mode(state, window, 'tx', rpc_queue)


def toggle_verbose_mode(state, window, rpc_queue):
    if state['mode'] == 'tx' and not tx_search.visible(state):
        if 'tx' in state:
            if 'txid' in state['tx']:
                if state['tx']['loaded']:
                    state['tx']['loaded'] = 0

                    s = {'txid': state['tx']['txid'], 'notrack': 1,
                         'verbose': not state['tx']['verbose'], 'blockhash': state['tx'].get('blockhash'),
                         'blockheight': state['tx'].get('blockheight')}

                    tx.request(state, rpc_queue, s)
                    footer.draw_window(state, rpc_queue)

    elif state['mode'] == "wallet":
        process.wallet_toggle_tx(state, rpc_queue)

def browse_block(state, window, rpc_queue, step):
    blocks = state.get('blocks', {})
    if state['mode'] != 'block' or not blocks.get('loaded') or 'browse_height' not in blocks:
        return
    target = blocks['browse_height'] + step
    if target < 0 or (step > 0 and target > state.get('mininginfo', {}).get('blocks', -1)):
        return
    blocks.update(browse_height=target, cursor=0, offset=0, loaded=0)
    if str(target) in blocks:
        block.draw_window(state, window, rpc_queue)
    else:
        rpc_queue.put({'getblockhash': target})
        footer.draw_window(state, rpc_queue)


def key_j(state, window, rpc_queue, step=1):
    if state['mode'] == 'block':
        browse_block(state, window, rpc_queue, -step)
    elif state['mode'] == 'tx' and not tx_search.visible(state):
        if len(state.get('txid_history', [])) > 1 and state.get('tx', {}).get('loaded'):
            state['tx']['loaded'] = 0
            tx.request(state, rpc_queue, dict(state['txid_history'][-2], history_back=True))
            footer.draw_window(state, rpc_queue)


keymap = {
    curses.KEY_LEFT: partial(step_mode, direction=-1),
    curses.KEY_RIGHT: partial(step_mode, direction=1),
    curses.KEY_DOWN: scroll_down,
    curses.KEY_UP: scroll_up,
    curses.KEY_PPAGE: scroll_up_page,
    curses.KEY_NPAGE: scroll_down_page,
    curses.KEY_HOME: list_edge,
    curses.KEY_END: partial(list_edge, end=True),
    27: key_escape,

    curses.KEY_ENTER: load_transaction,
    ord('\n'): load_transaction,
    ord('\r'): load_transaction,

    ord('w'): key_w,
    ord('W'): key_w,

    ord('a'): key_a,
    ord('A'): key_a,

    ord('e'): key_e,
    ord('E'): key_e,

    ord('x'): key_x,
    ord('X'): key_x,

    ord('m'): key_m,
    ord('M'): key_m,

    ord('p'): key_p,
    ord('P'): key_p,

    ord('r'): key_r,
    ord('R'): key_r,

    ord('s'): key_s,
    ord('S'): key_s,

    ord('g'): key_g,
    ord('G'): partial(key_g, shift=True),
    ord('B'): key_shift_b,

    ord('f'): key_f,
    ord('F'): key_f,

    ord('l'): key_l,
    ord('L'): key_l,

    ord('\t'): toggle_submode,
    9: toggle_submode,

    ord("v"): toggle_verbose_mode,
    ord("V"): toggle_verbose_mode,

    ord('j'): key_j,
    ord('J'): partial(key_j, step=1000),

    ord('k'): partial(browse_block, step=1),
    ord('K'): partial(browse_block, step=1000)
}

modemap = {
    ord('h'): 'home',
    ord('H'): 'home',

    ord('b'): 'block',

    ord('t'): 'tx',
    ord('T'): 'tx',

    ord('c'): 'console',
    ord('C'): 'console',

    ord('n'): 'net',
    ord('N'): 'net'
}

def check(state, window, rpc_queue):
    key = window.getch()
    if key < 0 or key == curses.KEY_RESIZE:
        return False
    if key == 27 and state.pop('uncertain_result', False):
        footer.draw_window(state, rpc_queue)
        return False
    if 'spend' in state and (key in keymap or key in modemap or key in map(ord, 'qQdD')):
        if key in (curses.KEY_ENTER, 10, 13):
            return False
        tx.cancel_spend(state)
        footer.draw_window(state, rpc_queue)
        if key == 27:
            return False
    if 'rpc_error' in state or 'tx_notice' in state:
        state.pop('rpc_error', None)
        state.pop('tx_notice', None)
        footer.draw_window(state, rpc_queue)

    if key in (ord('q'), ord('Q')):
        return True
    if key in (ord('d'), ord('D')):
        change_mode(state, window, 'debug', rpc_queue)
        return False
    if state.get('online') is False and key in (ord('r'), ord('R')):
        rpc_queue.put({'reconnect': True})
        return False
    if state['mode'] == 'debug':
        if debug_view.handle_key(key, state, window, rpc_queue):
            return False
        if key == 27:
            previous = state.get('debug_previous')
            if previous == 'splash' and 'updated' not in state:
                debug_view.leave(state)
                state['mode'] = 'splash'
                splash.draw_window(state, window, rpc_queue)
                footer.draw_window(state, rpc_queue)
            else:
                change_mode(state, window, previous if previous in g.modes else 'home', rpc_queue)
            return False

    if state['mode'] == 'splash':
        return False
    if state['mode'] == 'peers' and peers.handle_key(key, state, window, rpc_queue):
        return False
    if state.get('online') is False:
        # Keep cached lists scrollable, without launching RPC dialogs or searches.
        if 'updated' not in state:
            return False
        if key in (ord('v'), ord('V')) and state['mode'] != 'wallet':
            return False
        if key in (curses.KEY_ENTER, 10, 13) or key in map(ord, 'aAsSxXlLjJkKgG'):
            return False

    if key in keymap:
        keymap[key](state, window, rpc_queue)

    elif key in modemap:
        change_mode(state, window, modemap[key], rpc_queue)

    return False
