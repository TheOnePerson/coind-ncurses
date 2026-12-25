from collections import OrderedDict
from decimal import Decimal
from queue import Queue
import unittest
from unittest.mock import Mock, call, patch

import address_search
import diagnostics
import global_mod as g
import hotkey
import interface
import process
import rpc
import tx_search
from anycoinrpc.authproxy import JSONRPCException


ADDRESS = 'bitcoincash:qpm2qsznhks23z7629mms6s4cwef74vcwvy22gdx6a'
SCRIPT = '76a91476a04053bda0a88bda5177b86a15c3b29f55987388ac'


class CashAddressTests(unittest.TestCase):
    def setUp(self):
        coin = patch.multiple(g, coinmode='BCH', coin_unit='BCH', rpc_deamon='bitcoind',
                              x=79, y=11, testnet=False)
        coin.start()
        self.addCleanup(coin.stop)
        self.node = Mock()
        self.node.validateaddress.return_value = dict(isvalid=True, address=ADDRESS, scriptPubKey=SCRIPT)
        self.node.getbestblockhash.return_value = 'tip'
        self.node.getblockhash.side_effect = lambda height: 'block%d' % height
        self.node.scantxoutset.return_value = dict(success=True, bestblock='tip', unspents=[
            dict(txid='known', vout=1, amount=0.1, height=2, blockhash='block2'),
            dict(txid='known', vout=2, amount=0.2, height=2, blockhash='block2'),
            dict(txid='newer', vout=0, amount=Decimal('0.00000001'), height=5, blockhash='block5')])
        self.pool = {}
        self.node.getrawmempool.side_effect = lambda verbose: {
            txid: {'time': entry['time']} for txid, entry in self.pool.items()}
        self.node.batch_.side_effect = self.batch
        self.node.getrawtransaction.side_effect = self.fetch
        self.events = []
        self.cache = OrderedDict()

    def fetch(self, txid, verbosity):
        self.assertEqual(verbosity, 1)
        if self.pool[txid].get('gone'):
            raise JSONRPCException(dict(code=-5, message='No such mempool transaction'))
        return self.pool[txid]

    def batch(self, calls):
        if calls[0][0] == 'getblockheader':
            return [dict(hash=h, time=int(h[-1]) * 100) for method, h in reversed(calls)]
        return [self.fetch(txid, verbosity) for method, txid, verbosity in reversed(calls)]

    def add_tx(self, txid, inputs, outputs, when):
        self.pool[txid] = dict(txid=txid, time=when,
            vin=[dict(txid=prev, vout=n) for prev, n in inputs],
            vout=[dict(n=n, value=value, scriptPubKey=dict(hex=script))
                  for n, (script, value) in enumerate(outputs)])

    def scan(self, cancel=None):
        self.events.clear()
        address_search.scan(self.node, ADDRESS, lambda **e: self.events.append(e),
                            cancel or Mock(), self.cache)
        return [row for event in self.events for row in event.get('rows', [])]

    @patch.object(address_search, 'BLOCKS_PER_BATCH', 1)
    def test_child_before_parent_confirmed_spend_and_change_without_txindex(self):
        self.add_tx('child', [('parent', 1)], [(SCRIPT, 0.02)], 600)
        self.add_tx('parent', [('known', 1)], [('other', 0.01), (SCRIPT, 0.07)], 580)
        self.add_tx('unrelated', [('known', 0)], [('other', 0.3)], 590)
        self.add_tx('receive', [('another', 1)], [(SCRIPT, 0.2), (SCRIPT, 0.1)], 610)
        self.add_tx('send', [('known', 2)], [('other', 0.19)], 615)
        rows = self.scan()
        self.assertEqual({row['txid']: row['net'] for row in rows}, {
            'child': Decimal('-0.05'), 'parent': Decimal('-0.03'), 'receive': Decimal('0.3'),
            'known': Decimal('0.3'), 'newer': Decimal('0.00000001'), 'send': Decimal('-0.2')})
        self.assertEqual([r['txid'] for r in rows],
                         ['send', 'receive', 'child', 'parent', 'newer', 'known'])
        self.assertIn('0.30000001 BCH', self.events[-1]['status'])
        self.assertIn('+0.02000000 BCH', self.events[-1]['status'])
        self.assertFalse(self.events[-1]['complete'])
        self.node.scantxoutset.assert_called_once_with('start', ['raw(%s)' % SCRIPT])
        self.node.getblockhash.assert_not_called()
        self.node.getindexinfo.assert_not_called()
        self.node.scanblocks.assert_not_called()
        self.node.getdescriptoractivity.assert_not_called()
        self.node.importaddress.assert_not_called()
        self.node.getrawtransaction.assert_not_called()

    def test_older_bchn_resolves_one_hash_per_height_and_refreshes_mempool(self):
        scan = self.node.scantxoutset.return_value
        del scan['bestblock']
        for output in scan['unspents']:
            del output['blockhash']
        rows = self.scan()
        self.assertEqual(self.node.getblockhash.call_args_list, [call(2), call(5)])
        self.assertEqual([(r['blockhash'], r['time']) for r in rows], [('block5', 500), ('block2', 200)])
        self.add_tx('child', [('known', 1)], [], 700)
        self.assertIn('child', [r['txid'] for r in self.scan()])
        self.assertEqual(self.node.scantxoutset.call_count, 1)
        self.assertEqual(self.node.getrawmempool.call_count, 2)
        self.node.getbestblockhash.return_value = 'next'
        self.scan()
        self.assertEqual(self.node.scantxoutset.call_count, 2)

    def test_changed_mempool_does_not_discard_other_hits(self):
        self.add_tx('gone', [], [], 610)
        self.pool['gone']['gone'] = True
        self.add_tx('seen', [('known', 1)], [], 600)
        rows = self.scan()
        self.assertEqual({r['txid'] for r in rows}, {'known', 'newer', 'seen'})
        self.assertIn('Mempool changed', self.events[-1]['status'])
        self.cache.clear()
        self.node.getbestblockhash.side_effect = ['tip', 'newtip']
        self.scan()
        self.assertIn('Chain changed', self.events[-1]['status'])
        self.assertFalse(self.cache)

    def test_only_mempool_hits_and_selection_after_refresh(self):
        state = dict(mode='home', search_queue=Queue())
        self.node.scantxoutset.return_value['unspents'] = []
        for i, txid in enumerate(('first', 'second')):
            self.add_tx(txid, [], [(SCRIPT, 0.1)], 700 + i)
            tx_search.start(state, ADDRESS, refresh=bool(i))
            self.scan()
            for event in self.events:
                tx_search.receive(state, dict(address_result=i + 1, **event))
            search = state['address_search']
            self.assertEqual(search['rows'][search['cursor']]['txid'], 'first')
            self.assertEqual(search['rows'][0]['txid'], txid)
        self.node.scantxoutset.assert_called_once()
        self.assertEqual(self.node.getrawmempool.call_args_list, [call(True), call(True)])

    def test_worker_keeps_unspent_rows_when_mempool_rpc_fails(self):
        requests, events = Queue(), Queue()
        requests.put(dict(id=9, address=ADDRESS))
        self.node.getrawmempool.side_effect = JSONRPCException(dict(code=-32601, message='unavailable'))
        self.node.close.side_effect = lambda: requests.put(None)
        with patch.object(rpc, 'init', return_value=self.node), patch.object(g, 'init_coinmode'):
            address_search.loop(events, requests, {}, 'BCH')
        updates = []
        while not events.empty():
            updates.append(events.get_nowait())
        self.assertTrue(all(event['address_result'] == 9 for event in updates))
        self.assertEqual([r['txid'] for e in updates for r in e.get('rows', [])], ['newer', 'known'])
        self.assertTrue(updates[-1]['finished'] and updates[-1]['error'])
        self.assertIn('Mempool RPC error', updates[-1]['status'])

    def test_invalid_address_cancelled_or_incomplete_scan(self):
        self.node.validateaddress.return_value = dict(isvalid=False)
        with self.assertRaisesRegex(address_search.SearchError, 'Invalid Bitcoin Cash'):
            self.scan()
        self.node.scantxoutset.assert_not_called()
        self.node.validateaddress.return_value = dict(isvalid=True, scriptPubKey=SCRIPT)
        with self.assertRaises(address_search.Cancelled):
            self.scan(Mock(side_effect=[None, address_search.Cancelled()]))
        self.node.scantxoutset.return_value = dict(success=False)
        with self.assertRaisesRegex(address_search.SearchError, 'incomplete'):
            self.scan()
        self.assertFalse(self.cache)
        self.node.getrawmempool.assert_not_called()

    def test_wallet_keeps_spent_history_and_full_net_of_partly_spent_payment(self):
        state = dict(mode='wallet', search_queue=Queue())
        entry = dict(activity=[dict(txid='known', net=1, height=None, confirmations=8),
                               dict(txid='spent', net=-1, height=3, confirmations=7)])
        tx_search.start(state, ADDRESS, wallet_entry=entry)
        self.add_tx('incoming', [], [(SCRIPT, 1)], 610)
        self.scan()
        for event in self.events:
            tx_search.receive(state, dict(address_result=1, **event))
        rows = state['address_search']['rows']
        self.assertEqual([r['txid'] for r in rows], ['incoming', 'newer', 'spent', 'known'])
        self.assertEqual(rows[-1]['net'], 1)
        self.assertEqual(rows[-1]['blockhash'], 'block2')
        self.assertIsNone(entry['activity'][0]['height'])

    @patch('curses.color_pair', return_value=0)
    @patch('curses.newwin')
    @patch('getstr.getstr')
    def test_tx_input_and_open_confirmed_transaction_without_txindex(self, prompt, newwin, colors):
        screen, requests, events = Mock(), Queue(), Queue()
        newwin.return_value.getmaxyx.return_value = (10, 79)
        state = dict(interface.init_state(), mode='tx', x=79, y=11, search_queue=Queue())
        def press(key):
            screen.getch.return_value = ord(key)
            hotkey.check(state, screen, requests)
        for address in (ADDRESS, ADDRESS.split(':')[1], ADDRESS.replace('bitcoincash', 'bchtest'),
                        '1BpEi6DfDAUFd7GtittLSdBeYJvcoaVggu'):
            prompt.return_value = address
            press('G')
            self.assertIn('Bitcoin Cash', prompt.call_args.kwargs['prompt'])
            request = state['search_queue'].get_nowait()
            self.assertEqual(request['address'], address)
        self.scan()
        for event in self.events:
            tx_search.receive(state, dict(address_result=request['id'], **event))
        press('\n')
        node = Mock()
        node.getrawtransaction.return_value = dict(txid='newer', size=99, vin=[dict(coinbase='00')], vout=[])
        rpc.handle_request(node, events, requests.get_nowait(), 0, 5)
        node.getrawtransaction.assert_called_once_with('newer', 1, 'block5')
        process.queue(state, screen, events, requests)
        self.assertEqual(state['txid_history'], [dict(txid='newer', blockhash='block5')])
        press('\x1b')
        self.assertTrue(tx_search.visible(state))
        prompt.return_value = 'F' * 64
        press('G')
        self.assertEqual(requests.get_nowait(), dict(txid='f' * 64))


class ClientNameTests(unittest.TestCase):
    def test_status_uses_agent_name_and_version_without_comments(self):
        with patch.multiple(g, rpc_deamon='bitcoind', coinmode='BCH'):
            state = dict(online=True, mode='debug', diagnostics={})
            process.getnetworkinfo({'getnetworkinfo': dict(version=29000000,
                subversion='/Bitcoin Cash Node:29.0.0(EB32.0)/')}, state, None, None)
            for agent, expected in [(None, 'Bitcoin Cash Node v29.0.0'),
                                    ('/Bitcoin Cash Node:29.2.0/', 'Bitcoin Cash Node v29.2.0'),
                                    ('/Satoshi:32.1.0/', 'Bitcoin Core v32.1.0'),
                                    ('/Satoshi:29.4.1/Knots:20260508/', 'Bitcoin Knots v29.4.1')]:
                state['diagnostics']['getnetworkinfo'] = dict(subversion=agent)
                line = next(diagnostics.status_rows(state))[0]
                self.assertIn(expected, line)
                self.assertNotIn('EB32.0', line)
            self.assertEqual(g.rpc_deamon, 'bitcoind')
