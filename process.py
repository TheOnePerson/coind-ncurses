#!/usr/bin/env python
import time
import unicodedata
#from multiprocessing import Queue
import sys
is_py2 = sys.version[0] == '2'
if is_py2:
    from Queue import Empty
else:
    from queue import Empty

try:
    from unidecode import unidecode
except ImportError:
    unidecode = None

import global_mod as g
import tx
import tx_search
import block
import mempool
import monitor
import peers
import wallet
import wallet_history
import splash
import console
import net
import forks
import debug_view
import footer


def _wallet_text(text):
    """Keep wallet display columns ASCII without changing the original RPC data."""
    if unidecode is not None:
        return unidecode(text)
    normalized = unicodedata.normalize('NFKD', text.replace('ß', 'ss').replace('ẞ', 'SS'))
    plain = ''.join(char for char in normalized if not unicodedata.combining(char))
    return plain.encode('ascii', 'replace').decode('ascii')


def load_view(state, rpc_queue, refresh=False, addresses=False):
    """Fetch missing lists on entry, preserving cached selections until a refresh."""
    if rpc_queue is None or state.get('online') is False:
        return
    mode = state['mode']
    if mode == 'peers':
        peers.refresh(state, rpc_queue)
        return
    if mode in state.get('loading', {}):
        return
    if mode == 'wallet' and (refresh or 'wallet' not in state):
        rpc_queue.put('getwalletinfo')
        request = 'listreceivedbyaddress' if addresses else 'listsinceblock'
    elif mode == 'mempool' and (refresh or 'mempool' not in state):
        request = 'getrawmempool'
    elif mode == 'forks' and (refresh or state['fork_view'].updated is None):
        request = 'getchaintips'
    elif mode == 'block':
        blocks = state['blocks']
        height = blocks.get('browse_height', state.get('mininginfo', {}).get('blocks'))
        if height is not None:
            blocks['browse_height'] = height
            if str(height) in blocks:
                return
        request = {'getblockhash': height} if height is not None else 'getbestblockhash'
    else:
        return
    state.setdefault('loading', {})[mode] = request if isinstance(request, str) else 'getblockhash'
    rpc_queue.put(request)


def resize(s, state, window, rpc_queue):
    if state['mode'] == 'tx':
        tx.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'block':
        block.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'mempool':
        mempool.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'peers':
        peers.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'wallet':
        data = state.get('wallet', {})
        if data.get('mode') == 'tx':
            wallet_transaction_lines(state)
        elif data.get('mode') == 'addresses' and 'addresses' in data:
            wallet_address_lines(state)
        wallet.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'home':
        monitor.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'console':
        console.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'net':
        net.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'forks':
        forks.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'debug':
        debug_view.draw_window(state, window, rpc_queue)

def getnetworkinfo(s, state, window, rpc_queue):
    version = s['getnetworkinfo']['version']
    state['subversion'] = s['getnetworkinfo'].get('subversion')
    # A new RPC session may be using a different data directory.
    state.get('diagnostics', {}).pop('logpath', None)
    if 'getnetworkinfo' in state.get('diagnostics', {}):
        # A reconnect may be the first report from an upgraded node.
        state['diagnostics']['getnetworkinfo'] = s['getnetworkinfo']
    if g.coinmode == 'BTC' and version >= 220000:
        state['version'] = '%d.%d.%d' % (version // 10000, version // 100 % 100, version % 100)
    else:
        state['version'] = '%d.%d.%d.%d' % (version // 1000000, version // 10000 % 100,
                                            version // 100 % 100, version % 100)
    state['per_tx_fee'] = g.coinmode == 'BTC' and version >= 310000

    if state['mode'] == "splash":
        splash.draw_window(state, window, rpc_queue)

def getconnectioncount(s, state, window):
    state['peers'] = s['getconnectioncount']
    if state['peers'] == 0:
        state.setdefault('no_peers_since', time.monotonic())
    else:
        state.pop('no_peers_since', None)

def getbalance(s, state, window):
    state['balance'] = s['getbalance']
    state['unconfirmedbalance'] = s['getunconfirmedbalance']
    state.pop('wallet_unavailable', None)
    g.wallet_support = True
    if 'wallet' not in g.modes:
        g.modes.insert(1, 'wallet')

def wallet_unavailable(s, state, window, rpc_queue):
    state.get('loading', {}).pop('wallet', None)
    g.wallet_support = False
    if 'wallet' in g.modes:
        g.modes.remove('wallet')
    for key in ('balance', 'unconfirmedbalance', 'wallet', 'walletinfo', 'newtransaction', 'session_fee'):
        state.pop(key, None)
    state['wallet_unavailable'] = s['wallet_unavailable']
    if state['mode'] == 'wallet':
        state['mode'] = 'home'
        monitor.draw_window(state, window, rpc_queue)

def rpc_error(s, state, window, rpc_queue):
    for mode, method in list(state.get('loading', {}).items()):
        if method == s.get('failed_request'):
            del state['loading'][mode]
            if mode != state['mode']:
                return  # The user has already moved on to another page.
    state['rpc_error'] = s['rpc_error']
    if state['mode'] == 'wallet' and 'wallet' in state:
        state.pop('newtransaction', None)
        state['wallet']['mode'] = 'tx'
    if state['mode'] == 'block':
        state['blocks']['loaded'] = 1
    resize(s, state, window, rpc_queue)

def select_block(state, height, focus_txid=None):
    blocks = state['blocks']
    cursor = 0
    if focus_txid is not None:
        try:
            cursor = blocks[str(height)]['tx'].index(focus_txid)
        except ValueError:
            state['rpc_error'] = 'Transaction not found in this block.'
    rows = state['y'] - 7  # Block header, transaction heading and footer.
    blocks.update(browse_height=height, cursor=cursor, offset=max(0, cursor - rows // 2))


def getblock(s, state, window, rpc_queue=None):
    height = s['getblock']['height']
    queried = s['getblock'].pop('queried', False)
    focus = s.get('focus_txid')
    blocks = state['blocks']
    blocks[str(height)] = s['getblock']
    if queried == 'getblockhash' and not focus and blocks.get('browse_height', height) != height:
        # A later jump superseded this height lookup. Only cache its result.
        return
    if queried:
        state.get('loading', {}).pop('block', None)
        blocks.setdefault('browse_height', height)
    if focus and state.get('tx', {}).get('blockhash') == s['getblock']['hash']:
        # Replace a fallback height if the node could not provide the header.
        state['tx']['blockheight'] = height
    if state['mode'] == 'block':
        if queried:
            select_block(state, height, focus)
        if blocks.get('browse_height') == height:
            block.draw_window(state, window, rpc_queue)

def getrawmempool(s, state, window, rpc_queue = None):
    state.get('loading', {}).pop('mempool', None)
    state['mempool'] = dict(transactions=s['getrawmempool'], num_transactions=len(s['getrawmempool']),
                            offset=0, cursor=0)

    if state['mode'] == "mempool":
        mempool.draw_window(state, window, rpc_queue)

def coinbase(s, state, window):
    height = str(s['height'])
    if height in state['blocks']:
        state['blocks'][height]['coinbase_amount'] = s['coinbase']

def getnetworkhashps(s, state, window, rpc_queue):
    blocks = s['getnetworkhashps']['blocks']
    state['networkhashps'][blocks] = s['getnetworkhashps']['value']

    if state['mode'] == "splash" and blocks == 2016: # initialization complete
        state['mode'] = "home"
        #monitor.draw_window(state, window, rpc_queue)
        pass

def getnettotals(s, state, window, rpc_queue):
    state['totalbytesrecv'] = s['getnettotals']['totalbytesrecv']
    state['totalbytessent'] = s['getnettotals']['totalbytessent']

    samples = state['history']['getnettotals']
    current = s['getnettotals']
    if samples and (current['timemillis'] <= samples[-1]['timemillis'] or
                    any(current[k] < samples[-1][k] for k in ('totalbytesrecv', 'totalbytessent'))):
        samples.clear()  # Counter reset on restart, or a discontinuity in the node's clock.
    samples.append(current)

    # ensure getnettotals history does not fill RAM eventually, 300 items is enough
    if len(state['history']['getnettotals']) > 500:
        state['history']['getnettotals'] = state['history']['getnettotals'][-300:]

    if state['mode'] == 'net':
        net.draw_window(state, window, rpc_queue)

def getmininginfo(s, state, window):
    state['mininginfo'] = s['getmininginfo']

    if 'browse_height' not in state['blocks']:
        state['blocks']['browse_height'] = s['getmininginfo']['blocks']

    state['networkhashps']['diff'] = (int(s['getmininginfo']['difficulty'])*2**32)/600

    if s['getmininginfo']['chain'] != 'main':
        state['testnet'] = 1
        g.testnet = True
    else:
        state['testnet'] = 0
        g.testnet = False


def getpeerinfo(s, state, window, rpc_queue):
    state['peer_view'].receive(s['getpeerinfo'], s.get('error'))
    if state['mode'] == "peers":
        peers.draw_window(state, window, rpc_queue)

def getchaintips(s, state, window, rpc_queue):
    state.get('loading', {}).pop('forks', None)
    view = state['fork_view']
    was_open = view.detail is not None
    view.receive(s['getchaintips'])
    if state['mode'] == 'forks':
        if was_open and view.detail is None:
            state['rpc_error'] = 'Selected tip no longer in this list.'
        forks.draw_window(state, window, rpc_queue)

def getwalletinfo(s, state, window, rpc_queue):
    state['walletinfo'] = s['getwalletinfo']

    if state['mode'] == "wallet":
        wallet.draw_window(state, window, rpc_queue)

def sendtoaddress(s, state, window, rpc_queue):
    if state['mode'] == "wallet":
        if state['wallet']['mode'] == 'sendtoaddress':
            state['newtransaction']['result'] = str(s['sendtoaddress'])
            wallet.draw_transaction_update(state, window)
            state['newtransaction'] = {}
            state['wallet']['mode'] = 'tx'
            rpc_queue.put('listsinceblock')
            rpc_queue.put('getwalletinfo')

def settxfee(s, state, window, rpc_queue):
    state['wallet']['mode'] = 'tx'
    rpc_queue.put('getwalletinfo')
    wallet.draw_window(state, window, rpc_queue)

def getnewaddress(s, state, window, rpc_queue):
    if state['mode'] == "wallet":
        if 'wallet' in state:
            state['wallet']['newaddress'] = str(s['getnewaddress'])
            wallet.draw_new_address_update(state, window)
            state['wallet']['mode'] = 'addresses'
            rpc_queue.put('listreceivedbyaddress')
            wallet.draw_window(state, window, rpc_queue)

def importaddress(s, state, window, rpc_queue):
    if s['importaddress'] and s['importaddress'].get('warnings'):
        state['rpc_error'] = ' '.join(s['importaddress']['warnings'])
    if state['mode'] == "wallet":
        if 'wallet' in state:
            state['wallet']['mode'] = 'addresses'
            rpc_queue.put('listreceivedbyaddress')
            wallet.draw_window(state, window, rpc_queue)

def backupwallet(s, state, window, rpc_queue):
    if state['mode'] == "wallet":
        if state['wallet']['mode'] == 'backupwallet':
            state['wallet']['mode'] = 'tx'
            rpc_queue.put('getwalletinfo')
            rpc_queue.put('listsinceblock')

def wallet_toggle_tx(state, rpc_queue):
    """Toggle details already in the wallet snapshot without queuing an RPC."""
    data = state.get('wallet', {})
    if data.get('mode') == 'tx' and 'transactions' in data:
        # Keep the same transaction selected when its detail line is toggled.
        old_height = 4 + data['verbose']
        data['verbose'] = 1 - data['verbose']
        data['offset'] = data['offset'] * (4 + data['verbose']) // old_height
        wallet_transaction_lines(state)
        wallet.draw_transactions(state)
        footer.draw_window(state, rpc_queue)


def watch_only(entry, state):
    # Descriptor wallets have one key policy for the whole wallet.
    return entry.get('involvesWatchonly') or state.get('walletinfo', {}).get('private_keys_enabled') is False


def listsinceblock(s, state, window, rpc_queue):
    state.get('loading', {}).pop('wallet', None)
    data = s['listsinceblock']
    data.setdefault('verbose', state.get('wallet', {}).get('verbose', 0))
    data.update(cursor=0, offset=0, mode='tx')
    entries = data['transactions']
    # Preserve the individual RPC entries and their original labels for CSV export.
    entries.sort(key=lambda e: (-e['confirmations'], e['time'], e['category'] != 'send'))
    data['csv_data'] = [
        {'Confirmed': 'true' if entry['confirmations'] > 0 else 'false',
         'Date': time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(entry['time'])),
         'Type': entry['category'], 'Label': entry.get('label', ''),
         'Address': entry.get('address', ''), 'Amount': entry['amount'], 'ID': entry['txid']}
        for entry in entries
    ]
    data['transactions'] = wallet_history.transaction_rows(entries, data.pop('counts', {}))
    data['tx_count'] = len({entry['txid'] for entry in entries})
    state['wallet'] = data
    wallet_transaction_lines(state)
    if state['mode'] == 'wallet':
        wallet.draw_window(state, window, rpc_queue)


def _wallet_detail(entry, unit, width):
    """Keep wallet notes readable and fill spare space with complete RPC fields."""
    def clean(value):
        text = ' '.join(_wallet_text(value or '').split())
        return ''.join(char for char in text if char.isprintable())

    def fit(text, limit):
        return text if len(text) <= limit else text[:limit - 3] + '...'

    comment = clean(entry.get('comment'))
    recipient = clean(entry.get('to'))
    label = clean(entry.get('label') or entry.get('account'))
    if comment and recipient:
        # Share the line if both are long. A short recipient leaves room for the note.
        space = width - len('  To: ')
        right = min(len(recipient), max(space // 2, space - len(comment)))
        text = fit(comment, space - right) + '  To: ' + fit(recipient, right)
    else:
        text = fit('To: ' + recipient if recipient else comment, width)
    if label and label.casefold() not in (comment.casefold(), recipient.casefold()):
        caption = 'Label: ' + label
        if not text:
            text = fit(caption, width)
        elif len(caption) + 2 + len(text) <= width:
            text = caption + '  ' + text

    fields = []
    if entry.get('abandoned'):
        fields.append('Abandoned')
    elif entry.get('replaced_by_txid'):
        fields.append('Replaced')
    elif entry['confirmations'] < 0 or entry.get('mempoolconflicts'):
        fields.append('Conflicted')
    elif not entry['confirmations']:
        fields.append('Unconfirmed')
    if entry['category'] == 'send' and entry.get('fee') is not None:
        fields.append('Tx fee {:.8f} {}'.format(abs(entry['fee']), unit))
    for key, name in (('blockheight', 'Block'), ('blockindex', 'Tx index'), ('vout', 'Output')):
        if entry.get(key) is not None:
            fields.append('{} {}'.format(name, entry[key]))
    for field in fields:
        candidate = text + '  ' + field if text else field
        if len(candidate) <= width:
            text = candidate
    return text or 'No additional wallet details'


def wallet_transaction_lines(state):
    data = state['wallet']
    data['view_string'] = []
    data['view_colorpair'] = []
    unit = g.coin_unit_test if state.get('testnet') else g.coin_unit
    width = g.x - 4
    indent = ' ' * 8

    def line(text, color=0):
        data['view_string'].append(text)
        data['view_colorpair'].append(color)

    for entry in data['transactions']:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(entry['time']))
        delta = entry['delta']
        category = entry['category']
        internal = category == 'self-transfer'
        color = 2 if internal else (3 if delta < 0 else 1)
        if not wallet_history.active(entry):
            color = 5
            if category not in ('immature', 'orphan'):
                category = 'inactive ' + category
        line('{} {:7d} conf {:16.8f} {} {:16.8f} {}'.format(
            stamp, entry['confirmations'], delta, unit, entry['cumulative_balance'], unit), color)

        watched = watch_only(entry, state)
        color = 2 if watched else 0
        line(indent + entry['txid'], color)
        address = entry.get('address', '(no address)')
        if entry.get('destinations', 0) > 1:
            address = '{} destinations (Enter to view)'.format(entry['destinations'])
        if internal:
            detail = '{}  {:.8f} {}  Fee {:.8f} {}'.format(
                category, entry['moved'], unit, abs(entry['fee']), unit)
            if entry['counts']:
                detail += '  {} in / {} out'.format(*entry['counts'])
            line(' ' * min(len(indent), max(0, width - len(detail))) + detail, color)
            category = 'To:'
        prefix = (category + ' ').ljust(min(15, width - len(indent) - len(address)))
        destination = prefix + address
        if len(indent) + len(destination) <= width:
            destination = indent + destination
        if watched and len(destination) + 12 <= width:
            destination += ' (watchonly)'
        line(destination, color)

        if data['verbose']:
            line(indent + _wallet_detail(entry, unit, width - len(indent)), color)

        if not internal:
            line('')


def listreceivedbyaddress(s, state, window, rpc_queue):
    state.get('loading', {}).pop('wallet', None)
    data = state['wallet']
    previous = data.get('addresses', [])
    selected = None
    if data.get('mode') == 'addresses' and data.get('cursor', 0) < len(previous):
        selected = previous[data.get('cursor', 0)]['address']
    addresses = [e for e in s['listreceivedbyaddress'] if e.get('address')]
    addresses.sort(key=lambda e: e['confirmations'] or float('inf'))
    cursor = next((i for i, e in enumerate(addresses) if e['address'] == selected), 0)
    data.update(addresses=addresses, cursor=cursor, mode='addresses',
                offset=data.get('offset', 0) if cursor else 0)
    wallet_address_lines(state)
    if state['mode'] == 'wallet':
        wallet.draw_window(state, window, rpc_queue)


def wallet_address_lines(state):
    data = state['wallet']
    data['addresses_view_string'] = []
    data['addresses_view_colorpair'] = []
    unit = g.coin_unit_test if state.get('testnet') else g.coin_unit
    for entry in data['addresses']:
        address = entry['address']
        amount_in = entry['amount']
        amount_out = entry.get('amount_out')
        if amount_out is None and amount_in:
            amount_text = 'balance unknown'
            out_text = 'unknown'
            color = 5
        else:
            amount = amount_in - (amount_out or 0)
            amount_text = '{:.8f} {}'.format(amount, unit)
            out_text = '{:.8f}'.format(amount_out or 0)
            color = 1 if amount > 0 else (3 if amount < 0 else 0)
        label = _wallet_text(entry.get('account', entry.get('label', '')))
        if watch_only(entry, state):
            color = 2
            label = '(watchonly) ' + label
        if len(address) + len(amount_text) + 1 <= g.x - 4:
            first = address + ' ' + amount_text.rjust(71 - len(address))
        else:
            first = address
            label = amount_text + ' ' + label
        detail = ' {:<15}{:>10}{:>44}'.format(
            str(entry['confirmations']) + ' conf', str(len(entry['txids'])) + ' tx',
            '(in: {:.8f}, out: {})'.format(amount_in, out_text))
        data['addresses_view_string'].extend([first, detail, ' ' + label, ''])
        data['addresses_view_colorpair'].extend([color, 0, 0, 0])


def lastblocktime(s, state, window):
    state['lastblocktime'] = s['lastblocktime']


def spend_result(event, state, window, rpc_queue):
    active = state.get('spend')
    if not active or active['id'] != event['spend_result']:
        return  # The user stopped this lookup or chose a different output.
    if 'status' in event:
        active['status'] = event['status']
    else:
        state.pop('spend')
        if 'error' in event:
            state['rpc_error'] = event['error']
        elif event['transaction'] is None:
            detail = state['tx']
            output = detail['outputs'][detail['out_cursor']]
            output['spent'] = False
            detail.pop('wrap_width', None)
            state['tx_notice'] = 'Output {} is unspent (UTXO).'.format(output['n'])
            tx.draw_outputs(state)
        else:
            state.pop('pending_txid', None)
            txid(event['transaction'], state, window, rpc_queue)
            return
    footer.draw_window(state, rpc_queue)


_TX_POSITION = ('mode', 'cursor', 'offset', 'out_cursor', 'out_offset')


def txid(s, state, window, rpc_queue):
    navigation = s.get('_navigation', {})
    search = state.get('address_search', {})
    if 'search_id' not in navigation and 'pending_txid' in state:
        if state['pending_txid'] != s['txid']:
            return
        state.pop('pending_txid')
    if 'search_id' in navigation:
        if search.get('id') != navigation['search_id'] or search.get('opening') != s['txid']:
            return
        search.pop('opening')
        if not tx_search.visible(state):
            return
    elif tx_search.visible(state):
        # A previous detail request completed after a new search was started.
        if 'tx' in state:
            state['tx']['loaded'] = 1
        return
    focus_output = state.pop('focus_output', None)
    if s['size'] < 0:
        if 'tx' in state:
            state['tx']['loaded'] = 1
        if state['mode'] == 'tx':
            state['rpc_error'] = 'Transaction unavailable. Check the txid, block data or txindex.'
            tx.draw_window(state, window, rpc_queue)
        return False

    previous = state.get('tx', {})
    history = state.get('txid_history', [])
    # When arriving from a child (Enter on an input, or J), the link back
    # is already known. The lookup worker will revalidate it before use.
    outputs = [dict(output) for output in s['vout'] if 'value' in output]
    if previous.get('blockhash'):
        spent = {vin['vout'] for vin in previous['vin'] if vin.get('txid') == s['txid']}
        for output in outputs:
            if output['n'] in spent:
                output['spender'] = dict(txid=previous['txid'], blockhash=previous['blockhash'])
    state['tx'] = {
        'txid': s['txid'],
        'vin': [],
        'outputs': outputs,
        'cursor': 0,
        'offset': 0,
        'out_cursor': 0,
        'out_offset': 0,
        'loaded': 1,
        'mode': 'inputs',
        'size': s['size'],
        'verbose': s.get('verbose', False),
    }
    if navigation.get('notrack') and previous.get('txid') == s['txid']:
        state['tx'].update({key: previous[key] for key in _TX_POSITION})
    elif navigation.get('history_back') and len(history) > 1 and history[-2]['txid'] == s['txid']:
        state['tx'].update(history[-2].get('position', {}))
    elif 'focus_input' in navigation:
        state['tx']['cursor'] = navigation['focus_input']
    elif focus_output is not None:
        for index, output in enumerate(state['tx']['outputs']):
            if output['n'] == focus_output:
                state['tx'].update(mode='outputs', out_cursor=index)
                break

    for vin in s['vin']:
        if 'coinbase' in vin:
            state['tx']['vin'].append({'coinbase': vin['coinbase']})
        elif 'txid' in vin:
            if 'prev_tx' in vin:
                state['tx']['vin'].append({'txid': vin['txid'], 'vout': vin['vout'], 'prev_tx': vin['prev_tx']})
            else:
                state['tx']['vin'].append({'txid': vin['txid'], 'vout': vin['vout']})

    state['tx']['total_outputs'] = sum(output['value'] for output in state['tx']['outputs'])

    if 'total_inputs' in s:
        state['tx']['total_inputs'] = s['total_inputs']

    if 'confirmations' in s:
        state['tx']['confirmations'] = s['confirmations']

    if 'blocktime' in s or 'time' in s:
        state['tx']['time'] = s.get('blocktime', s.get('time'))

    blockhash = s.get('blockhash') or navigation.get('blockhash')
    if blockhash:
        state['tx']['blockhash'] = blockhash
    if s.get('confirmations', 0) > 0:
        height = s.get('blockheight', s.get('height'))
        if height is None and blockhash:
            height = next((int(key) for key, data in state['blocks'].items()
                           if key.isdigit() and data.get('hash') == blockhash), None)
        if height is None and 'mininginfo' in state:
            # Last resort for nodes without getblockheader.
            height = state['mininginfo']['blocks'] - s['confirmations'] + 1
        if height is not None and height >= 0:
            state['tx']['blockheight'] = height

    if state['mode'] == 'tx':
        state['show_results'] = False
        if 'search_id' in navigation:
            state.pop('tx_origin', None)
            if s['txid'] in search['positions']:
                search['cursor'] = search['positions'][s['txid']]
        history = state.setdefault('txid_history', [])
        if navigation.get('history_back'):
            if len(history) > 1 and history[-2]['txid'] == s['txid']:
                history.pop()
                if s['txid'] in search.get('positions', {}):
                    search['cursor'] = search['positions'][s['txid']]
        elif not navigation.get('notrack'):
            entry = {'txid': s['txid'], 'blockhash': blockhash}
            if history and history[-1]['txid'] == s['txid']:
                history[-1] = entry
            else:
                if history and previous.get('txid') == history[-1]['txid']:
                    history[-1]['position'] = {key: previous[key] for key in _TX_POSITION}
                    history[-1]['verbose'] = previous['verbose']
                history.append(entry)
                del history[:-100]
        tx.draw_window(state, window, rpc_queue)

def consolecommand(s, state, window, rpc_queue):
    state['console']['cbuffer'].append(s['consolecommand'])
    state['console']['rbuffer'].append(s['consoleresponse'])
    state['console']['offset'] = 0
    if state['mode'] == "console":
        console.draw_window(state, window, rpc_queue)

def estimatefee(s, state, window):
    state['estimatefee'] = s['estimatefee']

def connection(event, state, window, rpc_queue):
    changed = event['online'] != state.get('online')
    state['online'] = event['online']
    if event['online']:
        state.update(session=event['session'], updated=event['updated'])
        state.pop('connection_error', None)
        state.pop('retry_at', None)
        if changed:
            load_view(state, rpc_queue, refresh=True,
                      addresses=state.get('wallet', {}).get('mode') == 'addresses')
    else:
        state.pop('loading', None)
        state.pop('no_peers_since', None)
        state.update(connection_error=event['error'], retry_at=event['retry_at'])
        state.pop('rpc_error', None)
        state.pop('newtransaction', None)
        if 'wallet' in state and state['wallet'].get('mode') != 'addresses':
            state['wallet']['mode'] = 'tx'
        tx.cancel_pending(state)
        state.get('address_search', {}).pop('opening', None)
        state['blocks']['loaded'] = 1
        state['diagnostics_pending'] = False
        state['peer_view'].pending = False
        state['fork_view'].pending.clear()
    if changed:
        state['next_diagnostics'] = 0
        if window is not None:
            resize({}, state, window, rpc_queue)
            footer.draw_window(state, rpc_queue)


def queue(state, window, interface_queue, rpc_queue=None):
    while True:
        try:
            s = interface_queue.get(False)
        except Empty:
            return False

        if 'resize' in s: resize(s, state, window, rpc_queue)
        elif 'connection' in s: connection(s['connection'], state, window, rpc_queue)
        elif 'uncertain_result' in s: state['uncertain_result'] = True
        elif 'chain_status' in s: state['chain_status'] = s['chain_status']
        elif 'diagnostics' in s:
            state.update(diagnostics=s['diagnostics'], diagnostics_time=s['timestamp'],
                         diagnostics_pending=False, debug_redraw=True)
        elif 'getnetworkinfo' in s: getnetworkinfo(s, state, window, rpc_queue)
        elif 'getconnectioncount' in s: getconnectioncount(s, state, window)
        elif 'getbalance' in s: getbalance(s, state, window)
        elif 'wallet_unavailable' in s: wallet_unavailable(s, state, window, rpc_queue)
        elif 'rpc_error' in s: rpc_error(s, state, window, rpc_queue)
        elif 'getblock' in s: getblock(s, state, window, rpc_queue)
        elif 'getrawmempool' in s: getrawmempool(s, state, window, rpc_queue)
        elif 'coinbase' in s: coinbase(s, state, window)
        elif 'getnetworkhashps' in s: getnetworkhashps(s, state, window, rpc_queue)
        elif 'getnettotals' in s: getnettotals(s, state, window, rpc_queue)
        elif 'getmininginfo' in s: getmininginfo(s, state, window)
        elif 'getpeerinfo' in s: getpeerinfo(s, state, window, rpc_queue)
        elif 'getwalletinfo' in s: getwalletinfo(s, state, window, rpc_queue)
        elif 'settxfee' in s: settxfee(s, state, window, rpc_queue)
        elif 'backupwallet' in s: backupwallet(s, state, window, rpc_queue)
        elif 'getnewaddress' in s: getnewaddress(s, state, window, rpc_queue)
        elif 'importaddress' in s: importaddress(s, state, window, rpc_queue)
        elif 'getchaintips' in s: getchaintips(s, state, window, rpc_queue)
        elif 'fork_detail' in s:
            if state['fork_view'].receive_detail(s) and state['mode'] == 'forks':
                forks.draw_window(state, window, rpc_queue)
        elif 'listsinceblock' in s: listsinceblock(s, state, window, rpc_queue)
        elif 'listreceivedbyaddress' in s: listreceivedbyaddress(s, state, window, rpc_queue)
        elif 'lastblocktime' in s: lastblocktime(s, state, window)
        elif 'txid' in s: txid(s, state, window, rpc_queue)
        elif 'spend_result' in s: spend_result(s, state, window, rpc_queue)
        elif 'address_result' in s: tx_search.receive(state, s)
        elif 'sendtoaddress' in s: sendtoaddress(s, state, window, rpc_queue)
        elif 'console_commands' in s: state['console']['commands'] = s['console_commands']
        elif 'consolecommand' in s: consolecommand(s, state, window, rpc_queue)
        elif 'estimatefee' in s: estimatefee(s, state, window)

        elif 'stop' in s:
            return s['stop']
