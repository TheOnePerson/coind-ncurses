"""Read-only Bitcoin Core and BCHN address scans, isolated from the main RPC loop."""
from collections import defaultdict, OrderedDict
from decimal import Decimal
from http.client import HTTPException
from queue import Empty
import time

import global_mod as g
import rpc
from anycoinrpc.authproxy import JSONRPCException


BLOCKS_PER_SCAN = 2000
BLOCKS_PER_BATCH = 32
CACHE_SIZE = 3
CACHE_ROWS = 25000


class SearchError(Exception):
    """A message safe to display in the results window."""


class Cancelled(Exception):
    pass


def filter_candidates(node, descriptor, low, high, check_cancel):
    """Share Core's single scan slot with the other background lookup."""
    while True:
        try:
            result = node.scanblocks('start', descriptor, low, high)
            break
        except JSONRPCException as error:
            if error.code != -8 or 'scan already in progress' not in str(error).lower():
                raise
            time.sleep(0.25)
            check_cancel()
    if (not result['completed'] or result['from_height'] != low
            or result['to_height'] != high):
        raise SearchError('Incomplete block scan. Please retry.')
    return result['relevant_blocks']


def transactions(activity):
    """Combine address-related outputs and spent prevouts by spending/receiving tx."""
    rows = {}
    for event in activity:
        spent = event['type'] == 'spend'
        txid = event['spend_txid'] if spent else event['txid']
        if txid not in rows:
            rows[txid] = dict(txid=txid, height=event.get('height'),
                              blockhash=event.get('blockhash'), net=Decimal(0))
        value = Decimal(str(event['amount']))
        rows[txid]['net'] += -value if spent else value
    return sorted(rows.values(), key=lambda row: row['height'] or 0, reverse=True)


def scan(node, address, emit, check_cancel, cache):
    """Stream a snapshot from newest to oldest. Only reuse verified chain history."""
    if g.coinmode == 'BCH':
        return _scan_bch(node, address, emit, check_cancel, cache)
    if node.getnetworkinfo()['version'] < 290000:
        raise SearchError('Address search requires Bitcoin Core 29.0 or newer.')
    valid = node.validateaddress(address)
    if not valid['isvalid']:
        raise SearchError('Invalid Bitcoin address for this network. Press Shift+G to retry.')
    descriptor = ['addr(%s)' % valid['address']]
    while True:
        check_cancel()
        chain = node.getblockchaininfo()
        tip = chain['blocks']
        index = node.getindexinfo().get('basic block filter index')
        if not index:
            raise SearchError('Address search requires blockfilterindex=1 on the Bitcoin node.')
        height = index['best_block_height']
        if index['synced'] and height >= tip:
            break
        emit(status='Building block filter index', scanned=max(0, height), total=tip)
        check_cancel(5)

    start = chain.get('pruneheight', 0) if chain.get('pruned') else 0
    key = (chain['chain'], valid['address'])
    old = cache.get(key)
    reused = []
    if old and not start:
        old_tip, old_hash, old_rows = old
        if old_tip <= tip and node.getblockhash(old_tip) == old_hash:
            start = old_tip + 1
            reused = old_rows
    total = tip - start + 1
    emit(status='Checking mempool', scanned=0, total=total)
    check_cancel()
    # Query the mempool only once. Otherwise Core scans it again for every batch.
    mempool = transactions(node.getdescriptoractivity([], descriptor, True)['activity'])
    emit(rows=mempool, status='Scanning blocks')
    confirmed = []
    high = tip
    while high >= start:
        check_cancel()
        low = max(start, high - BLOCKS_PER_SCAN + 1)
        # Filter hits are only candidates. Core verifies the actual inputs/outputs.
        candidates = filter_candidates(node, descriptor, low, high, check_cancel)[::-1]
        for i in range(0, len(candidates), BLOCKS_PER_BATCH):
            check_cancel()
            blocks = candidates[i:i + BLOCKS_PER_BATCH]
            rows = transactions(node.getdescriptoractivity(blocks, descriptor, False)['activity'])
            if not rows:
                continue
            check_cancel()
            hashes = {row['blockhash'] for row in rows}
            headers = node.batch_([['getblockheader', h] for h in hashes])
            times = {header['hash']: header['time'] for header in headers}
            for row in rows:
                row['time'] = times[row['blockhash']]
            if len(confirmed) <= CACHE_ROWS:
                confirmed.extend(rows)
            emit(rows=rows)
        high = low - 1
        emit(scanned=tip - high)

    check_cancel()
    if node.getblockhash(tip) != chain['bestblockhash']:
        raise SearchError('Chain changed during search. Partial results. Press R to refresh.')
    if reused:
        emit(rows=reused)
        confirmed.extend(reused)
    complete = False
    if chain.get('pruned') and chain.get('pruneheight', 0):
        status = 'Partial history from block {:,} (pruned node)'.format(start)
    elif chain.get('initialblockdownload'):
        status = 'Partial history through {:,} (node syncing)'.format(tip)
    else:
        complete = True
        status = 'Complete through block {:,}'.format(tip)
        if len(confirmed) <= CACHE_ROWS:
            cache[key] = (tip, chain['bestblockhash'], confirmed)
            cache.move_to_end(key)
            if len(cache) > CACHE_SIZE:
                cache.popitem(last=False)
    emit(status=status, finished=True, complete=complete)


def _bch_unspent(node, outputs, check_cancel):
    """Keep individual outpoints for debits, but show one remaining amount per tx."""
    amounts = {}
    rows = {}
    hashes = {}
    for output in outputs:
        txid, height = output['txid'], output['height']
        amount = Decimal(str(output['amount']))
        amounts[txid, output['vout']] = amount
        if txid not in rows:
            # BCHN before 29.2 returned only the height for each match.
            if height not in hashes:
                check_cancel()
                hashes[height] = output.get('blockhash') or node.getblockhash(height)
            rows[txid] = dict(txid=txid, height=height, blockhash=hashes[height],
                              net=Decimal(0), unspent=True)
        rows[txid]['net'] += amount

    times = {}
    blocks = list(hashes.values())
    for start in range(0, len(blocks), BLOCKS_PER_BATCH):
        check_cancel()
        batch = blocks[start:start + BLOCKS_PER_BATCH]
        for header in node.batch_([['getblockheader', h] for h in batch]):
            times[header['hash']] = header['time']
    for row in rows.values():
        row['time'] = times[row['blockhash']]
    return amounts, sorted(rows.values(), key=lambda row: row['height'], reverse=True)


def mempool_batch(node, txids, check_cancel):
    try:
        return node.batch_([['getrawtransaction', txid, 1] for txid in txids])
    except JSONRPCException as error:
        if error.code != -5:
            raise
    # One transaction leaving the mempool invalidates the batch result. Recover
    # its surviving neighbours without refetching the entire mempool.
    remaining = []
    for txid in txids:
        check_cancel()
        try:
            remaining.append(node.getrawtransaction(txid, 1))
        except JSONRPCException as error:
            if error.code != -5:
                raise
    return remaining


def _bch_mempool(node, script, amounts, emit, check_cancel):
    pool = node.getrawmempool(True)
    txids = list(pool)
    emit(status='Checking BCH mempool', scanned=0, total=len(txids))
    changed = False
    net = defaultdict(Decimal)
    credits = {}
    spent = {}
    for start in range(0, len(txids), BLOCKS_PER_BATCH):
        check_cancel()
        batch = txids[start:start + BLOCKS_PER_BATCH]
        results = mempool_batch(node, batch, check_cancel)
        if len(results) != len(batch):
            changed = True
        for tx in results:
            if tx.get('blockhash') or tx.get('confirmations', 0) > 0:
                changed = True
                continue
            txid = tx['txid']
            for output in tx['vout']:
                if output['scriptPubKey']['hex'].lower() == script:
                    value = Decimal(str(output['value']))
                    credits[txid, output['n']] = value
                    net[txid] += value
            for vin in tx['vin']:
                key = vin['txid'], vin['vout']
                if key in amounts:
                    net[txid] -= amounts[key]
                elif vin['txid'] in pool:
                    spent[key] = txid
        emit(scanned=start + len(batch))

    # A child may have been returned before its parent, even in a different batch.
    for outpoint, value in credits.items():
        if outpoint in spent:
            net[spent[outpoint]] -= value
    rows = []
    for txid, amount in net.items():
        row = dict(txid=txid, net=amount, height=None, blockhash=None)
        if pool[txid].get('time'):
            row['time'] = pool[txid]['time']
        rows.append(row)
    return sorted(rows, key=lambda row: row.get('time', 0), reverse=True), changed


def _scan_bch(node, address, emit, check_cancel, cache):
    valid = node.validateaddress(address)
    if not valid.get('isvalid') or not valid.get('scriptPubKey'):
        raise SearchError('Invalid Bitcoin Cash address for this network. Shift+G to retry.')
    # CashAddr, legacy and token-aware encodings can describe the same script.
    script = valid['scriptPubKey'].lower()
    check_cancel()
    tip = node.getbestblockhash()
    key = ('BCH', script)
    saved = cache.get(key)
    if saved and saved[0] == tip:
        _, amounts, rows = saved
    else:
        check_cancel()
        emit(status='Scanning BCH unspent outputs')
        result = node.scantxoutset('start', ['raw(%s)' % script])
        check_cancel()
        if not result.get('success'):
            raise SearchError('BCH UTXO scan incomplete. R to retry.')
        tip = result.get('bestblock', tip)
        amounts, rows = _bch_unspent(node, result['unspents'], check_cancel)

    emit(status='Checking BCH mempool')
    check_cancel()
    try:
        pending, changed = _bch_mempool(node, script, amounts, emit, check_cancel)
        check_cancel()
        same_tip = node.getbestblockhash() == tip
    except (JSONRPCException, OSError, HTTPException, ValueError, KeyError, TypeError) as error:
        emit(rows=rows)
        reason = 'RPC error %s' % error.code if isinstance(error, JSONRPCException) else 'unavailable'
        raise SearchError('BCH unspent outputs only. Mempool %s. R to retry.' % reason) from error

    if same_tip and len(amounts) <= CACHE_ROWS:
        cache[key] = (tip, amounts, rows)
        cache.move_to_end(key)
        if len(cache) > CACHE_SIZE:
            cache.popitem(last=False)
    if not same_tip:
        status = 'Chain changed during search. Partial results. R to refresh.'
    elif changed:
        status = 'Mempool changed during search. Partial results. R to refresh.'
    else:
        balance = sum(amounts.values(), Decimal(0))
        delta = sum((row['net'] for row in pending), Decimal(0))
        unit = g.coin_unit_test if g.testnet else g.coin_unit
        status = 'UTXOs {:.8f} {}  Mempool {:+.8f} {}  Partial history'.format(balance, unit, delta, unit)
    # Even a successful UTXO scan never supersedes a wallet's spent history.
    emit(rows=pending + rows, status=status, finished=True, complete=False)


def loop(events, requests, cfg, coinmode='BTC'):
    """Run one scan at a time. A new request supersedes the old one."""
    g.coinmode = coinmode
    g.init_coinmode()
    cache = OrderedDict()
    request = requests.get()
    while request is not None:
        if 'cancel' in request:
            request = requests.get()
            continue
        pending = []

        def check_cancel(timeout=0):
            try:
                pending.append(requests.get(timeout=timeout))
            except Empty:
                return
            # Finish just the in-flight RPC. A node-wide scan abort could
            # interrupt a different client's scan on the same node.
            raise Cancelled()

        def emit(**fields):
            events.put(dict(address_result=request['id'], **fields))

        node = None
        try:
            node = rpc.init(events, cfg)
            if node is None:
                return
            scan(node, request['address'], emit, check_cancel, cache)
        except Cancelled:
            pass
        except SearchError as error:
            emit(status=str(error), finished=True, error=True)
        except JSONRPCException as error:
            emit(status='Search incomplete: %s' % error, finished=True, error=True)
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            emit(status='Incomplete search. Check node connection and RPC access. R to retry.',
                 finished=True, error=True)
        finally:
            if node is not None:
                node.close()
        request = pending[0] if pending else requests.get()
