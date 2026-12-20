import unittest
from collections import OrderedDict
from decimal import Decimal
from queue import Queue
from unittest.mock import Mock, call, patch

import address_search
import tx_search


class AddressScanTests(unittest.TestCase):
    def setUp(self):
        self.node = Mock()
        self.node.getnetworkinfo.return_value = {'version': 320100}
        self.node.validateaddress.return_value = {'isvalid': True, 'address': 'dest'}
        self.chain = dict(chain='main', blocks=6, bestblockhash='block6', pruned=False)
        self.node.getblockchaininfo.return_value = self.chain
        self.index = dict(best_block_height=6, synced=True)
        self.node.getindexinfo.return_value = {'basic block filter index': self.index}
        self.node.getblockhash.side_effect = lambda height: 'block%d' % height
        self.node.scanblocks.side_effect = self.scan_blocks
        self.node.getdescriptoractivity.side_effect = self.activity
        self.node.batch_.side_effect = lambda calls: [{'hash': h, 'time': 100} for method, h in calls]
        self.cache = OrderedDict()
        self.updates = []
        self.cancel = Mock()

    def scan_blocks(self, action, descriptors, low, high):
        self.assertEqual((action, descriptors), ('start', ['addr(dest)']))
        return dict(completed=True, from_height=low, to_height=high,
                    relevant_blocks=['block%d' % i for i in (1, 4, 5) if low <= i <= high])

    def activity(self, blocks, descriptors, mempool):
        self.assertEqual(descriptors, ['addr(dest)'])
        if mempool:
            self.assertEqual(blocks, [])
            return {'activity': [dict(type='receive', txid='pending', amount=0.1)]}
        events = []
        if 'block1' in blocks:
            events.append(dict(type='receive', txid='first', amount=1, height=1, blockhash='block1'))
        if 'block4' in blocks:
            events.extend([dict(type='spend', spend_txid='second', prevout_txid='first',
                                amount=1, height=4, blockhash='block4'),
                           dict(type='receive', txid='second', amount=0.1, height=4, blockhash='block4'),
                           dict(type='receive', txid='second', amount=0.2, height=4, blockhash='block4')])
        return {'activity': events}

    def run_scan(self):
        self.updates.clear()
        address_search.scan(self.node, 'dest', lambda **event: self.updates.append(event),
                            self.cancel, self.cache)
        return [r for event in self.updates for r in event.get('rows', [])]

    @patch.object(address_search, 'BLOCKS_PER_SCAN', 3)
    def test_streams_backwards_without_gaps_and_groups_exact_amounts(self):
        rows = self.run_scan()
        self.assertEqual([c.args[2:] for c in self.node.scanblocks.call_args_list],
                         [(4, 6), (1, 3), (0, 0)])
        self.assertEqual([r['txid'] for r in rows], ['pending', 'second', 'first'])
        self.assertEqual([r['net'] for r in rows], [Decimal('0.1'), Decimal('-0.7'), 1])
        self.assertEqual(rows[1]['blockhash'], 'block4')
        self.assertEqual(rows[1]['time'], 100)
        self.assertTrue(self.updates[-1]['finished'])
        self.node.getrawtransaction.assert_not_called()
        self.node.importdescriptors.assert_not_called()
        self.node.importaddress.assert_not_called()

    def test_waits_for_filter_index_then_starts_automatically(self):
        self.node.getindexinfo.side_effect = [
            {'basic block filter index': dict(best_block_height=2, synced=False)},
            {'basic block filter index': self.index}]
        self.run_scan()
        self.assertEqual(self.updates[0], dict(status='Building block filter index', scanned=2, total=6))
        self.assertIn(call(5), self.cancel.call_args_list)
        self.node.scanblocks.assert_called_once()

    def test_wait_can_be_cancelled_without_aborting_another_clients_scan(self):
        self.index.update(best_block_height=1, synced=False)
        self.cancel.side_effect = [None, address_search.Cancelled()]
        with self.assertRaises(address_search.Cancelled):
            self.run_scan()
        self.node.scanblocks.assert_not_called()
        self.assertFalse(self.cache)

    def test_missing_index_old_core_or_invalid_address_explains_problem(self):
        self.node.getindexinfo.return_value = {'txindex': self.index}
        with self.assertRaisesRegex(address_search.SearchError, 'blockfilterindex=1'):
            self.run_scan()
        self.node.validateaddress.return_value = {'isvalid': False}
        with self.assertRaisesRegex(address_search.SearchError, 'Invalid Bitcoin address'):
            self.run_scan()
        self.node.getnetworkinfo.return_value = {'version': 230200}
        with self.assertRaisesRegex(address_search.SearchError, '29.0'):
            self.run_scan()
        self.node.scanblocks.assert_not_called()

    def test_reuses_only_verified_confirmations_and_rechecks_mempool(self):
        first = self.run_scan()
        self.node.scanblocks.reset_mock()
        self.assertEqual(self.run_scan(), first)
        self.node.scanblocks.assert_not_called()
        self.assertEqual(self.node.getdescriptoractivity.call_args, call([], ['addr(dest)'], True))
        self.chain.update(blocks=8, bestblockhash='block8')
        self.index.update(best_block_height=8)
        self.assertEqual(self.run_scan(), first)
        self.node.scanblocks.assert_called_once_with('start', ['addr(dest)'], 7, 8)
        self.chain.update(bestblockhash='fork')
        self.node.getblockhash.side_effect = lambda height: 'fork'
        self.run_scan()
        self.assertEqual(self.node.scanblocks.call_args, call('start', ['addr(dest)'], 0, 8))

    def test_partial_and_interrupted_scans_never_become_complete_history(self):
        self.chain.update(pruned=True, pruneheight=3)
        self.assertEqual([r['txid'] for r in self.run_scan()], ['pending', 'second'])
        self.assertIn('Partial', self.updates[-1]['status'])
        self.node.scanblocks.side_effect = lambda *a: {'completed': False}
        with self.assertRaisesRegex(address_search.SearchError, 'Incomplete'):
            self.run_scan()
        self.assertFalse(self.cache)

    def test_stale_results_cannot_overwrite_a_new_or_cancelled_search(self):
        state = dict(mode='home', search_queue=Queue())
        tx_search.start(state, 'addr1')
        tx_search.start(state, 'addr2')
        tx_search.receive(state, dict(address_result=1, rows=[{'txid': 'old'}], finished=True))
        self.assertTrue(state['address_search']['running'])
        tx_search.cancel(state)
        tx_search.receive(state, dict(address_result=2, rows=[{'txid': 'late'}]))
        self.assertEqual(state['address_search']['rows'], [])

    def test_wallet_preview_is_reconciled_without_duplicates_or_losing_selection(self):
        state = dict(mode='wallet', search_queue=Queue())
        entry = dict(activity=[dict(txid='gone', height=None, confirmations=0, net=1),
                               dict(txid='known', height=4, confirmations=1, net=2)])
        tx_search.start(state, 'addr', wallet_entry=entry)
        search = state['address_search']
        search['cursor'] = 1
        tx_search.receive(state, dict(address_result=1, rows=[dict(txid='new', height=None, net=1)]))
        tx_search.receive(state, dict(address_result=1, rows=[
            dict(txid='known', height=4, net=-2), dict(txid='older', height=1, net=4)]))
        tx_search.receive(state, dict(address_result=1, complete=True, finished=True))
        self.assertEqual([r['txid'] for r in search['rows']], ['new', 'known', 'older'])
        self.assertEqual(search['rows'][search['cursor']]['net'], -2)
        self.assertEqual(entry['activity'][1]['net'], 2)
        tx_search.start(state, 'addr', refresh=True)
        search = state['address_search']
        self.assertIs(search['wallet_entry'], entry)
        tx_search.receive(state, dict(address_result=2, error=True, finished=True, status='No index'))
        self.assertIn('Wallet results', search['status'])
        self.assertEqual(len(search['rows']), 2)


if __name__ == '__main__':
    unittest.main()
