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
        self.keys = iter(())
        self.state = dict(interface.init_state(), x=79, y=11, testnet=False)
        self.screen.getmaxyx.return_value = (11, 79)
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
                    request['blockheight'] = 42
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
            self.windows[4].addstr.assert_any_call(5, 3, lines[-1], ANY)
            self.press(curses.KEY_HOME)
            self.assertEqual((data['cursor'], data['offset']), (0, 0))
            self.windows[4].addstr.assert_any_call(1, 3, lines[0], ANY)
        data.update(mode='addresses', addresses_view_string=lines[:40], addresses_view_colorpair=[0] * 40)
        self.press(curses.KEY_END)
        self.assertEqual(data['offset'], 35)
        self.windows[4].addstr.assert_any_call(5, 3, lines[39], ANY)
        self.press(curses.KEY_HOME)
        self.assertEqual(data['offset'], 0)
        data.update(addresses_view_string=[])
        self.press(curses.KEY_END)
        self.assertEqual(data['offset'], 0)

    def assert_wallet_arrows(self, above, below):
        calls = [c.args for c in self.windows[4].addstr.call_args_list]
        self.assertEqual((1, 1, '^') in calls, above)
        self.assertEqual((self.state['y'] - 6, 1, 'v') in calls, below)

    def test_self_transfer_opens_original_tx_and_narrow_header_preserves_balance(self):
        self.state.update(mode='wallet', balance=Decimal('2'), unconfirmedbalance=Decimal('0.01'))
        self.screen.getmaxyx.return_value = (g.y, g.x)
        entry = dict(txid=self.ids[1], time=1, category='receive', amount=2,
                     confirmations=1, address='own', vout=1, blockhash='block42')
        rows = [entry, dict(entry, category='send', amount=-2, fee=Decimal('-0.00001'))]
        process.listsinceblock({'listsinceblock': {'transactions': rows}}, self.state, self.screen, self.out)
        header = [c.args for c in self.screen.addstr.call_args_list if c.args[0] == 0]
        balance, hint = header
        self.assertIn('(+0.01000000 unconf)', balance[2])
        self.assertLess(balance[1] + len(balance[2]), hint[1])
        self.assertIn('W:', hint[2])
        self.assert_wallet_arrows(False, False)
        self.press(curses.KEY_NPAGE)
        self.press('\n')
        self.assertEqual(self.out.get_nowait(), {'txid': entry['txid'], 'blockhash': 'block42'})

    def test_wallet_paging_moves_complete_transactions_and_keeps_selection(self):
        self.state.update(mode='wallet', y=24)
        g.y = 24
        self.screen.getmaxyx.return_value = (g.y, g.x)
        rows = [dict(txid=txid, time=i, category='receive', amount=1,
                     confirmations=100 - i, blockhash='block' + str(i))
                for i, txid in enumerate(self.ids[:19])]
        process.listsinceblock({'listsinceblock': {'transactions': rows}}, self.state, self.screen, self.out)
        data = self.state['wallet']
        self.assert_wallet_arrows(False, True)
        self.press(curses.KEY_NPAGE)
        self.assertEqual((data['cursor'], data['offset']), (4, 16))
        self.windows[4].addstr.assert_any_call(2, 1, '>', ANY)
        self.assert_wallet_arrows(True, True)
        self.press(curses.KEY_PPAGE)
        self.assertEqual((data['cursor'], data['offset']), (0, 0))
        self.press(curses.KEY_NPAGE)
        self.press('v')
        self.assertTrue(self.out.empty())
        self.assertFalse(any('wrk...' in call.args[2] for call in self.windows[g.y - 1].addstr.call_args_list))
        self.assertEqual((data['verbose'], data['cursor'], data['offset']), (1, 4, 20))
        self.press(curses.KEY_NPAGE)
        self.assertEqual((data['cursor'], data['offset']), (7, 35))
        self.assert_wallet_arrows(True, True)
        for _ in range(5):
            self.press(curses.KEY_NPAGE)
        self.assertEqual((data['cursor'], data['offset']), (18, 77))
        self.assert_wallet_arrows(True, False)
        self.press(curses.KEY_PPAGE)
        self.assertEqual(data['cursor'], 15)
        self.press('\n')
        self.assertEqual(self.out.get_nowait(), {'txid': self.ids[3], 'blockhash': 'block3'})

    def test_wallet_verbose_is_local_and_does_not_change_addresses_or_offline_indicator(self):
        self.state.update(mode='wallet', online=True)
        entries = [dict(txid=txid, time=i, category='receive', amount=1,
                        confirmations=10-i, blockheight=40+i, vout=i) for i, txid in enumerate(self.ids[:3])]
        process.listsinceblock({'listsinceblock': dict(transactions=entries)}, self.state, self.screen, self.out)
        data = self.state['wallet']
        self.press(curses.KEY_END)
        self.press('V')
        self.assertEqual((data['cursor'], data['verbose']), (2, 1))
        self.windows[4].addstr.assert_any_call(4, 3, '        Block 40  Output 0', ANY)
        self.press('v')
        self.assertEqual((data['cursor'], data['verbose']), (2, 0))
        self.state.update(online=False, updated=100)
        self.press('V')
        self.assertEqual((data['cursor'], data['verbose']), (2, 1))
        self.assertTrue(any('offline' in c.args[2] for c in self.windows[g.y - 1].addstr.call_args_list))
        data['mode'] = 'addresses'
        self.press('v')
        self.assertEqual(data['verbose'], 1)
        self.assertTrue(self.out.empty())

    def test_wallet_paging_addresses_and_empty_views_at_minimum_size(self):
        self.state['mode'] = 'wallet'
        data = dict(mode='addresses', addresses_view_string=['row'] * 20,
                    addresses_view_colorpair=[0] * 20, cursor=0, offset=0)
        self.state['wallet'] = data
        self.press(curses.KEY_NPAGE)
        self.assertEqual((data['cursor'], data['offset']), (1, 4))
        self.assert_wallet_arrows(True, True)
        self.press(curses.KEY_UP)
        self.assertEqual((data['cursor'], data['offset']), (0, 0))
        self.press(curses.KEY_PPAGE)
        self.assertEqual(data['offset'], 0)
        self.assert_wallet_arrows(False, True)
        for _ in range(5):
            self.press(curses.KEY_NPAGE)
        self.assertEqual(data['offset'], 15)
        self.assert_wallet_arrows(True, False)
        data.update(mode='tx', transactions=[], cursor=0, offset=0)
        self.press(curses.KEY_NPAGE)
        self.press(curses.KEY_PPAGE)
        self.assertEqual((data['cursor'], data['offset']), (0, 0))

    def test_escape_from_block_and_mempool_ignores_an_unrelated_search(self):
        self.search()
        for mode in ('block', 'mempool'):
            with self.subTest(mode=mode):
                self.state['mode'] = mode
                self.press('g', '1250\n')
                listing = self.state['blocks' if mode == 'block' else 'mempool']
                position = listing['cursor'], listing['offset']
                self.press('\n')
                self.answer()
                self.press('\n')  # Follow a previous output.
                self.answer()
                self.press(27)
                self.assertEqual(self.state['mode'], mode)
                self.assertEqual(position, (listing['cursor'], listing['offset']))
                self.assert_selected(1250)
                self.assertTrue(self.out.empty())

    def test_paging_detail_panes_keeps_every_row_readable_and_opens_selected_input(self):
        self.state.update(mode='tx', x=79, y=11)
        result = dict(txid='original', size=1000,
                      vin=[dict(txid=txid, vout=i) for i, txid in enumerate(self.ids[:9])],
                      vout=[dict(n=i, value=1, scriptPubKey=dict(address='bc1p' + 'x' * 58))
                            for i in range(7)])
        process.txid(result, self.state, self.screen, self.out)
        detail = self.state['tx']
        self.press(curses.KEY_NPAGE)
        self.assertEqual((detail['cursor'], detail['offset']), (2, 2))
        win = self.windows[3]
        win.addstr.assert_any_call(1, 1, '^')
        win.addstr.assert_any_call(2, 1, 'v')
        win.addstr.assert_any_call(1, 3, self.ids[2] + ':002')
        win.addstr.assert_any_call(2, 3, self.ids[3] + ':003')
        self.press(curses.KEY_PPAGE)
        self.assertEqual((detail['cursor'], detail['offset']), (0, 0))
        for _ in range(6):
            self.press(curses.KEY_NPAGE)
        self.assertEqual((detail['cursor'], detail['offset']), (8, 7))
        self.press('\t')
        self.assertEqual(detail['mode'], 'outputs')
        self.assertGreater(len(detail['vout_string']), len(result['vout']))
        self.press(curses.KEY_NPAGE)
        self.assertEqual(detail['out_offset'], 2)
        self.windows[6].addstr.assert_any_call(1, 3, detail['vout_string'][2], ANY)
        self.windows[6].addstr.assert_any_call(2, 3, detail['vout_string'][3], ANY)
        self.press('\n')
        self.assertTrue(self.out.empty())
        self.press(curses.KEY_PPAGE)
        self.assertEqual(detail['out_offset'], 0)
        for _ in range(10):
            self.press(curses.KEY_NPAGE)
        self.assertEqual(detail['out_offset'], len(detail['vout_string']) - 2)
        self.state.update(x=130, y=24)
        g.x, g.y = 130, 24
        process.resize({}, self.state, self.screen, self.out)
        self.assertEqual((detail['out_offset'], len(detail['vout_string'])), (0, 7))
        self.assertEqual(detail['cursor'], 8)
        self.press('\t')
        self.press('\n')
        self.assertEqual(self.out.get_nowait(), {'txid': self.ids[8]})

    def test_escape_before_reply_does_not_open_a_cancelled_transaction(self):
        self.state['mode'] = 'mempool'
        self.press('g', '236\n')
        self.press('\n')
        self.press(27)
        self.assert_selected(236)
        self.press(curses.KEY_DOWN)
        self.press('\n')
        self.answer()
        self.assertNotIn('tx', self.state)
        self.answer()
        self.assertEqual(self.state['tx']['txid'], self.ids[236])
        self.assertEqual(len(self.state['txid_history']), 1)

    def detail(self):
        self.state.update(mode='tx', spend_queue=Queue(), tx_origin='block')
        data = dict(txid='origin', blockhash='block42', size=500, confirmations=8,
                    vin=[dict(txid=tid, vout=i) for i, tid in enumerate(self.ids[:12])],
                    vout=[dict(n=i, value=1, scriptPubKey=dict(address='bc1p' + 'x' * 58, hex='aa'))
                          for i in range(10)])
        process.txid(data, self.state, self.screen, self.out)
        return data

    def test_active_input_and_output_hints_on_tab(self):
        self.detail()
        active = '(Up/Dn, PgUp/PgDn, Home/End, g: row, Enter: view)'
        inactive = '(Tab: switch to)'
        for inputs, outputs in ((active, inactive), (inactive, active)):
            for top, hint in ((3, inputs), (6, outputs)):
                header = self.windows[top].addstr
                header.assert_any_call(0, g.x - len(hint) - 1, hint, ANY)
                self.assertLess(1 + len(header.call_args_list[0].args[2]), g.x - len(hint) - 1)
            self.press('\t')

    def test_block_status_and_shortcuts_fit_after_resize_with_history_and_fee(self):
        data = self.detail()
        data.update(txid=self.ids[1], time=100, size=147360, blockhash='mined', blockheight=1234567,
                    confirmations=1000000, total_inputs=Decimal('12345678.00001'),
                    vout=[dict(n=0, value=12345678, scriptPubKey=dict(address='test'))])
        process.txid(data, self.state, self.screen, self.out)
        for width in range(79, 131):
            with self.subTest(width=width):
                self.state['x'] = g.x = width
                process.resize({}, self.state, self.screen, self.out)
                lines = [[], [], []]
                for write in self.windows[0].addstr.call_args_list:
                    row, col, text = write.args[:3]
                    lines[row].append((col, text))
                self.assertTrue(lines[2][0][1].endswith(' / 1,000,000 conf / Block 1,234,567'))
                self.assertIn('12345678.00000000 BTC + 0.00001000 BTC fee', lines[1][0][1])
                for line in lines[1:]:
                    if len(line) > 1:
                        (start, left), (right, hint) = line
                        self.assertLess(start + len(left), right)
                        self.assertEqual(right + len(hint), width - 1)
                        self.assertRegex(hint, r'^\([\w+/]+: \w+(, [\w+/]+: \w+)*\)$')
                if width == 130:
                    self.assertEqual(lines[1][1][1], '(J: back, Esc: block)')
                    self.assertEqual(lines[2][1][1],
                                     '(V: verbose, Shift+G: find, Shift+B: block)')
                else:
                    hints = ' '.join(text for line in lines[1:] for _, text in line[1:])
                    for hint in ('V: verbose', 'Shift+G: find', 'Shift+B: block', 'J', 'Esc'):
                        self.assertIn(hint, hints)

    def test_long_counts_leave_space_for_parenthesized_shortcuts_at_minimum_width(self):
        data = self.detail()
        data.update(txid=self.ids[1], time=100, blockheight=12345678, confirmations=22221000,
                    total_inputs=19000000, vout=[dict(n=0, value=10000000, scriptPubKey={})])
        process.txid(data, self.state, self.screen, self.out)
        header = self.windows[0]
        header.addstr.assert_any_call(2, 1, '22221000 conf / Block 12345678', ANY)
        hint = '(V: verbose, Shift+G: find, Shift+B: block)'
        header.addstr.assert_any_call(2, g.x - len(hint) - 1, hint, ANY)

    def test_shift_b_fetches_exact_block_and_selects_tx_then_reuses_cache(self):
        self.state.update(mode='tx', mininginfo={'blocks': 100})
        node, events = Mock(), Queue()
        node.getrawtransaction.return_value = dict(txid=self.ids[1233], size=123, confirmations=8,
                                                    blockhash='other', vin=[dict(coinbase='00')], vout=[])
        node.getblockheader.return_value = {'height': 42}
        node.getblock.return_value = dict(self.state['blocks']['42'], hash='other', height=42)
        self.press('G', self.ids[1233] + '\n')
        rpc.handle_request(node, events, self.out.get_nowait(), 320100, 100)
        process.queue(self.state, self.screen, events, self.out)
        node.getblockheader.assert_called_once_with('other')
        self.assertEqual(self.state['tx']['blockheight'], 42)
        self.press('B')
        self.assertEqual(self.state['mode'], 'block')
        self.press('\n')  # The old block is not selectable while the new one loads.
        rpc.handle_request(node, events, self.out.get_nowait(), 320100, 100)
        process.queue(self.state, self.screen, events, self.out)
        node.getblock.assert_called_once_with('other')
        node.getblockhash.assert_not_called()
        self.assert_selected(1234)
        self.press(curses.KEY_HOME)
        self.press('t')
        self.press('b')
        self.assert_selected(1)
        self.press('t')
        self.press('B')
        self.assert_selected(1234)
        self.assertTrue(self.out.empty())

    def test_shift_b_keeps_marker_when_previous_block_finishes_loading(self):
        self.state['mode'] = 'tx'
        data = dict(txid=self.ids[-1], size=123, confirmations=8, blockhash='block42',
                    blockheight=42, vin=[], vout=[])
        process.txid(data, self.state, self.screen, self.out)
        self.state['blocks']['browse_height'] = 41
        self.press('b')
        previous = self.out.get_nowait()
        self.press('t')
        self.press('B')
        self.assert_selected(len(self.ids))

        node, events = Mock(), Queue()
        node.getblock.return_value = dict(self.state['blocks']['42'], hash='block41', height=41,
                                          tx=self.ids[:2])
        rpc.handle_request(node, events, previous, 320100, 49)
        process.queue(self.state, self.screen, events, self.out)
        self.assertEqual(self.state['blocks']['browse_height'], 42)
        self.assert_selected(len(self.ids))
        self.press('\n')
        self.assertEqual(self.out.get_nowait()['txid'], self.ids[-1])

    def test_latest_block_after_shift_b_selects_first_transaction(self):
        self.state.update(mode='tx', mininginfo={'blocks': 43})
        process.txid(dict(txid=self.ids[20], size=123, confirmations=2, blockhash='block42',
                          blockheight=42, vin=[], vout=[]), self.state, self.screen, self.out)
        self.press('B')
        self.assert_selected(21)
        self.press('L')
        node, events = Mock(), Queue()
        node.getblock.return_value = dict(self.state['blocks']['42'], hash='block43', height=43)
        rpc.handle_request(node, events, self.out.get_nowait(), 320100, 43)
        process.queue(self.state, self.screen, events, self.out)
        node.getblockhash.assert_called_once_with(43)
        self.assertEqual(self.state['blocks']['browse_height'], 43)
        self.assert_selected(1)

    def test_unconfirmed_transactions_stay_in_details_on_shift_b(self):
        self.state.update(mode='tx', tx_origin='mempool')
        data = dict(txid=self.ids[1], size=234, vin=[], vout=[])
        for fields, expected in (({}, 'unconfirmed / mempool'),
                                 (dict(confirmations=0, blockhash='block42'), '0 conf / mempool')):
            with self.subTest(fields=fields):
                process.txid(dict(data, **fields), self.state, self.screen, self.out)
                header = self.windows[0]
                header.addstr.assert_any_call(2, 1, expected, ANY)
                hint = '(V: verbose, Shift+G: find)'
                header.addstr.assert_any_call(2, g.x - len(hint) - 1, hint, ANY)
                self.assertFalse(any('Shift+B' in call.args[2] for call in header.addstr.call_args_list))
                self.press('B')
                self.assertEqual(self.state['mode'], 'tx')
                self.assertIn('No block', self.state['tx_notice'])
                self.assertTrue(self.out.empty())

    def test_select_outputs_by_row_and_keep_logical_selection_across_wraps(self):
        self.detail()
        d = self.state['tx']
        self.press(curses.KEY_END)
        self.assertEqual(d['cursor'], 11)
        self.press(curses.KEY_HOME)
        self.assertEqual(d['cursor'], 0)
        self.press('g', '6\n')
        self.assertEqual(d['cursor'], 5)
        self.windows[3].addstr.assert_any_call(2, 1, 'v')
        self.windows[3].addstr.assert_any_call(2, 2, '>', ANY)
        self.press('\t')
        self.press(curses.KEY_DOWN)
        self.assertEqual((d['out_cursor'], d['out_offset']), (1, 2))
        win = self.windows[6]
        win.addstr.assert_any_call(1, 1, '^')
        win.addstr.assert_any_call(1, 2, '>', ANY)
        win.addstr.assert_any_call(2, 1, 'v')
        self.press(curses.KEY_END)
        self.assertEqual(d['out_cursor'], 9)
        self.press(curses.KEY_HOME)
        self.assertEqual((d['out_cursor'], d['out_offset']), (0, 0))
        self.press('g', '7\n')
        self.assertEqual(d['out_cursor'], 6)
        self.press('g', '11\n')
        self.assertIn('Invalid row', self.state['rpc_error'])
        self.assertEqual(d['out_cursor'], 6)
        self.press('g', '\x1b')
        self.state.update(x=130, y=24)
        g.x, g.y = 130, 24
        process.resize({}, self.state, self.screen, self.out)
        self.assertEqual((d['cursor'], d['out_cursor']), (5, 6))
        self.press('\r')
        item = self.state['spend_queue'].get_nowait()
        self.assertEqual(item, dict(id=1, txid='origin', blockhash='block42', vout=6, script='aa'))
        self.assertTrue(self.out.empty())

    def test_follow_spend_and_history_restore_both_panes_and_origin(self):
        data = self.detail()
        self.press('g', '8\n')
        self.press('\t')
        self.press('g', '6\n')
        before = self.state['tx']
        self.press('\n')
        lookup = self.state['spend_queue'].get_nowait()
        self.assertEqual(lookup['vout'], 5)
        child = dict(txid='child', size=193, blockhash='block44', vout=[],
                     vin=[dict(txid='unrelated', vout=i) for i in range(5)] + [dict(txid='origin', vout=5)],
                     _navigation=dict(focus_input=5))
        events = Queue()
        events.put(dict(spend_result=lookup['id'], transaction=child))
        process.queue(self.state, self.screen, events, self.out)
        detail = self.state['tx']
        self.assertEqual((detail['txid'], detail['mode'], detail['cursor']), ('child', 'inputs', 5))
        self.assertEqual([r['txid'] for r in self.state['txid_history']], ['origin', 'child'])
        self.press('j')
        request = self.out.get_nowait()
        self.assertEqual(request['blockhash'], 'block42')
        process.txid(dict(data, _navigation=request), self.state, self.screen, self.out)
        for field in ('mode', 'cursor', 'offset', 'out_cursor', 'out_offset'):
            self.assertEqual(self.state['tx'][field], before[field])
        self.assertEqual(len(self.state['txid_history']), 1)
        self.assertEqual(self.state['tx']['outputs'][5]['spender'], dict(txid='child', blockhash='block44'))
        self.press(27)
        self.assertEqual(self.state['mode'], 'block')

    def test_paging_over_tall_script_shows_every_line_in_both_directions(self):
        data = self.detail()
        data['vout'] = [dict(n=i, value=1, scriptPubKey=dict(asm='a' * n))
                        for i, n in enumerate((5, 5, 5, 58, 140, 400, 40))]
        process.txid(data, self.state, self.screen, self.out)
        self.press('\t')
        detail = self.state['tx']
        for key in (curses.KEY_NPAGE, curses.KEY_PPAGE, curses.KEY_DOWN, curses.KEY_UP):
            with self.subTest(key=key):
                seen = set()
                count = len(detail['vout_string'])
                for _ in range(count + 1):
                    offset = detail['out_offset']
                    seen.update((offset, offset + 1))
                    self.press(key)
                self.assertEqual(seen, set(range(count)))
        self.press('g', '6\n')
        self.press(curses.KEY_NPAGE)
        self.press('\n')
        self.assertEqual(self.state['spend_queue'].get_nowait()['vout'], 5)

    def test_enter_on_input_focuses_correct_previous_output_and_verbose_preserves_it(self):
        data = self.detail()
        self.press('g', '8\n')
        self.press('\n')
        request = self.out.get_nowait()
        data = dict(data, txid=request['txid'], _navigation=request)
        process.txid(data, self.state, self.screen, self.out)
        self.assertEqual(self.state['tx']['mode'], 'outputs')
        self.assertEqual(self.state['tx']['out_cursor'], 7)
        self.press('v')
        verbose = self.out.get_nowait()
        process.txid(dict(data, verbose=True, _navigation=verbose), self.state, self.screen, self.out)
        self.assertEqual(self.state['tx']['out_cursor'], 7)
        self.assertEqual(len(self.state['txid_history']), 2)

    def test_cancel_spend_ignore_late_result_unspent_and_missing_block_preserve_history(self):
        self.detail()
        self.press('\t')
        self.press('\n')
        queue = self.state['spend_queue']
        request = queue.get_nowait()
        self.press('\n')
        self.assertTrue(queue.empty())
        process.spend_result(dict(spend_result=request['id'], status='Scanning blocks'), self.state,
                             self.screen, self.out)
        self.assertIn('Esc:stop', self.windows[10].addstr.call_args.args[2])
        self.press(27)
        self.assertEqual(queue.get_nowait(), dict(cancel=request['id']))
        self.assertEqual(self.state['mode'], 'tx')
        self.press(curses.KEY_DOWN)
        self.press('\n')
        process.spend_result(dict(spend_result=request['id'], transaction={'txid': 'late'}),
                             self.state, self.screen, self.out)
        process.spend_result(dict(spend_result=queue.get_nowait()['id'], transaction=None),
                             self.state, self.screen, self.out)
        self.assertIn('UTXO', self.state['tx_notice'])
        self.assertIs(self.state['tx']['outputs'][1]['spent'], False)
        self.press('\n')
        process.spend_result(dict(spend_result=queue.get_nowait()['id'], error='Block unavailable'),
                             self.state, self.screen, self.out)
        self.assertIn('Block unavailable', self.state['rpc_error'])
        self.assertEqual(self.state['tx']['out_cursor'], 1)
        self.assertEqual(self.state['txid_history'], [dict(txid='origin', blockhash='block42')])

    def test_escape_restores_wallet_transaction_without_reloading(self):
        self.state['mode'] = 'wallet'
        rows = [dict(txid=txid, time=i, category='receive', amount=1, confirmations=25 - i)
                for i, txid in enumerate(self.ids[:20])]
        process.listsinceblock({'listsinceblock': dict(transactions=rows, verbose=1)},
                               self.state, self.screen, self.out)
        self.press(curses.KEY_END)
        self.press(curses.KEY_PPAGE)
        data = self.state['wallet']
        position = data['cursor'], data['offset']
        self.press('\n')
        self.answer()
        self.press(27)
        self.assertEqual((self.state['mode'], data['mode']), ('wallet', 'tx'))
        self.assertEqual(position, (data['cursor'], data['offset']))
        self.assertTrue(self.out.empty())

    def wallet_addresses(self):
        self.state.update(mode='wallet', wallet={'mode': 'tx'}, search_queue=Queue())
        addresses = [dict(address='bc1q' + str(i).zfill(38), confirmations=i + 1, amount=1,
                          amount_out=0, txids=[txid], activity=[
                              dict(txid=txid, height=i + 10, blockhash='block' + str(i), net=Decimal(1))])
                     for i, txid in enumerate(self.ids[:20])]
        process.listreceivedbyaddress({'listreceivedbyaddress': addresses}, self.state, self.screen, self.out)
        return self.state['wallet']

    def test_wallet_address_to_history_to_detail_and_back_twice(self):
        data = self.wallet_addresses()
        self.press(curses.KEY_END)
        self.press(curses.KEY_UP)
        self.press(curses.KEY_PPAGE)
        pos = data['cursor'], data['offset']
        self.assertEqual(pos[0], 17)
        self.press('\n')
        self.assertTrue(tx_search.visible(self.state))
        request = self.state['search_queue'].get_nowait()
        self.assertEqual(request['address'], data['addresses'][17]['address'])
        search = self.state['address_search']
        self.assertEqual(search['rows'][0]['txid'], self.ids[17])
        self.press('\n')
        self.assertEqual(self.answer()['blockhash'], 'block17')
        self.assertEqual(self.state['txid_history'][-1]['txid'], self.ids[17])
        # A mempool match arrives while the selected wallet tx is open.
        extra = dict(txid=self.ids[25], height=None, blockhash=None, net=Decimal(-1))
        tx_search.receive(self.state, dict(address_result=request['id'], rows=[extra]))
        self.press(27)
        self.assertTrue(tx_search.visible(self.state))
        self.assertEqual(search['rows'][search['cursor']]['txid'], self.ids[17])
        self.press(27)
        self.assertEqual(self.state['search_queue'].get_nowait(), {'cancel': request['id']})
        self.assertEqual((self.state['mode'], data['mode']), ('wallet', 'addresses'))
        self.assertEqual((data['cursor'], data['offset']), pos)
        self.assertTrue(self.out.empty())
        tx_search.receive(self.state, dict(address_result=request['id'], rows=[extra], finished=True))
        self.assertEqual(self.state['mode'], 'wallet')

    def test_wallet_history_without_search_worker_and_empty_list(self):
        data = self.wallet_addresses()
        self.state['search_queue'] = None
        self.press(curses.KEY_DOWN)
        self.press('\n')
        self.assertTrue(tx_search.visible(self.state))
        search = self.state['address_search']
        self.assertFalse(search['running'])
        self.assertEqual(search['rows'][0]['txid'], self.ids[1])
        self.press('r')
        self.press(27)
        self.assertEqual(self.state['mode'], 'wallet')
        process.listreceivedbyaddress({'listreceivedbyaddress': []}, self.state, self.screen, self.out)
        self.press('\n')
        self.assertEqual(data['addresses'], [])
        self.assertEqual(self.state['mode'], 'wallet')
        self.assertTrue(self.out.empty())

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
