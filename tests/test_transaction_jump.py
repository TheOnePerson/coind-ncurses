import curses
import unittest
from decimal import Decimal
from queue import Queue
from unittest.mock import ANY, Mock, patch

import block
import global_mod as g
import hotkey
import interface
import process
import rpc
import tx_search
from anycoinrpc.authproxy import JSONRPCException


class TransactionJumpTests(unittest.TestCase):
    def setUp(self):
        self.screen = Mock()
        self.out = Queue()
        self.windows = {}
        self.state = dict(interface.init_state(), x=79, y=11, testnet=False)
        self.ids = ['%064x' % i for i in range(2500)]
        self.state['blocks'].update(browse_height=42, loaded=1)
        self.state['blocks']['42'] = dict(tx=self.ids, hash='block42', size=500000,
                                          merkleroot='root', difficulty=10, version=1, time=10)
        self.state['mempool'] = dict(transactions=self.ids, num_transactions=len(self.ids),
                                     cursor=0, offset=0)
        for context in (patch.multiple(g, x=79, y=11, testnet=False, rpc_deamon='bitcoind', coin_unit='BTC'),
                        patch.object(g, 'viewport_height', None, create=True),
                        patch('curses.newwin', side_effect=self.new_window),
                        patch('curses.curs_set', return_value=0),
                        patch('curses.color_pair', return_value=0)):
            context.start()
            self.addCleanup(context.stop)

    def new_window(self, height, width, y, x):
        win = Mock()
        win.getmaxyx.return_value = (height, width)
        win.getch.side_effect = self.keys
        self.windows[y] = win
        return win

    def press(self, key, text=''):
        self.screen.getch.return_value = ord(key) if isinstance(key, str) else key
        self.keys = iter(list(map(ord, text)) + [-1])
        hotkey.check(self.state, self.screen, self.out)

    def assert_selected(self, number):
        is_block = self.state['mode'] == 'block'
        listing = self.state['blocks' if is_block else 'mempool']
        self.assertEqual(listing['cursor'], number - 1)
        y = number - listing['offset']
        top = 5 if is_block else 1
        self.assertIn(y, range(1, self.state['y'] - top - 1))
        rows = self.windows[top]
        rows.addstr.assert_any_call(y, 1, '>', ANY)
        self.assertTrue(any(c.args[:2] == (y, 3) and c.args[2].endswith(self.ids[number - 1])
                            for c in rows.addstr.call_args_list))

    def test_jump_selects_row_and_enter_opens_matching_transaction(self):
        for mode in ('block', 'mempool'):
            with self.subTest(mode=mode):
                self.state['mode'] = mode
                self.press('g', '1,234\n')
                self.assertEqual(self.state['mode'], mode)
                self.assert_selected(1234)
                self.assertTrue(self.out.empty())
                self.press('\n')
                request = {'txid': self.ids[1233]}
                if mode == 'block':
                    request['blockhash'] = 'block42'
                self.assertEqual(self.out.get_nowait(), request)

    def test_first_last_and_arrow_navigation_after_jump(self):
        for mode in ('block', 'mempool'):
            with self.subTest(mode=mode):
                self.state['mode'] = mode
                self.press('g', '2500\n')
                self.assert_selected(2500)
                self.press(curses.KEY_UP)
                self.assert_selected(2499)
                self.press('g', '1\n')
                self.assert_selected(1)
                self.press(curses.KEY_DOWN)
                self.assert_selected(2)

    def test_paging_after_a_jump_keeps_rows_visible_in_both_directions(self):
        for mode in ('block', 'mempool'):
            with self.subTest(mode=mode):
                self.state['mode'] = mode
                listing = self.state['blocks' if mode == 'block' else 'mempool']
                self.press('g', '1234\n')
                self.press(curses.KEY_NPAGE)
                self.assertGreater(listing['cursor'], 1233)
                self.assert_selected(listing['cursor'] + 1)
                self.press(curses.KEY_PPAGE)
                self.assert_selected(1234)
                # The last page should not skip transactions near the end.
                self.press('g', '2493\n')
                previous = listing['offset']
                self.press(curses.KEY_NPAGE)
                self.assertLessEqual(listing['offset'] - previous, g.viewport_height - 1)
                self.assert_selected(listing['cursor'] + 1)

    def test_cancel_or_invalid_number_preserves_selection(self):
        for mode in ('block', 'mempool'):
            self.state['mode'] = mode
            listing = self.state['blocks' if mode == 'block' else 'mempool']
            listing.update(cursor=101, offset=100)
            for entry in ('0\n', '2501\n', '-7\n', '2,5\n', 'abc\n', '\n', '12\x1b'):
                with self.subTest(mode=mode, entry=entry):
                    self.press('g', entry)
                    self.assertEqual((listing['cursor'], listing['offset']), (101, 100))
                    self.assertEqual(self.state['mode'], mode)
                    self.assertTrue(self.out.empty())
                    if entry not in ('\n', '12\x1b'):
                        self.assertIn('2,500', self.state['rpc_error'])

    @patch('block.draw_input_window')
    def test_shift_g_and_g_without_a_block_keep_block_search(self, search):
        self.state['mode'] = 'block'
        self.press('G')
        search.assert_called_once_with(self.state, self.screen, self.out)
        self.state['mode'] = 'block'
        del self.state['blocks']['42']
        self.press('g')
        self.assertEqual(search.call_count, 2)

    @patch.object(block, 'draw_window')
    def test_block_search_cancels_or_resets_position_in_a_different_cached_block(self, draw):
        self.state.update(mode='block', mininginfo={'blocks': 42})
        blocks = self.state['blocks']
        blocks['41'] = {'tx': self.ids[:1]}
        self.press('g', '2345\n')
        self.press('G', '\x1b')
        self.assertEqual((self.state['mode'], blocks['browse_height'], blocks['cursor']),
                         ('block', 42, 2344))
        self.press('G', '41\n')
        self.assertEqual((blocks['browse_height'], blocks['cursor'], blocks['offset']), (41, 0, 0))
        self.assertTrue(self.out.empty())

    def test_missing_and_empty_mempool_do_not_prompt(self):
        self.state['mode'] = 'mempool'
        del self.state['mempool']
        self.press('g')
        self.state['mempool'] = dict(transactions=[], num_transactions=0)
        self.press('G')
        self.assertTrue(self.out.empty())
        self.assertFalse(self.windows)

    def test_home_and_end_select_extremes_without_changing_blocks(self):
        for mode in ('block', 'mempool'):
            with self.subTest(mode=mode):
                self.state['mode'] = mode
                self.press(curses.KEY_END)
                self.assert_selected(len(self.ids))
                self.press(curses.KEY_HOME)
                self.assert_selected(1)
                self.assertEqual(self.state['blocks']['browse_height'], 42)
                self.assertTrue(self.out.empty())
        self.state.update(mode='block', mininginfo={'blocks': 5000})
        self.press('K')
        self.assertEqual(self.out.get_nowait(), {'getblockhash': 1042})
        self.state['blocks']['loaded'] = 1
        self.press('J')
        self.assertEqual(self.state['blocks']['browse_height'], 42)

    def test_wallet_home_end_in_normal_verbose_and_address_lists(self):
        self.state['mode'] = 'wallet'
        for verbose in (0, 1):
            lines = ['row%d' % i for i in range(10 * (4 + verbose))]
            data = dict(mode='tx', verbose=verbose, transactions=self.ids[:10], view_string=lines,
                        view_colorpair=[0] * len(lines), cursor=0, offset=0)
            self.state['wallet'] = data
            self.press(curses.KEY_END)
            self.assertEqual((data['cursor'], data['offset']), (9, len(lines) - 5))
            self.windows[4].addstr.assert_any_call(5, 1, lines[-1], ANY)
            self.press(curses.KEY_HOME)
            self.assertEqual((data['cursor'], data['offset']), (0, 0))
            self.windows[4].addstr.assert_any_call(1, 1, lines[0], ANY)
        data.update(mode='addresses', addresses_view_string=lines[:40], addresses_view_colorpair=[0] * 40)
        self.press(curses.KEY_END)
        self.assertEqual(data['offset'], 35)
        self.windows[4].addstr.assert_any_call(5, 1, lines[39], ANY)
        self.press(curses.KEY_HOME)
        self.assertEqual(data['offset'], 0)
        data.update(addresses_view_string=[])
        self.press(curses.KEY_END)
        self.assertEqual(data['offset'], 0)

    def search(self):
        self.state.update(mode='tx', search_queue=Queue())
        self.press('g', 'bc1q' + 'a' * 38 + '\n')
        request = self.state['search_queue'].get_nowait()
        self.assertEqual(request['address'], 'bc1q' + 'a' * 38)
        rows = [dict(txid=txid, height=42, blockhash='block42', time=10, net=Decimal('-1.25'))
                for txid in self.ids[:50]]
        tx_search.receive(self.state, dict(address_result=request['id'], rows=rows,
                                           status='Complete', finished=True))
        return self.state['address_search']

    def answer(self, ok=True):
        request = self.out.get_nowait()
        events = Queue()
        node = Mock()
        if ok:
            prevout = {'value': 1, 'scriptPubKey': {'address': 'test'}}
            node.getrawtransaction.return_value = dict(txid=request['txid'], size=125, vout=[],
                                                        vin=[dict(txid='prev', vout=0, prevout=prevout)])
        else:
            node.getrawtransaction.side_effect = JSONRPCException({'code': -5, 'message': 'not found'})
        rpc.handle_request(node, events, request, 320100, 42)
        process.queue(self.state, self.screen, events, self.out)
        return request

    def test_txid_and_address_navigation_and_success_only_history(self):
        search = self.search()
        self.press(curses.KEY_END)
        self.assertEqual(search['cursor'], 49)
        self.press(curses.KEY_HOME)
        self.assertEqual(search['cursor'], 0)
        self.press('g', '37\n')
        position = (search['cursor'], search['offset'])
        self.assertEqual(position[0], 36)
        self.press('\n')
        self.assertNotIn('txid_history', self.state)
        request = self.answer()
        self.assertEqual(request['blockhash'], 'block42')
        self.assertEqual(self.state['tx']['txid'], self.ids[36])
        self.assertFalse(tx_search.visible(self.state))
        self.press(27)
        self.assertTrue(tx_search.visible(self.state))
        self.assertEqual(position, (search['cursor'], search['offset']))
        self.press(curses.KEY_DOWN)
        self.press('\n')
        self.answer()
        history = self.state['txid_history']
        self.assertEqual([x['txid'] for x in history], self.ids[36:38])
        self.press('j')
        self.answer(ok=False)
        self.assertEqual(len(history), 2)
        self.assertEqual(self.state['tx']['txid'], self.ids[37])
        self.press('j')
        self.assertEqual(self.answer()['txid'], self.ids[36])
        self.assertEqual(len(history), 1)
        self.press('v')
        self.answer()
        self.assertEqual(len(history), 1)
        self.press('g', 'B' * 64 + '\n')
        self.assertEqual(self.answer()['txid'], 'b' * 64)
        self.assertEqual(len(history), 2)
        self.press('g', '\x1b')
        self.assertEqual(self.state['mode'], 'tx')
        self.assertTrue(self.out.empty())

    def test_refresh_restores_selected_id_and_esc_ignores_late_events(self):
        previous = self.search()
        self.press('g', '35\n')
        self.press('r')
        request = self.state['search_queue'].get_nowait()
        rows = previous['rows'][4:]
        tx_search.receive(self.state, dict(address_result=request['id'], rows=rows))
        current = self.state['address_search']
        self.assertEqual(rows[current['cursor']]['txid'], self.ids[34])
        self.press('\n')
        self.press(27)
        self.answer()
        self.assertNotIn('txid_history', self.state)
        self.assertTrue(tx_search.visible(self.state))
        self.press(27)
        self.assertFalse(current['running'])
        self.assertEqual(self.state['search_queue'].get_nowait(), {'cancel': request['id']})
        self.press('G', 'bc1q' + 'b' * 38 + '\n')
        self.assertNotEqual(self.state['address_search']['id'], request['id'])


if __name__ == '__main__':
    unittest.main()
