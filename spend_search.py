"""Follow one outpoint using only the configured node, off the UI/RPC loop."""
from http.client import HTTPException
import time

from address_search import (BLOCKS_PER_BATCH, BLOCKS_PER_SCAN, Cancelled, SearchError,
                            filter_candidates, mempool_batch)
from anycoinrpc.authproxy import JSONRPCException
import global_mod as g
import rpc


def _input_index(transaction, point):
    for index, vin in enumerate(transaction['vin']):
        if vin.get('txid') == point['txid'] and vin.get('vout') == point['vout']:
            return index
    return None


def _direct(node, point):
    # Core checks the mempool and, where available, the optional txospenderindex.
    try:
        results = node.gettxspendingprevout([point])
    except JSONRPCException as error:
        if error.code not in (-32601, -1):  # unsupported RPC or index not ready
            raise
        return None
    for item in results:
        if (item['txid'] == point['txid'] and item['vout'] == point['vout']
                and item.get('spendingtxid')):
            return dict(txid=item['spendingtxid'], blockhash=item.get('blockhash'))


def _mempool(node, point, progress, check_cancel):
    pool = node.getrawmempool(True)
    parent = pool.get(point['txid'], {})
    # An unconfirmed parent can identify its immediate children on BCHN.
    ids = parent['spentby'] if 'spentby' in parent else list(pool)
    for i in range(0, len(ids), BLOCKS_PER_BATCH):
        check_cancel()
        progress('Checking mempool', i, len(ids))
        for item in mempool_batch(node, ids[i:i + BLOCKS_PER_BATCH], check_cancel):
            if _input_index(item, point) is not None:
                return dict(txid=item['txid'], blockhash=item.get('blockhash'))


def _filtered(node, point, script, start, stop, progress, check_cancel):
    descriptor = ['raw(%s)' % script]
    for low in range(start, stop + 1, BLOCKS_PER_SCAN):
        check_cancel()
        progress('Checking block filters', low - start, stop - start + 1)
        high = min(stop, low + BLOCKS_PER_SCAN - 1)
        blocks = filter_candidates(node, descriptor, low, high, check_cancel)
        for i in range(0, len(blocks), BLOCKS_PER_BATCH):
            check_cancel()
            activity = node.getdescriptoractivity(blocks[i:i + BLOCKS_PER_BATCH], descriptor, False)
            for event in activity['activity']:
                if (event['type'] == 'spend' and event['prevout_txid'] == point['txid']
                        and event['prevout_vout'] == point['vout']):
                    return dict(txid=event['spend_txid'], blockhash=event['blockhash'])


def _blocks(node, point, start, stop, progress, check_cancel):
    # On nodes without filters (including BCHN), skip decoding every transaction
    # in every block. A serialized outpoint is only a candidate, even in a script.
    if start > stop:
        return None
    needle = (bytes.fromhex(point['txid'])[::-1] + point['vout'].to_bytes(4, 'little')).hex()
    for height in range(start, stop + 1):
        check_cancel()
        progress('Scanning blocks', height - start, stop - start + 1)
        blockhash = node.getblockhash(height)
        check_cancel()
        if needle not in node.getblock(blockhash, 0).lower():
            continue
        check_cancel()
        for item in node.getblock(blockhash, 2)['tx']:
            if _input_index(item, point) is not None:
                return dict(txid=item['txid'], blockhash=blockhash)


def _find(node, source, point, version, progress, check_cancel):
    target = _direct(node, point)
    if target:
        return target
    check_cancel()
    if node.gettxout(point['txid'], point['vout'], True) is not None:
        return None

    blockhash = source.get('blockhash')
    if not blockhash:
        # The displayed parent might have been mined since it was opened.
        blockhash = node.getrawtransaction(point['txid'], 1).get('blockhash')
    if not blockhash or node.gettxout(point['txid'], point['vout'], False) is not None:
        check_cancel()
        target = _mempool(node, point, progress, check_cancel)
        if target:
            return target
        if not blockhash or node.gettxout(point['txid'], point['vout'], False) is not None:
            raise SearchError('Mempool changed. Press Enter to retry.')

    check_cancel()
    header = node.getblockheader(blockhash)
    if header.get('confirmations') == -1:
        raise SearchError('Source block is no longer in the active chain.')
    chain = node.getblockchaininfo()
    # Parent and child may be confirmed in the very same block.
    start = max(header['height'], chain.get('pruneheight', 0))
    stop = chain['blocks']
    if version >= 290000 and source.get('script'):
        index = node.getindexinfo().get('basic block filter index')
        if index:
            end = min(index['best_block_height'], stop)
            target = _filtered(node, point, source['script'], start, end, progress, check_cancel)
            if target:
                return target
            start = max(start, end + 1)
    target = _blocks(node, point, start, stop, progress, check_cancel)
    if not target:
        if chain.get('pruned'):
            raise SearchError('Spend not found in available blocks. This node is pruned.')
        raise SearchError('Spend not found in the active chain. Press Enter to retry.')
    return target


def _verified_transaction(node, point, target, version):
    transaction = rpc.transaction(node, target, version)
    index = _input_index(transaction, point)
    if (index is None or transaction['txid'] != target['txid']
            or transaction.get('in_active_chain') is False):
        raise SearchError('Spending transaction changed. Press Enter to retry.')
    transaction['_navigation'] = dict(target, focus_input=index)
    return transaction


def lookup(node, source, progress, check_cancel):
    """Return a verified spending transaction and its matching input, or None for a UTXO."""
    point = dict(txid=source['txid'], vout=source['vout'])
    version = node.getnetworkinfo()['version'] if g.coinmode == 'BTC' else 0
    if source.get('spender'):
        try:
            return _verified_transaction(node, point, source['spender'], version)
        except (JSONRPCException, SearchError):
            # A reorg can invalidate a previously seen link.
            check_cancel()
    target = _find(node, source, point, version, progress, check_cancel)
    if not target:
        return None
    check_cancel()
    return _verified_transaction(node, point, target, version)


def loop(events, requests, cfg):
    """One independent RPC connection per lookup. Never abort a node-wide scan."""
    while True:
        source = requests.get()
        if source is None:
            return
        if 'cancel' in source or not requests.empty():
            continue
        last_update = 0

        def check_cancel():
            if not requests.empty():
                raise Cancelled()

        def progress(label, count, total):
            nonlocal last_update
            now = time.monotonic()
            if not count or now - last_update >= 0.25:
                status = '{}  {:,}/{:,}'.format(label, count, total)
                events.put(dict(spend_result=source['id'], status=status))
                last_update = now

        node = rpc.init(events, cfg)
        if node is None:
            return
        try:
            result = lookup(node, source, progress, check_cancel)
            check_cancel()
            events.put(dict(spend_result=source['id'], transaction=result))
        except Cancelled:
            pass
        except SearchError as error:
            events.put(dict(spend_result=source['id'], error=str(error)))
        except JSONRPCException as error:
            events.put(dict(spend_result=source['id'], error='Spend lookup: %s' % error))
        except (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError):
            events.put(dict(spend_result=source['id'], error='Spend lookup failed. Check node and block availability.'))
        finally:
            node.close()
