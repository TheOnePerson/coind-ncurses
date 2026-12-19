import curses
import unittest
from queue import Queue
from unittest.mock import ANY, Mock, patch

import block
import global_mod as g
import hotkey
import interface


class TransactionJumpTests(unittest.TestCase):
    def setUp(self):
        self.screen = Mock()
        self.out = Queue()
        self.windows = {}
        self.state = dict(interface.init_state(), x=79, y=11, testnet=False)
        self.ids = ['%064x' % i for i in range(2500)]
        self.state['blocks'].update(browse_height=42, loaded=1)
        self.state['blocks']['42'] = dict(tx=self.ids, hash='block42', size=500000)
        self.state['mempool'] = dict(transactions=self.ids, num_transactions=len(self.ids),
                                     cursor=0, offset=0)
        for context in (patch.multiple(g, x=79, y=11, testnet=False, rpc_deamon='bitcoind'),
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


if __name__ == '__main__':
    unittest.main()
