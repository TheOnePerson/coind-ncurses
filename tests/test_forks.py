import curses
from decimal import Decimal
from queue import Queue
import unittest
from unittest.mock import Mock, patch

import forks
import global_mod as g
import hotkey
import interface
import process
import rpc
from anycoinrpc.authproxy import JSONRPCException


HASH = '0' * 19 + 'a' * 37 + 'c1b1efbc'


def tip(height, length=1, status='valid-fork', blockhash=None):
    return dict(height=height, branchlen=length, status=status,
                hash=blockhash or format(height, '064x'))


ACTIVE = tip(580671, 0, 'active')
SIDE = tip(580482, 23716, 'headers-only', HASH)
TIPS = [ACTIVE, SIDE, tip(563628, 6862, 'headers-only'), tip(561459),
        tip(561206, 1, 'valid-headers'), tip(559328, 1, 'invalid'), tip(557104, 338, 'parked')]


class HashTests(unittest.TestCase):
    def test_strip_leading_zeros_before_shortening_the_suffix(self):
        digits = HASH.lstrip('0')
        for width in (51, 64, 80):
            self.assertEqual(forks.format_hash(HASH, width), '[0*19]' + digits)
        for width in range(45, 51):
            self.assertEqual(forks.format_hash(HASH, width), digits)
        self.assertEqual(forks.format_hash(HASH, 44), '[0*19]...' + digits[-35:])
        self.assertEqual(forks.format_hash(HASH, 17), '[0*19]...c1b1efbc')
        self.assertEqual(forks.format_hash(HASH, 16), '...' + digits[-13:])
        self.assertEqual(forks.format_hash(HASH, 11), '...c1b1efbc')

    def test_other_prefix_lengths_and_no_padding(self):
        self.assertEqual(forks.format_hash('000abcd', 10), '[0*3]abcd')
        self.assertEqual(forks.format_hash('0' * 64, 20), '[0*64]')
        self.assertEqual(forks.format_hash('abcdef', 6), 'abcdef')
        self.assertEqual(forks.format_hash('ab' * 32, 11), '...abababab')
        self.assertEqual(forks.format_hash(None, 10), '-')


class ForkViewTests(unittest.TestCase):
    def setUp(self):
        self.window, self.requests, self.events = Mock(), Queue(), Queue()
        self.state = dict(interface.init_state(), mode='forks', online=True, updated=100)
        self.view = self.state['fork_view']
        for ctx in (patch.multiple(g, x=79, y=11), patch('curses.newwin', self.newwin),
                    patch('curses.color_pair', lambda n: n << 8)):
            ctx.start()
            self.addCleanup(ctx.stop)

    def newwin(self, height, width, top, left):
        win = Mock()
        win.getmaxyx.return_value = (height, width)
        if top == 0:
            self.lines = [' ' * width for _ in range(height)]

            def write(y, x, text, style=0):
                self.assertIn(y, range(height))
                self.assertGreaterEqual(x, 0)
                self.assertLess(x + len(text), width)
                self.assertTrue(text.isprintable())
                line = self.lines[y]
                self.assertFalse(line[x:x+len(text)].strip(), (line, text))
                self.lines[y] = line[:x] + text + line[x+len(text):]
            win.addstr.side_effect = write
        return win

    def press(self, key):
        self.window.getch.return_value = ord(key) if isinstance(key, str) else key
        hotkey.check(self.state, self.window, self.requests)

    def receive(self, **fields):
        self.events.put(fields)
        process.queue(self.state, self.window, self.events, self.requests)

    def screen(self):
        return '\n'.join(line.rstrip() for line in self.lines)

    def test_pale_yellow_fork_rows_are_not_bold(self):
        for colors, yellow in ((8, curses.COLOR_YELLOW), (16, curses.COLOR_YELLOW), (256, 186)):
            with self.subTest(colors=colors), patch('interface.curses', COLORS=colors) as terminal:
                terminal.COLOR_YELLOW = curses.COLOR_YELLOW
                interface.init_curses()
                terminal.init_pair.assert_any_call(5, curses.COLOR_YELLOW, terminal.COLOR_BLACK)
                terminal.init_pair.assert_any_call(g.PALE_YELLOW_PAIR, yellow, terminal.COLOR_BLACK)

        self.view.receive(TIPS)
        win = Mock()
        pale = curses.color_pair(g.PALE_YELLOW_PAIR)
        for status, expected in ((None, curses.A_BOLD | curses.color_pair(5)),
                                 ('active', curses.A_BOLD | curses.color_pair(1)),
                                 ('invalid', curses.A_BOLD | curses.color_pair(3)),
                                 ('valid-fork', 0), ('valid-headers', pale),
                                 ('headers-only', pale), ('parked', pale)):
            with self.subTest(status=status):
                win.reset_mock()
                forks._row(win, 0, self.view.widths, tip(1, status=status) if status else None)
                self.assertEqual({call.args[3] for call in win.addstr.call_args_list}, {expected})

    def test_navigation_and_refresh_keep_the_selected_hash_and_screen_position(self):
        rows = [ACTIVE] + [tip(i) for i in range(29, 0, -1)]
        self.receive(getchaintips=rows)
        self.assertEqual(self.lines[-1][1], 'v')
        self.press(curses.KEY_NPAGE)
        self.assertEqual((self.view.cursor, self.view.offset), (6, 6))
        self.assertEqual(self.lines[4][1:3], '^>')
        self.press(curses.KEY_PPAGE)
        self.assertEqual((self.view.cursor, self.view.offset), (0, 0))
        self.press(curses.KEY_END)
        self.assertEqual((self.view.cursor, self.view.offset), (29, 24))
        self.assertEqual(self.lines[-1][1:3], ' >')
        self.press(curses.KEY_HOME)
        self.press(curses.KEY_NPAGE)
        self.press(curses.KEY_DOWN)
        self.press('F')
        self.press('f')
        self.assertEqual(self.requests.get_nowait(), 'getchaintips')
        self.assertTrue(self.requests.empty())
        self.receive(getchaintips=[tip(31)] + rows[::-1])
        self.assertEqual((self.view.cursor, self.view.offset), (8, 7))
        self.assertEqual(self.view.rows[self.view.cursor], rows[7])
        self.press(curses.KEY_ENTER)
        self.press(curses.KEY_NPAGE)
        self.assertEqual(self.view.detail_top, 8)
        self.press(curses.KEY_END)
        self.assertIn('Loading...', self.screen())
        self.press(curses.KEY_UP)
        self.assertEqual(self.lines[-1][1], 'v')
        self.press(curses.KEY_HOME)
        self.assertEqual(self.view.detail_top, 0)
        self.press('k')
        self.assertEqual(self.view.detail, rows[8])
        self.press('J')
        self.press(27)
        self.assertEqual((self.view.cursor, self.view.offset), (8, 7))
        self.assertEqual(self.lines[5][2], '>')

    def test_filter_sort_and_same_height_tips(self):
        other = tip(580482, 2, 'headers-only', 'b' * 64)
        self.receive(getchaintips=[other] + TIPS)
        self.assertEqual(self.view.rows[:3], [ACTIVE, SIDE, other])
        self.press(curses.KEY_DOWN)
        for sort, first in [('Length', SIDE), ('Fork point', other), ('Status', ACTIVE), ('Height', ACTIVE)]:
            self.press('S')
            self.assertEqual(self.view.sort, sort)
            self.assertEqual(self.view.rows[0], first)
            self.assertEqual(self.view.rows[self.view.cursor], SIDE)
        self.press('i')
        self.assertEqual(self.view.rows, [ACTIVE])
        self.press('i')
        self.assertEqual(self.view.rows, [TIPS[3]])
        self.press('I')
        self.assertEqual(self.view.rows, [SIDE, other, TIPS[2]])
        self.assertIn('3 of 8', self.lines[0])
        self.assertTrue(self.requests.empty())
        self.press('\r')
        self.assertIn('3 known tips', self.screen())
        self.press('K')
        self.assertEqual(self.view.detail, other)
        self.receive(getchaintips=[ACTIVE])
        self.assertIsNone(self.view.detail)
        self.assertIn('No matching tips', self.screen())
        self.press('\n')
        self.assertIsNone(self.view.detail)
        self.press('I')
        self.assertEqual(self.view.rows, [ACTIVE])

    def test_header_and_comparison_loaded_once_without_changing_block_cache(self):
        g.y = 42
        self.receive(getchaintips=TIPS)
        self.press(curses.KEY_DOWN)
        self.press('\n')
        request = self.requests.get_nowait()
        self.assertIn('Loading...', self.screen())
        self.press(curses.KEY_END)
        self.assertTrue(self.requests.empty())
        node = Mock()
        node.getblockheader.return_value = dict(time=1609459200, difficulty=Decimal('1234.125'),
                                                nTx=0, nonce=7, version=4, chainwork='f' * 64,
                                                previousblockhash='e' * 64, merkleroot='d' * 64)
        node.getblockhash.return_value = 'c' * 64
        rpc.handle_request(node, self.events, request, 320100, 580671)
        process.queue(self.state, self.window, self.events, self.requests)
        node.getblockheader.assert_called_once_with(HASH)
        node.getblockhash.assert_called_once_with(556766)
        node.getblock.assert_not_called()
        self.assertEqual(self.state['blocks'], dict(cursor=0, offset=0))
        for value in ('556,766', '556,767', '+23,905 blocks', '+23,716 blocks', '-189 blocks',
                      '3 known tips', '2021-01-01 00:00:00', '1,234.125', HASH,
                      'f' * 64, 'e' * 64, 'd' * 64, 'c' * 64):
            self.assertIn(value, self.screen())
        self.assertRegex(self.screen(), r'Transactions +-\n')
        self.press(27)
        self.press('\n')
        self.assertTrue(self.requests.empty())
        self.assertIn('1,234.125', self.screen())

    def test_out_of_order_replies_and_disappearing_tip(self):
        g.y = 42
        self.receive(getchaintips=TIPS)
        self.press('\n')
        first = self.requests.get_nowait()
        self.assertIsNone(first['fork_point'])
        self.assertNotIn('Chain comparison', self.screen())
        self.press('k')
        second = self.requests.get_nowait()
        self.receive(**first, header={'nonce': 111})
        self.assertEqual(self.view.detail, SIDE)
        self.assertNotIn('111', self.screen())
        self.press('F')
        self.assertEqual(self.requests.get_nowait(), 'getchaintips')
        self.receive(getchaintips=[dict(SIDE, branchlen=1), ACTIVE])
        fresh = self.requests.get_nowait()
        self.assertEqual(fresh['fork_point'], 580481)
        self.receive(**second, header={'nonce': 222})
        self.assertIn('Loading...', self.screen())
        self.receive(**fresh, header={'nonce': 333})
        self.assertIn('333', self.screen())
        self.press('F')
        self.receive(getchaintips=[ACTIVE])
        self.assertIsNone(self.view.detail)
        self.assertIn('no longer', self.state['rpc_error'])

    def test_scrolled_header_stays_visible_until_refresh_completes(self):
        self.receive(getchaintips=TIPS)
        self.press(curses.KEY_DOWN)
        self.press('\n')
        info = dict(chainwork='c' * 64, previousblockhash='b' * 64, nTx=123)
        self.receive(**self.requests.get_nowait(), header=info, common_hash='d' * 64)
        self.press(curses.KEY_END)
        top = self.view.detail_top
        self.press('F')
        self.assertEqual(self.requests.get_nowait(), 'getchaintips')
        self.receive(getchaintips=TIPS)
        self.assertEqual(self.view.detail_top, top)
        self.assertIn('b' * 64, self.screen())
        self.receive(**self.requests.get_nowait(), header=info, common_hash='d' * 64)
        self.assertEqual(self.view.detail_top, top)
        self.assertIn('b' * 64, self.screen())

    def test_late_details_cannot_open_another_page_or_replace_its_data(self):
        self.receive(getchaintips=TIPS)
        self.press('\n')
        request = self.requests.get_nowait()
        self.press('m')
        self.assertEqual(self.requests.get_nowait(), 'getrawmempool')
        screen = self.screen()
        self.receive(**request, header={'nonce': 42})
        self.assertEqual(self.screen(), screen)
        self.assertEqual(self.state['mode'], 'mempool')
        self.assertEqual(self.view.details[ACTIVE['hash']]['header']['nonce'], 42)
        self.assertTrue(self.requests.empty())

    def test_optional_details_offline_and_failed_refresh(self):
        g.y = 42
        self.receive(getchaintips=[ACTIVE, tip(1)])
        self.press(curses.KEY_END)
        self.press('\n')
        node = Mock()
        node.getblockheader.side_effect = JSONRPCException(dict(code=-32601, message='unsupported'))
        node.getblockhash.return_value = 'b' * 64
        rpc.handle_request(node, self.events, self.requests.get_nowait(), 0, 0)
        process.queue(self.state, self.window, self.events, self.requests)
        node.getblockhash.assert_called_once_with(0)
        self.assertIn('Unavailable', self.screen())
        self.assertIn('b' * 64, self.screen())
        self.press('F')
        self.assertEqual(self.requests.get_nowait(), 'getchaintips')
        self.receive(rpc_error='unsupported', failed_request='getchaintips')
        self.assertIn('b' * 64, self.screen())
        self.receive(connection=dict(online=False, error='offline', retry_at=100))
        self.press('j')
        self.press('F')
        self.assertIn('Offline', self.screen())
        self.assertTrue(self.requests.empty())
        self.receive(connection=dict(online=True, session=2, updated=101))
        self.assertEqual(self.requests.get_nowait(), 'getchaintips')
        self.receive(getchaintips=[ACTIVE])
        self.assertEqual(self.requests.get_nowait()['fork_detail'], ACTIVE['hash'])

    def test_resizing_hash_column_and_detail(self):
        self.receive(getchaintips=TIPS)
        self.press(curses.KEY_DOWN)
        for g.x in range(79, 131):
            process.resize({}, self.state, self.window, self.requests)
            start = self.lines[3].index('Tip hash')
            self.assertEqual(self.lines[5][start:].rstrip(), forks.format_hash(HASH, g.x - start - 1))
            self.assertIn('headers-only', self.lines[5])
            self.assertEqual(self.lines[5][2], '>')
            self.assertIn('Enter: view', self.lines[2])
        self.assertIn('[0*19]' + HASH.lstrip('0'), self.lines[5])
        self.press('\n')
        self.press(curses.KEY_END)
        g.x, g.y = 79, 42
        process.resize({}, self.state, self.window, self.requests)
        self.assertEqual(self.view.detail_top, 0)
        self.assertNotIn('PgUp', self.lines[1])
        self.assertIn(HASH, self.screen())
        self.assertEqual(self.requests.qsize(), 1)

    def test_empty_and_legacy_results(self):
        self.receive(getchaintips=[])
        self.press(curses.KEY_END)
        self.press('\n')
        self.assertIn('No chain tips returned', self.screen())
        self.receive(getchaintips=[dict(hash=HASH), dict(height=3, status='parked')])
        self.assertIn('unknown', self.screen())
        self.assertIn('parked', self.screen())
        self.press('s')
        self.press('i')
        self.press('\n')
        self.assertIn('parked', self.screen())
        self.assertTrue(self.requests.empty())
