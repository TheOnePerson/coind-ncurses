#!/usr/bin/env python
import decimal
import json
import socket
import time

try:
    from http.client import HTTPException
    from queue import Empty
    from urllib.parse import quote
except ImportError:  # Python 2
    from httplib import HTTPException
    from Queue import Empty
    from urllib import quote

from anycoinrpc.authproxy import AuthServiceProxy, JSONRPCException
from console_commands import command_names, prepare_request, rpc_arguments
from diagnostics import local_rpc
import global_mod as g
import peer_info
import wallet_history


def init(interface_queue, cfg, timeout=500):
    rpcuser = cfg.get('rpcuser')
    rpcpassword = cfg.get('rpcpassword')
    if not rpcuser or not rpcpassword:
        interface_queue.put({'stop': "Missing rpcuser or rpcpassword in configuration file"})
        return None

    g.testnet = cfg.get('testnet') == '1'
    port = cfg.get('rpcport') or (g.rpc_port_test if g.testnet else g.rpc_port)
    host = cfg.get('rpcip', cfg.get('rpcconnect', '127.0.0.1'))
    protocol = 'https' if cfg.get('rpcssl') == '1' else 'http'
    path = '/'
    if cfg.get('rpcwallet') is not None:
        path = '/wallet/' + quote(cfg['rpcwallet'], safe='')
    url = '%s://%s:%s@%s:%s%s' % (protocol, quote(rpcuser, safe=''),
                                   quote(rpcpassword, safe=''), host, port, path)
    return AuthServiceProxy(url, None, timeout)


def getblock(rpchandle, interface_queue, block_to_get, queried=False, new=False, focus_txid=None):
    if len(str(block_to_get)) < 9 and str(block_to_get).isdigit():
        blockhash = rpchandle.getblockhash(int(block_to_get))
    else:
        blockhash = block_to_get
    block = rpchandle.getblock(blockhash)
    if queried:
        block['queried'] = queried
    if new:
        block['new'] = True
    event = {'getblock': block}
    if focus_txid is not None:
        event['focus_txid'] = focus_txid
    interface_queue.put(event)
    return block


def balances(rpc, core_version):
    # getbalances.mine.trusted can include unconfirmed change. Keep minconf=1.
    confirmed = rpc.getbalance('*', 1) if core_version >= 300000 else rpc.getbalance('*', 1, True)
    if core_version >= 190000:
        pending = rpc.getbalances()['mine']['untrusted_pending']
    else:
        pending = rpc.getunconfirmedbalance()
    return {'getbalance': confirmed, 'getunconfirmedbalance': pending}


def import_address(rpc, request, core_version):
    address = request['address']
    label = request['account']
    info = rpc.getwalletinfo() if core_version >= 210000 else {}
    if not info.get('descriptors') and core_version < 300000:
        return rpc.importaddress(address, label, request['rescan'])
    if info.get('private_keys_enabled'):
        raise JSONRPCException({'code': -4, 'message': 'Address import requires a watch-only descriptor wallet'})

    # Core supplies the canonical descriptor, including the required checksum.
    desc = rpc.getdescriptorinfo('addr(%s)' % address)['descriptor']
    result = rpc.importdescriptors([{'desc': desc, 'label': label,
                                     'timestamp': 0 if request['rescan'] else 'now'}])[0]
    if not result['success']:
        raise JSONRPCException(result['error'])
    return result


def sendtoaddress(rpc, request):
    if request.get('fee_rate'):
        # The UI and estimatesmartfee use BTC/kvB, sendtoaddress uses sat/vB.
        rate = decimal.Decimal(request['fee_rate']) * 100000
        return rpc.sendtoaddress(address=request['address'], amount=request['amount'],
                                 comment=request['comment'], comment_to=request['comment_to'],
                                 fee_rate=format(rate, '.3f'))
    return rpc.sendtoaddress(request['address'], request['amount'],
                             request['comment'], request['comment_to'])


def estimate_fees(rpc, core_version):
    estimates = []
    try:
        for target in (2, 5):
            result = rpc.estimatesmartfee(target)
            # Insufficient observations are a normal result, especially at startup.
            if result and result.get('feerate'):
                estimate = {'blocks': result.get('blocks', target), 'value': result['feerate']}
                if estimate not in estimates:
                    estimates.append(estimate)
    except JSONRPCException as error:
        if error.code != -32601 or core_version >= 160000:
            return []
        # Older daemons and some forks implement only estimatefee.
        try:
            estimates = [{'blocks': n, 'value': rpc.estimatefee(n)} for n in (1, 5)]
        except JSONRPCException:
            try:
                estimates = [{'blocks': 1, 'value': rpc.estimatefee()}]
            except JSONRPCException:
                return []
    return [item for item in estimates if item['value'] and item['value'] > 0]


def raw_transaction(rpc, txid, core_version, blockhash=None, verbose=False):
    verbosity = 2 if verbose and core_version >= 250000 else 1
    # BCHN supports a block hint even though core_version is 0 for forks.
    if blockhash and (core_version >= 160000 or g.coinmode == 'BCH'):
        return rpc.getrawtransaction(txid, verbosity, blockhash)
    return rpc.getrawtransaction(txid, verbosity)


def transaction(rpc, request, core_version):
    verbose = request.get('verbose', False)
    tx = raw_transaction(rpc, request['txid'], core_version, request.get('blockhash'), verbose)
    if 'size' not in tx:
        tx['size'] = len(tx['hex']) // 2

    # Some nodes return only the block hash. Use the height of that exact
    # block, even if the chain tip changes while the transaction is loading.
    blockhash = tx.get('blockhash') or request.get('blockhash')
    if blockhash and tx.get('confirmations', 0) > 0 and tx.get('blockheight') is None:
        height = tx.get('height')
        if height is None and blockhash == request.get('blockhash'):
            height = request.get('blockheight')
        if height is None:
            header = _optional(rpc.getblockheader, blockhash)
            if isinstance(header, dict):
                height = header.get('height')
        if height is not None:
            tx['blockheight'] = height

    if 'coinbase' in tx['vin'][0]:
        tx['total_inputs'] = 'coinbase'
    elif verbose:
        previous = {}
        for vin in tx['vin']:
            if 'prevout' in vin:
                vin['prev_tx'] = vin['prevout']
                continue
            txid = vin['txid']
            try:
                if txid not in previous:
                    previous[txid] = rpc.getrawtransaction(txid, 1)
                vin['prev_tx'] = previous[txid]['vout'][vin['vout']]
            except JSONRPCException:
                # A previous transaction may be unavailable without -txindex.
                continue
        if all('prev_tx' in vin for vin in tx['vin']):
            tx['total_inputs'] = sum(vin['prev_tx']['value'] for vin in tx['vin'])

    for vout in tx['vout']:
        script = vout.get('scriptPubKey', {})
        if script.get('type') == 'nulldata' or script.get('hex', '')[:2].lower() == '6a':
            # OP_RETURN never enters the UTXO set. A null gettxout is not a spend.
            vout['spent'] = 'unspendable'
        elif verbose and tx.get('confirmations', 0) > 0:
            if rpc.gettxout(tx['txid'], vout['n'], False) is None:
                vout['spent'] = 'confirmed'
            elif rpc.gettxout(tx['txid'], vout['n'], True) is None:
                vout['spent'] = 'unconfirmed'
            else:
                vout['spent'] = False
    tx['verbose'] = verbose
    return tx


def update(rpc, interface_queue, core_version, previous_height, wallet_enabled):
    for method in ('getnettotals', 'getconnectioncount'):
        interface_queue.put({method: getattr(rpc, method)()})
    mining = rpc.getmininginfo()
    interface_queue.put({'getmininginfo': mining})

    if wallet_enabled:
        try:
            interface_queue.put(balances(rpc, core_version))
        except JSONRPCException as error:
            reasons = {-32601: 'wallet disabled', -18: 'wallet not loaded',
                       -19: 'select a wallet with --wallet'}
            interface_queue.put({'wallet_unavailable': reasons.get(error.code, str(error))})

    height = mining['blocks']
    if height != previous_height:
        interface_queue.put({'lastblocktime': 0 if previous_height is None else time.time()})
        block = getblock(rpc, interface_queue, height, new=True)
        if height > 0:
            try:
                coinbase = raw_transaction(rpc, block['tx'][0], core_version, block['hash'])
                amount = sum(output['value'] for output in coinbase['vout'])
                interface_queue.put({'coinbase': amount, 'height': height})
            except JSONRPCException:
                pass  # Some daemons need -txindex even for the coinbase.
        for count in (g.blocks_per_day, 2016):
            rate = rpc.getnetworkhashps(count)
            interface_queue.put({'getnetworkhashps': {'blocks': count, 'value': rate}})
        interface_queue.put({'estimatefee': estimate_fees(rpc, core_version)})
    return height


def _echoes_private_input(encoded, value):
    # A node can echo just one key or descriptor from a private array.
    if isinstance(value, dict):
        return any(_echoes_private_input(encoded, item) for item in value.values())
    if isinstance(value, list):
        return any(_echoes_private_input(encoded, item) for item in value)
    return isinstance(value, str) and value and json.dumps(value)[1:-1] in encoded


def console_command(rpc, command, secrets=None):
    if secrets is None:
        request = prepare_request(command)
        command = request['consolecommand']
        secrets = request.get('console_secrets', {})
    method, arguments = rpc_arguments(command, secrets)
    try:
        result = getattr(rpc, method)(*arguments)
    except JSONRPCException as error:
        if error.code in (-28, -342, -343):
            raise
        if secrets:
            return '%s: RPC error (details hidden for private input)' % error.code
        return str(error)
    if secrets and result is not None:
        # A daemon may echo an argument, including in a nested JSON result.
        encoded = json.dumps(result, default=str)
        if any(_echoes_private_input(encoded, arguments[index]) for index in secrets):
            return '[Response hidden because it contains private input]'
    return result


def wallet_entries(rpc, core_version, include_change=False):
    if include_change and core_version >= 250000:
        if core_version < 300000:
            return rpc.listsinceblock(include_watchonly=True, include_change=True)
        return rpc.listsinceblock(include_change=True)
    args = () if core_version >= 300000 else ('', 1, True)
    return rpc.listsinceblock(*args)


def wallet_details(rpc, txids, core_version, cache=None):
    """Cache only immutable outpoints and output counts, never wallet balances."""
    if cache is None:
        cache = {}
    missing = list(txids.difference(cache))
    for start in range(0, len(missing), 32):
        batch = missing[start:start + 32]
        if core_version >= 210000:
            try:
                # The wallet can decode its own transactions even without txindex.
                results = rpc.batch_([['gettransaction', txid, None, True] for txid in batch])
                for result in results:
                    decoded = result['decoded']
                    cache[result['txid']] = _wallet_io(decoded)
                continue
            except JSONRPCException:
                # A single unavailable transaction can fail the entire batch.
                pass
        for txid in batch:
            try:
                tx = rpc.gettransaction(txid)
                cache[txid] = _wallet_io(rpc.decoderawtransaction(tx['hex']))
            except JSONRPCException:
                continue
    return {txid: cache.get(txid) for txid in txids}


def _wallet_io(decoded):
    inputs = tuple((vin['txid'], vin['vout']) for vin in decoded['vin'] if 'txid' in vin)
    return inputs, len(decoded['vout'])


def _optional(call, *args):
    """Some daemons or restricted accounts don't support all status calls."""
    try:
        return call(*args)
    except JSONRPCException as error:
        if error.code in (-28, -342, -343):
            raise
        return None


def chain_status(rpc, previous, lookback=None):
    """Sample the chain for Home even when Debug has never been opened."""
    chain = _optional(rpc.getblockchaininfo)
    if not isinstance(chain, dict):
        return previous  # A missed sample must not clear an existing deadline.
    data = {'getblockchaininfo': chain}
    if chain.get('initialblockdownload') is True:
        uptime = _optional(rpc.uptime)
        if not isinstance(uptime, int) or uptime < 0:
            # Use only continuously observed IBD time if uptime is unavailable.
            now = time.monotonic()
            data['ibd_since'] = previous.get('ibd_since', now)
            uptime = int(now - data['ibd_since'])
        data['uptime'] = uptime

    # Default to one day's worth of blocks, independent of the hashrate estimates.
    # Test networks can deliberately switch to minimum difficulty.
    if lookback is None:
        lookback = g.blocks_per_day
    height = chain.get('blocks')
    if (chain.get('chain') == 'main' and lookback and
            isinstance(height, int) and height >= lookback and chain.get('difficulty')):
        data['reference_blocks'] = lookback
        tip = chain.get('bestblockhash')
        if (tip and tip == previous.get('getblockchaininfo', {}).get('bestblockhash')
                and previous.get('reference_blocks') == lookback
                and 'reference_difficulty' in previous):
            data['reference_difficulty'] = previous['reference_difficulty']
        else:
            blockhash = _optional(rpc.getblockhash, height - lookback)
            header = _optional(rpc.getblockheader, blockhash) if blockhash else None
            if isinstance(header, dict) and header.get('difficulty'):
                data['reference_difficulty'] = header['difficulty']
    return data


def _logpath(info):
    # Never forward the list of active RPC commands to the UI.
    if isinstance(info, dict) and isinstance(info.get('logpath'), str):
        return info['logpath']


def diagnostics(rpc):
    data = {}
    for method in ('getnetworkinfo', 'getpeerinfo', 'getblockchaininfo', 'getindexinfo', 'uptime',
                   'getmempoolinfo', 'getrpcinfo'):
        result = _optional(getattr(rpc, method))
        if method == 'getpeerinfo':
            # Only send counts to Debug, independently of the Peers screen and its filters.
            if isinstance(result, list):
                data['peer_counts'] = peer_info.network_counts(result)
        elif method == 'getrpcinfo':
            path = _logpath(result)
            if path:
                data['logpath'] = path
        elif result is not None:
            data[method] = result
    return data


def handle_request(rpc, interface_queue, s, core_version, blockcount, wallet_cache=None):
    if not isinstance(s, dict):
        s = {s: True}
    if 'diagnostics' in s:
        interface_queue.put({'diagnostics': diagnostics(rpc), 'timestamp': time.time()})
    elif 'consolecommand' in s:
        try:
            if 'console_secrets' not in s:
                s = prepare_request(s['consolecommand'])
            command = s['consolecommand']
            result = console_command(rpc, command, s.get('console_secrets', {}))
        except ValueError:
            interface_queue.put({'rpc_error': 'Invalid console command or argument.'})
            return
        interface_queue.put({'consolecommand': command, 'consoleresponse': result})
    elif 'getbestblockhash' in s:
        getblock(rpc, interface_queue, rpc.getbestblockhash(), queried='getbestblockhash')
    elif 'fork_detail' in s:
        # A side branch may have headers only. Keep these out of the height-indexed block cache.
        header = _optional(rpc.getblockheader, s['fork_detail'])
        point = s.get('fork_point')
        common = _optional(rpc.getblockhash, point) if point is not None else None
        interface_queue.put(dict(s, header=header if isinstance(header, dict) else None,
                                 common_hash=common))
    elif 'getblockhash' in s or 'getblock' in s:
        method = 'getblockhash' if 'getblockhash' in s else 'getblock'
        getblock(rpc, interface_queue, s[method], queried=method, focus_txid=s.get('focus_txid'))
    elif 'txid' in s:
        try:
            tx = transaction(rpc, s, core_version)
        except JSONRPCException:
            tx = {'txid': s['txid'], 'size': -1}
        # Commit navigation only once the UI accepts the corresponding response.
        tx['_navigation'] = s
        interface_queue.put(tx)
    elif 'listsinceblock' in s:
        history = wallet_entries(rpc, core_version)
        entries = history['transactions']
        sends = {e['txid'] for e in entries if e['category'] == 'send'}
        receives = {e['txid'] for e in entries if e['category'] == 'receive'}
        candidates = sends & receives
        details = wallet_details(rpc, candidates, core_version, wallet_cache)
        history['counts'] = {txid: (len(io[0]), io[1]) for txid, io in details.items() if io}
        interface_queue.put({'listsinceblock': history})
    elif 'listreceivedbyaddress' in s:
        args = (0, True) if core_version >= 300000 else (0, True, True)
        addresses = rpc.listreceivedbyaddress(*args)
        if addresses:
            entries = wallet_entries(rpc, core_version, include_change=True)['transactions']
            sends = {e['txid'] for e in entries if e['category'] == 'send' and wallet_history.active(e)}
            details = wallet_details(rpc, sends, core_version, wallet_cache)
            addresses = wallet_history.address_totals(addresses, entries, details)
        interface_queue.put({'listreceivedbyaddress': addresses})
    elif 'importaddress' in s:
        result = import_address(rpc, s['importaddress'], core_version)
        interface_queue.put({'importaddress': result})
    elif 'sendtoaddress' in s:
        if 'walletpassphrase' in s:
            rpc.walletpassphrase(s['walletpassphrase'], 60)
        try:
            txid = sendtoaddress(rpc, s['sendtoaddress'])
            interface_queue.put({'sendtoaddress': txid})
        finally:
            if 'walletpassphrase' in s:
                rpc.walletlock()
    elif 'findblockbytimestamp' in s:
        block_to_try = 0
        for _ in range(15):
            block = getblock(rpc, interface_queue, block_to_try, queried='findblockbytimestamp')
            delta = s['findblockbytimestamp'] - block['time']
            if abs(delta) <= 3600:
                break
            next_height = max(0, min(blockcount, block_to_try + int(delta / 600)))
            if next_height == block_to_try:
                break
            block_to_try = next_height
    else:
        for method in ('getpeerinfo', 'getwalletinfo', 'getrawmempool', 'getchaintips'):
            if method in s:
                interface_queue.put({method: getattr(rpc, method)()})
                return
        for method in ('settxfee', 'backupwallet', 'getnewaddress'):
            if method in s:
                interface_queue.put({method: getattr(rpc, method)(s[method])})
                return


RETRY_SECONDS = 5
POLL_TIMEOUT = 15


class SessionQueue:
    """Bind UI requests to the last connection acknowledged by the UI."""

    def __init__(self, queue, state):
        self.queue = queue
        self.state = state

    def put(self, request):
        if request in ({'stop': True}, {'reconnect': True}):
            self.queue.put(request)
        elif self.state.get('online'):
            self.queue.put({'session': self.state['session'], 'request': request})

    def qsize(self):
        try:
            return self.queue.qsize()
        except NotImplementedError:
            return 0


def _reason(error):
    # Never include the RPC URL, request, credentials or arbitrary server text.
    if isinstance(error, JSONRPCException):
        return {-28: 'Node starting', 401: 'Access denied', 403: 'Access denied'}.get(
            error.code, 'RPC error %s' % error.code)
    if isinstance(error, ConnectionRefusedError):
        return 'Connection refused'
    if isinstance(error, socket.timeout):
        return 'Timed out'
    if isinstance(error, socket.gaierror):
        return 'Host not found'
    if isinstance(error, ValueError):
        return 'Invalid response'
    return 'Connection lost'


def _wait_for_retry(rpc_queue, deadline):
    while time.monotonic() < deadline:
        try:
            message = rpc_queue.get(True, max(0, deadline - time.monotonic()))
        except Empty:
            break
        if message == {'stop': True}:
            return False
        if message == {'reconnect': True}:
            break
        # Discard queued work as soon as possible, including any private input.
        del message
    return True


def _session(rpc, interface_queue, rpc_queue, cfg, session, difficulty_lookback=None):
    network = rpc.getnetworkinfo()
    interface_queue.put({'getnetworkinfo': network})
    try:
        names = command_names(rpc.help())
        if names:
            interface_queue.put({'console_commands': names})
    except JSONRPCException:
        # A restricted RPC account can still use the built-in completions.
        pass
    core_version = network['version'] if g.coinmode == 'BTC' else 0
    wallet_enabled = cfg.get('disablewallet') != '1'
    if not wallet_enabled:
        interface_queue.put({'wallet_unavailable': 'wallet disabled'})

    height = None
    next_update = next_status = 0
    status = {}
    # Home needs the same block storage hints even if Debug is never opened.
    logpath = _logpath(_optional(rpc.getrpcinfo)) if local_rpc(cfg) else None
    wallet_cache = {}
    while True:
        if time.monotonic() >= next_update:
            previous_height = height
            height = update(rpc, interface_queue, core_version, height, wallet_enabled)
            syncing = status.get('getblockchaininfo', {}).get('initialblockdownload')
            if time.monotonic() >= next_status or (height != previous_height and not syncing):
                status = chain_status(rpc, status, difficulty_lookback)
                interface_queue.put({'chain_status': dict(status, logpath=logpath)})
                next_status = time.monotonic() + 30
            interface_queue.put({'connection': {'online': True, 'session': session,
                                                'updated': time.time()}})
            next_update = time.monotonic() + 2
        try:
            message = rpc_queue.get(True, 0.1)
        except Empty:
            continue
        if message == {'stop': True}:
            return
        if not isinstance(message, dict) or message.get('session') != session:
            del message
            continue
        request = message['request']
        del message
        try:
            # Rescans and large wallet queries can take much longer than a poll.
            if request not in ('diagnostics', 'getpeerinfo'):
                rpc._set_timeout(500)
            try:
                handle_request(rpc, interface_queue, request, core_version, height, wallet_cache)
            except JSONRPCException as error:
                if error.code in (-28, -342, -343):
                    raise
                if request == 'getpeerinfo':
                    # The automatic poll may finish after the user has left Peers.
                    interface_queue.put({'getpeerinfo': None, 'error': str(error)})
                else:
                    method = request if isinstance(request, str) else next(iter(request), None)
                    interface_queue.put({'rpc_error': str(error), 'failed_request': method})
        except (JSONRPCException, OSError, HTTPException, ValueError):
            if isinstance(request, dict) and any(k in request for k in (
                    'consolecommand', 'sendtoaddress', 'getnewaddress', 'backupwallet',
                    'importaddress', 'settxfee')):
                interface_queue.put({'uncertain_result': True})
            raise
        finally:
            del request
            rpc._set_timeout(POLL_TIMEOUT)


def loop(interface_queue, rpc_queue, cfg, coinmode=None, difficulty_lookback=None):
    if coinmode is not None:
        g.coinmode = coinmode
        g.init_coinmode()
    session = 0
    while True:
        rpc = None
        session += 1
        try:
            rpc = init(interface_queue, cfg, timeout=POLL_TIMEOUT)
            if rpc is None:
                return
            _session(rpc, interface_queue, rpc_queue, cfg, session, difficulty_lookback)
            return
        except (JSONRPCException, OSError, HTTPException, ValueError) as error:
            deadline = time.monotonic() + RETRY_SECONDS
            interface_queue.put({'connection': {'online': False, 'error': _reason(error),
                                                'retry_at': deadline}})
        finally:
            if rpc is not None:
                rpc.close()
        if not _wait_for_retry(rpc_queue, deadline):
            return
