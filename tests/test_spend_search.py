import unittest
from queue import Queue
from threading import Thread
from unittest.mock import Mock, call, patch

import global_mod as g
import rpc
import spend_search
from anycoinrpc.authproxy import JSONRPCException
from address_search import Cancelled, SearchError


PARENT = '0123456789abcdef' * 4
CHILD = 'cd' * 32
POINT = dict(txid=PARENT, vout=258)
SOURCE = dict(POINT, blockhash='parent-block', script='0014' + 'ab' * 20)
MISSING = JSONRPCException(dict(code=-32601, message='Method not found'))


class SpendSearchTests(unittest.TestCase):
    def setUp(self):
        coin = patch.object(g, 'coinmode', 'BTC')
        coin.start()
        self.addCleanup(coin.stop)
        node = self.node = Mock()
        node.getnetworkinfo.return_value = dict(version=320100)
        node.gettxspendingprevout.return_value = [POINT]
        node.gettxout.return_value = None
        node.getblockheader.return_value = dict(height=10, confirmations=3)
        node.getblockchaininfo.return_value = dict(blocks=12, pruned=False)
        node.getindexinfo.return_value = {'basic block filter index': dict(synced=True, best_block_height=12)}
        self.tx = dict(txid=CHILD, size=219, vin=[dict(POINT, vout=0), POINT], vout=[])
        node.getrawtransaction.return_value = self.tx
        self.progress = Mock()
        self.cancel = Mock()

    def lookup(self, source=SOURCE):
        return spend_search.lookup(self.node, source, self.progress, self.cancel)

    def test_indexed_and_unconfirmed_spends_use_exact_input_and_block_hint(self):
        for blockhash in ('spending-block', None):
            self.node.gettxspendingprevout.return_value = [
                dict(POINT, vout=0, spendingtxid='other'), dict(POINT, spendingtxid=CHILD, blockhash=blockhash)]
            result = self.lookup()
            self.node.gettxspendingprevout.assert_called_with([POINT])
            self.assertEqual(result['_navigation']['focus_input'], 1)
            self.assertEqual(result['_navigation']['blockhash'], blockhash)
        self.assertEqual(self.node.getrawtransaction.call_args_list,
                         [call(CHILD, 1, 'spending-block'), call(CHILD, 1)])
        self.node.gettxout.assert_not_called()
        self.node.getblock.assert_not_called()
        self.node.getindexinfo.assert_not_called()

    def test_nonmatching_transaction_never_opens(self):
        self.node.gettxspendingprevout.return_value = [dict(POINT, spendingtxid=CHILD)]
        self.tx['vin'] = [dict(POINT, vout=257), dict(POINT, txid='wrong')]
        with self.assertRaisesRegex(SearchError, 'changed'):
            self.lookup()

    def test_return_link_skips_scan_only_if_spender_still_in_active_chain(self):
        source = dict(SOURCE, spender=dict(txid=CHILD, blockhash='block'))
        self.assertEqual(self.lookup(source)['txid'], CHILD)
        self.node.getrawtransaction.assert_called_once_with(CHILD, 1, 'block')
        self.node.gettxspendingprevout.assert_not_called()
        self.tx['in_active_chain'] = False
        self.node.gettxout.return_value = dict(value=1)
        self.assertIsNone(self.lookup(source))
        self.node.gettxspendingprevout.assert_called_once_with([POINT])

    def test_unspent_and_op_return_do_not_start_scans(self):
        self.node.gettxout.return_value = dict(value=1)
        self.assertIsNone(self.lookup())
        self.node.gettxout.assert_called_once_with(PARENT, 258, True)
        self.node.getblockheader.assert_not_called()
        self.node.getrawmempool.assert_not_called()
        self.tx.update(confirmations=2, vin=[dict(coinbase='00')],
                       vout=[dict(n=0, value=0, scriptPubKey=dict(hex='6a01ff'))])
        result = rpc.transaction(self.node, dict(txid=CHILD, verbose=True), 320100)
        self.assertEqual(result['vout'][0]['spent'], 'unspendable')
        self.assertEqual(self.node.gettxout.call_count, 1)

    def test_filter_scan_includes_source_block_and_checks_both_prevout_fields(self):
        self.node.scanblocks.return_value = dict(completed=True, from_height=10, to_height=12,
                                               relevant_blocks=['parent-block', 'other-block'])
        event = dict(type='spend', prevout_txid=PARENT, prevout_vout=258,
                     spend_txid=CHILD, blockhash='parent-block')
        self.node.getdescriptoractivity.return_value = dict(activity=[
            dict(type='receive'), dict(event, prevout_vout=257, spend_txid='other'),
            dict(event, prevout_txid='other', spend_txid='other'), event])
        self.assertEqual(self.lookup()['txid'], CHILD)
        desc = ['raw(%s)' % SOURCE['script']]
        self.node.scanblocks.assert_called_once_with('start', desc, 10, 12)
        self.node.getdescriptoractivity.assert_called_once_with(['parent-block', 'other-block'], desc, False)
        self.node.getrawtransaction.assert_called_once_with(CHILD, 1, 'parent-block')
        self.node.getblock.assert_not_called()

    @patch('address_search.time.sleep')
    def test_busy_block_filter_scan_waits_instead_of_aborting_other_lookups(self, sleep):
        self.node.scanblocks.side_effect = [
            JSONRPCException(dict(code=-8, message='Scan already in progress')),
            dict(completed=True, from_height=10, to_height=12, relevant_blocks=['block12'])]
        self.node.getdescriptoractivity.return_value = dict(activity=[
            dict(type='spend', prevout_txid=PARENT, prevout_vout=258, spend_txid=CHILD, blockhash='block12')])
        self.assertEqual(self.lookup()['txid'], CHILD)
        self.assertEqual([c.args[0] for c in self.node.scanblocks.call_args_list], ['start', 'start'])
        sleep.assert_called_once()

    def test_bchn_mempool_checks_only_known_children_of_an_unconfirmed_parent(self):
        g.coinmode = 'BCH'
        self.node.gettxspendingprevout.side_effect = MISSING
        self.node.getrawmempool.return_value = {PARENT: dict(spentby=[CHILD]), CHILD: {}, 'unrelated': {}}
        self.node.batch_.return_value = [self.tx]
        self.node.getrawtransaction.side_effect = [dict(txid=PARENT), self.tx]
        self.assertEqual(self.lookup(dict(SOURCE, blockhash=None))['txid'], CHILD)
        self.node.batch_.assert_called_once_with([['getrawtransaction', CHILD, 1]])
        self.node.getblockheader.assert_not_called()

    def test_bchn_mempool_spends_of_a_confirmed_output(self):
        g.coinmode = 'BCH'
        self.node.gettxspendingprevout.side_effect = MISSING
        self.node.gettxout.side_effect = [None, dict(value=3)]
        self.node.getrawmempool.return_value = {CHILD: {}, 'unrelated': {}}
        self.node.batch_.return_value = [dict(vin=[dict(POINT, vout=0)]), self.tx]
        self.assertEqual(self.lookup()['txid'], CHILD)
        self.node.getblock.assert_not_called()

    def test_bchn_decodes_only_candidate_blocks_and_rejects_embedded_bytes(self):
        g.coinmode = 'BCH'
        self.node.gettxspendingprevout.side_effect = MISSING
        self.node.getblockhash.side_effect = lambda h: 'block%d' % h
        raw = 'abcd' + 'efcdab8967452301' * 4 + '02010000' + 'ff'
        self.node.getblock.side_effect = [
            '00', raw, dict(tx=[dict(vin=[dict(coinbase='00')])]), raw, dict(tx=[self.tx])]
        self.assertEqual(self.lookup()['txid'], CHILD)
        self.assertEqual(self.node.getblock.call_args_list, [
            call('block10', 0), call('block11', 0), call('block11', 2),
            call('block12', 0), call('block12', 2)])
        self.node.getrawtransaction.assert_called_once_with(CHILD, 1, 'block12')
        self.node.getindexinfo.assert_not_called()

    def test_cancel_before_next_block_and_pruned_range(self):
        self.node.getblockchaininfo.return_value = dict(blocks=12, pruned=True, pruneheight=12)
        self.node.getindexinfo.return_value = {}
        self.node.getblock.return_value = 'ff'
        with self.assertRaisesRegex(SearchError, 'pruned'):
            self.lookup()
        self.node.getblockhash.assert_called_once_with(12)
        self.cancel.side_effect = Cancelled()
        with self.assertRaises(Cancelled):
            self.lookup()
        self.node.getblockhash.assert_called_once_with(12)
        self.node.scanblocks.assert_not_called()

    def test_worker_closes_connections_and_survives_rpc_errors(self):
        events, requests = Queue(), Queue()
        self.node.gettxspendingprevout.side_effect = [
            JSONRPCException(dict(code=-5, message='gone')), [dict(POINT, spendingtxid=CHILD)]]
        with patch.object(rpc, 'init', return_value=self.node):
            worker = Thread(target=spend_search.loop, args=(events, requests, {}), daemon=True)
            worker.start()
            try:
                requests.put(dict(SOURCE, id=1))
                error = events.get(timeout=2)
                self.assertEqual(error['spend_result'], 1)
                self.assertIn('gone', error['error'])
                requests.put(dict(SOURCE, id=2))
                hit = events.get(timeout=2)
                self.assertEqual(hit['spend_result'], 2)
                self.assertEqual(hit['transaction']['txid'], CHILD)
            finally:
                requests.put(None)
                worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.node.close.call_count, 2)
