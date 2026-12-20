#!/usr/bin/env python
import textwrap, time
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
import splash
import console
import net
import forks


def _wallet_text(text):
    """Keep wallet display columns ASCII without changing the original RPC data."""
    if unidecode is not None:
        return unidecode(text)
    normalized = unicodedata.normalize('NFKD', text.replace('ß', 'ss').replace('ẞ', 'SS'))
    plain = ''.join(char for char in normalized if not unicodedata.combining(char))
    return plain.encode('ascii', 'replace').decode('ascii')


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
        wallet.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'home':
        monitor.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'console':
        console.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'net':
        net.draw_window(state, window, rpc_queue)
    elif state['mode'] == 'forks':
        forks.draw_window(state, window, rpc_queue)

def getnetworkinfo(s, state, window, rpc_queue):
    version = s['getnetworkinfo']['version']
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

def getbalance(s, state, window):
    state['balance'] = s['getbalance']
    state['unconfirmedbalance'] = s['getunconfirmedbalance']
    state.pop('wallet_unavailable', None)
    g.wallet_support = True
    if 'wallet' not in g.modes:
        g.modes.insert(1, 'wallet')

def wallet_unavailable(s, state, window, rpc_queue):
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
    state['rpc_error'] = s['rpc_error']
    if state['mode'] == 'wallet' and 'wallet' in state:
        state.pop('newtransaction', None)
        state['wallet']['mode'] = 'tx'
    if state['mode'] == 'block':
        state['blocks']['loaded'] = 1
    resize(s, state, window, rpc_queue)

def getblock(s, state, window, rpc_queue=None):
    height = s['getblock']['height']

    state['blocks'][str(height)] = s['getblock']

    if state['mode'] == "home":
        #monitor.draw_window(state, window, rpc_queue)
        pass
    if state['mode'] == "block":
        if 'queried' in s['getblock']:
            state['blocks'][str(height)].pop('queried')
            state['blocks']['browse_height'] = height
            state['blocks']['offset'] = 0
            state['blocks']['cursor'] = 0
            block.draw_window(state, window, rpc_queue)

def getrawmempool(s, state, window, rpc_queue = None):
    state['mempool'] = {}
    state['mempool']['transactions'] = s['getrawmempool']
    state['mempool']['num_transactions'] = len(s['getrawmempool'])

    if state['mode'] == "mempool":
        state['mempool']['offset'] = 0
        state['mempool']['cursor'] = 0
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

    state['history']['getnettotals'].append(s['getnettotals'])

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
    state['peerinfo'] = s['getpeerinfo']
    state['peerinfo_offset'] = 0
    if state['mode'] == "peers":
        peers.draw_window(state, window, rpc_queue)

def getchaintips(s, state, window, rpc_queue):
    state['chaintips'] = s['getchaintips']
    state['chaintips_offset'] = 0
    if state['mode'] == 'forks':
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

def wallet_toggle_tx(s, state, window, rpc_queue):
    if state['mode'] == "wallet":
        if state['wallet']['mode'] == 'tx':
            state['wallet']['verbose'] = 1 - state['wallet']['verbose']
            listsinceblock(s, state, window, rpc_queue, False)

def watch_only(entry, state):
    # Descriptor wallets have one key policy for the whole wallet.
    return entry.get('involvesWatchonly') or state.get('walletinfo', {}).get('private_keys_enabled') is False


def listsinceblock(s, state, window, rpc_queue, reload = True):
    if reload:
        state['wallet'] = s['listsinceblock']
    state['wallet']['cursor'] = 0
    state['wallet']['offset'] = 0
    if not 'verbose' in state['wallet']:
        state['wallet']['verbose'] = 0

    state['wallet']['view_string'] = []
    state['wallet']['view_colorpair'] = []
    state['wallet']['csv_data'] = []
    state['wallet']['spendings'] = {}
    state['wallet']['mode'] = 'tx'

    state['wallet']['transactions'].sort(key=lambda entry: entry['category'], reverse=True)

    # add cumulative balance field to transactions once ordered by time
    state['wallet']['transactions'].sort(key=lambda entry: entry['time'])
    state['wallet']['transactions'].sort(key=lambda entry: entry['confirmations'], reverse=True)
    cumulative_balance = 0
    nonce = 0 # ensures a definitive ordering of transactions for cumulative balance
    for entry in state['wallet']['transactions']:
        entry['nonce'] = nonce
        nonce += 1
        if 'amount' in entry:
            if 'fee' in entry:
                cumulative_balance += entry['fee']
            cumulative_balance += entry['amount']
            entry['cumulative_balance'] = cumulative_balance
            # store csv data to state
            csv = {}
            csv['Confirmed'] = 'true' if int(entry['confirmations']) > 0 else 'false'
            csv['Date'] =  time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(entry['time']))
            csv['Type'] = entry['category']
            if 'label' in entry:
                csv['Label'] = entry['label']
            else:
                csv['Label'] = u''
            csv['Address'] = entry.get('address', '')
            csv['Amount'] = entry['amount']
            csv['ID'] = entry['txid']
            state['wallet']['csv_data'].append(csv)

    state['wallet']['transactions'].sort(key=lambda entry: entry['nonce'], reverse=True)

    unit = g.coin_unit
    if 'testnet' in state:
        if state['testnet']:
            unit = g.coin_unit_test

    indent = "          "
    comment_split = " To: "
    comment_maxlen = (g.x - len(indent) - len(comment_split)) // 2
    for entry in state['wallet']['transactions']:
        if 'txid' in entry:
            entry_time = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(entry['time']))
            output_string = entry_time + " %8d" % entry['confirmations'] + " conf"
            delta = entry['amount']
            # keep track of spendings for later use in addresses view
            if delta < 0 and 'address' in entry:
                if str(entry['address']) in state['wallet']['spendings']:
                    state['wallet']['spendings'][str(entry['address'])] += delta      # TODO: check if fee has to be substracted here also!
                else:
                    state['wallet']['spendings'].update({str(entry['address']): delta})
                
            if 'fee' in entry:
                delta += entry['fee'] # this fails if not all inputs owned by wallet; could be 'too negative'
            output_string += "% 17.8f " % delta + unit
            output_string += " " + "% 17.8f" % entry['cumulative_balance'] + " " + unit
            state['wallet']['view_string'].append(output_string)
            if delta < 0:
                state['wallet']['view_colorpair'].append(3)
            else:
                state['wallet']['view_colorpair'].append(1)

            is_watchonly = watch_only(entry, state)
            color = 2 if is_watchonly else 0
            output_string = entry['txid'].rjust(74)
            state['wallet']['view_string'].append(output_string)
            state['wallet']['view_colorpair'].append(color)

            address = entry.get('address', '(no address)')
            output_string = indent + entry['category'].ljust(15) + address.ljust(34)
            if len(output_string) > g.x - 3:
                output_string = entry['category'] + ' ' + address
            if is_watchonly and len(output_string) + 12 <= g.x - 3:
                output_string += " (watchonly)"
            state['wallet']['view_string'].append(output_string)
            state['wallet']['view_colorpair'].append(color)

            if state['wallet']['verbose'] > 0:
                if 'comment' in entry and 'to' in entry:
                    comment = _wallet_text(entry['comment'])[:comment_maxlen]
                    recipient = _wallet_text(entry['to'])[:comment_maxlen]
                    output_string = indent + comment.ljust(comment_maxlen) + comment_split + recipient
                    state['wallet']['view_string'].append(output_string)
                    state['wallet']['view_colorpair'].append(color)
                else:
                    state['wallet']['view_string'].append("")
                    state['wallet']['view_colorpair'].append(color)

            state['wallet']['view_string'].append("")
            state['wallet']['view_colorpair'].append(0)

    if state['mode'] == "wallet":
        wallet.draw_window(state, window, rpc_queue)

def listreceivedbyaddress(s, state, window, rpc_queue):
    state['wallet']['addresses'] = s['listreceivedbyaddress']
    state['wallet']['cursor'] = 0
    state['wallet']['offset'] = 0

    state['wallet']['addresses_view_string'] = []
    state['wallet']['addresses_view_colorpair'] = []
    state['wallet']['mode'] = 'addresses'

    state['wallet']['addresses'].sort(key=lambda entry: 999999 if entry['confirmations'] == 0 else entry['confirmations'], reverse=False)

    unit = g.coin_unit
    if 'testnet' in state:
        if state['testnet']:
            unit = g.coin_unit_test

    for entry in state['wallet']['addresses']:
        if 'address' in entry:
            amount_in = entry['amount']
            # find spendings for address
            if 'spendings' in state['wallet']:
                if str(entry['address']) in state['wallet']['spendings']:
                    amount_out = -state['wallet']['spendings'][str(entry['address'])]
                    amount = entry['amount'] + state['wallet']['spendings'][str(entry['address'])]
                else:
                    amount_out = 0.0
                    amount = entry['amount']
            else:
                amount_out = 0.0
                amount = entry['amount']
            
            if amount > 0:
                color = 1
            elif amount < 0:
                color = 3
            else:
                color = 0
            if watch_only(entry, state):
                color = 2
            address = entry['address']
            amount_text = "%.8f %s" % (amount, unit)
            label = _wallet_text(entry.get('account', entry.get('label', '')))
            if color == 2:
                label = "(watchonly) " + label
            if len(address) + len(amount_text) + 1 <= g.x - 3:
                output_string = address + ' ' + amount_text.rjust(73 - len(address))
            else:
                output_string = address
                label = amount_text + ' ' + label
            state['wallet']['addresses_view_string'].append(output_string)
            state['wallet']['addresses_view_colorpair'].append(color)
            
            output_string = " " + str(str(entry['confirmations']) + " conf").ljust(15)
            output_string += str(str(len(entry['txids'])) + ' tx').rjust(10)
            output_string += str("(in:" + "% 1.8f" % amount_in + ", out:" + "% 1.8f" % amount_out + ")").rjust(44)
            state['wallet']['addresses_view_string'].append(output_string)
            state['wallet']['addresses_view_colorpair'].append(0)

            state['wallet']['addresses_view_string'].append(" " + label)
            state['wallet']['addresses_view_colorpair'].append(0)

            state['wallet']['addresses_view_string'].append("")
            state['wallet']['addresses_view_colorpair'].append(0)

    if state['mode'] == "wallet":
        wallet.draw_window(state, window, rpc_queue)

def lastblocktime(s, state, window):
    state['lastblocktime'] = s['lastblocktime']

def txid(s, state, window, rpc_queue):
    navigation = s.get('_navigation', {})
    search = state.get('address_search', {})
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
    if s['size'] < 0:
        if 'tx' in state:
            state['tx']['loaded'] = 1
        if state['mode'] == 'tx':
            state['rpc_error'] = 'Transaction unavailable. Check the txid, block data or txindex.'
            tx.draw_window(state, window, rpc_queue)
        return False

    state['tx'] = {
        'txid': s['txid'],
        'vin': [],
        'vout_string': [],
        'cursor': 0,
        'offset': 0,
        'out_offset': 0,
        'loaded': 1,
        'mode': 'inputs',
        'size': s['size'],
        'verbose': s.get('verbose', False),
    }

    for vin in s['vin']:
        if 'coinbase' in vin:
            state['tx']['vin'].append({'coinbase': vin['coinbase']})
        elif 'txid' in vin:
            if 'prev_tx' in vin:
                state['tx']['vin'].append({'txid': vin['txid'], 'vout': vin['vout'], 'prev_tx': vin['prev_tx']})
            else:
                state['tx']['vin'].append({'txid': vin['txid'], 'vout': vin['vout']})

    state['tx']['total_outputs'] = 0
    for vout in s['vout']:
        if 'value' in vout:
            buffer_string = "% 3d" % vout['n'] + "."
            buffer_string += "% 14.8f" % vout['value'] + ": " + tx.output_destination(vout['scriptPubKey'])

            if 'confirmations' in s:
                if 'spent' in vout:
                    if vout['spent'] == 'confirmed':
                        buffer_string += " [SPENT]"
                    elif vout['spent'] == 'unconfirmed':
                        buffer_string += " [UNCONFIRMED SPEND]"
                    else:
                        buffer_string += " [UNSPENT]"

            state['tx']['total_outputs'] += vout['value']
            state['tx']['vout_string'].extend(textwrap.wrap(buffer_string,g.x - 5)) # change this to scale with window ?

    if 'total_inputs' in s:
        state['tx']['total_inputs'] = s['total_inputs']

    if 'confirmations' in s:
        state['tx']['confirmations'] = s['confirmations']

    if 'blocktime' in s or 'time' in s:
        state['tx']['time'] = s.get('blocktime', s.get('time'))

    blockhash = s.get('blockhash') or navigation.get('blockhash')
    if blockhash:
        state['tx']['blockhash'] = blockhash

    if state['mode'] == 'tx':
        state['show_results'] = False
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

def queue(state, window, interface_queue, rpc_queue=None):
    while True:
        try:
            s = interface_queue.get(False)
        except Empty:
            return False

        if 'resize' in s: resize(s, state, window, rpc_queue)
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
        elif 'listsinceblock' in s: listsinceblock(s, state, window, rpc_queue)
        elif 'wallet_toggle_tx' in s: wallet_toggle_tx(s, state, window, rpc_queue)
        elif 'listreceivedbyaddress' in s: listreceivedbyaddress(s, state, window, rpc_queue)
        elif 'lastblocktime' in s: lastblocktime(s, state, window)
        elif 'txid' in s: txid(s, state, window, rpc_queue)
        elif 'address_result' in s: tx_search.receive(state, s)
        elif 'sendtoaddress' in s: sendtoaddress(s, state, window, rpc_queue)
        elif 'console_commands' in s: state['console']['commands'] = s['console_commands']
        elif 'consolecommand' in s: consolecommand(s, state, window, rpc_queue)
        elif 'estimatefee' in s: estimatefee(s, state, window)

        elif 'stop' in s:
            return s['stop']
