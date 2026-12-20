"""Read-only Bitcoin Core address scans, isolated from the normal RPC loop."""
from collections import OrderedDict
from decimal import Decimal
from http.client import HTTPException
from queue import Empty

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
        result = node.scanblocks('start', descriptor, low, high)
        if (not result['completed'] or result['from_height'] != low
                or result['to_height'] != high):
            raise SearchError('Incomplete block scan. Press R to retry.')
        # Filter hits are only candidates. Core verifies the actual inputs/outputs.
        candidates = result['relevant_blocks'][::-1]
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


def loop(events, requests, cfg):
    """Run one scan at a time. A new request supersedes the old one."""
    g.coinmode = 'BTC'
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
            # Finish just the in-flight RPC. A global scanblocks abort could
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
