import curses
import os
from queue import Queue
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import Mock, patch

import diagnostics
import global_mod as g
import hotkey
import interface
import monitor
import process
import rpc


@unittest.skipUnless(hasattr(os, 'openpty'), 'requires a pseudo-terminal')
class TerminalTests(unittest.TestCase):
    def test_ncurses_resume_at_minimum_size_and_quit_while_small(self):
        # Isolate ncurses' global terminal state from the other tests.
        script = textwrap.dedent("""
            import curses, queue, interface, global_mod as g
            g.coinmode = 'BTC'
            g.init_coinmode()
            screen = interface.init_curses()
            try:
                state = interface.init_state()
                requests = queue.Queue()
                for height, width in [(4, 38), (11, 79), (2, 6), (11, 79), (1, 1)]:
                    curses.resizeterm(height, width)
                    ready = interface.check_window_size(state, screen, requests)
                    assert ready == (height == 11)
                    if height == 4:
                        text = b' '.join(screen.instr(y, 0).strip() for y in range(height))
                        assert b'79x11' in text and b'quit' in text, text
                    if ready:
                        state['mode'] = 'wallet'
                curses.ungetch(ord('Q'))
                assert not interface.loop(state, screen, queue.Queue(), requests)
            finally:
                curses.endwin()
        """)
        master, slave = os.openpty()
        try:
            result = subprocess.run([sys.executable, '-B', '-c', script], stdin=slave, stdout=slave,
                                    stderr=subprocess.PIPE, timeout=10,
                                    env=dict(os.environ, TERM='xterm-256color'))
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        finally:
            os.close(slave)
            os.close(master)


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.window = Mock()
        self.window.getmaxyx.return_value = (11, 79)
        self.state = dict(interface.init_state(), x=79, y=11, mode='home', online=True)
        self.events, self.requests = Queue(), Queue()
        self.strings = []
        for item in (patch.multiple(g, modes=list(g.modes), wallet_support=True, coinmode='BTC',
                                    coin_unit='BTC', coin_unit_test='TBC', testnet=False,
                                    rpc_deamon='bitcoind', x=79, y=11),
                     patch('curses.newwin', side_effect=self.new_window),
                     patch('curses.color_pair', return_value=0)):
            item.start()
            self.addCleanup(item.stop)

    def new_window(self, height, width, row, column):
        self.assertLessEqual(row + height, g.y)
        self.assertLessEqual(column + width, g.x)
        win = Mock()
        win.getmaxyx.return_value = (height, width)
        win.addstr.side_effect = lambda y, x, s, *args: self.strings.append(s)
        return win

    def press(self, key):
        self.window.getch.return_value = ord(key) if isinstance(key, str) else key
        hotkey.check(self.state, self.window, self.requests)

    def receive(self, **fields):
        self.events.put(fields)
        process.queue(self.state, self.window, self.events, self.requests)

    def test_tiny_start_waits_for_q_before_drawing_splash(self):
        for size, key in [((1, 1), 'Q'), ((1, 8), 'q'), ((10, 78), 'Q')]:
            with self.subTest(size=size), patch('interface.splash.draw_window') as draw:
                self.window.reset_mock()
                self.window.getmaxyx.return_value = size
                self.window.getch.side_effect = [ord('w'), ord(key)]
                self.assertFalse(interface.loop(interface.init_state(), self.window, self.events, self.requests))
                draw.assert_not_called()
                self.assertTrue(self.events.empty())
                self.assertTrue(self.requests.empty())
                for write in self.window.addstr.call_args_list:
                    y, x, text = write.args[:3]
                    self.assertLess(y, size[0])
                    self.assertLess(x + len(text), size[1])

    def test_shrink_restore_same_dimensions_and_preserve_selection(self):
        self.state.update(mode='mempool', mempool=dict(cursor=2, offset=0, num_transactions=4,
                                                      transactions=['a', 'b', 'c', 'd']))
        self.window.getmaxyx.side_effect = [(11, 79), (10, 79), (10, 79), (11, 79)]
        self.window.getch.side_effect = [-1, curses.KEY_HOME, -1, ord('q')]
        self.assertFalse(interface.loop(self.state, self.window, self.events, self.requests))
        warning = ' '.join(c.args[2] for c in self.window.addstr.call_args_list)
        self.assertIn('Window is too small - must be at least 79x11.', warning)
        self.assertIn("Please enlarge window or press 'Q' to quit.", warning)
        self.assertEqual(self.state['mempool']['cursor'], 2)
        self.assertEqual(self.strings.count('Transactions in mempool: 4'), 2)
        self.assertTrue(self.requests.empty())

    def test_enlarging_from_small_start_resumes_and_handles_pending_events(self):
        self.window.getmaxyx.side_effect = [(8, 48), (11, 79)]
        self.window.getch.side_effect = [curses.KEY_RESIZE, ord('q')]
        self.events.put({'getnetworkinfo': dict(version=320100, subversion='/Satoshi:32.1.0/')})
        self.events.put({'getnetworkhashps': dict(blocks=2016, value=1)})
        state = dict(interface.init_state(), online=True, mininginfo=dict(blocks=5, difficulty=2, pooledtx=1))
        self.assertFalse(interface.loop(state, self.window, self.events, self.requests))
        self.assertEqual((state['mode'], state['x'], state['y']), ('home', 79, 11))
        self.assertIn('Bitcoin Core v32.1.0', self.strings)

    @patch('monitor.os.getloadavg', return_value=(0.2, 0.1, 0.0), create=True)
    def test_client_name_matches_status_even_on_narrow_testnet_view(self, load):
        for agent, name in [('/Satoshi:32.1.0/', 'Bitcoin Core v32.1.0'),
                            ('/Satoshi:29.4.1/Knots:20260508/', 'Bitcoin Knots v29.4.1'),
                            ('/Bitcoin Cash Node:29.0.0(EB32.0)/', 'Bitcoin Cash Node v29.0.0')]:
            self.receive(getnetworkinfo=dict(version=320100, subversion=agent))
            self.state.update(testnet=True, balance=10, unconfirmedbalance=0.1)
            self.assertIn(name, next(diagnostics.status_rows(self.state))[0])
            self.strings.clear()
            monitor.draw_window(self.state, self.window, self.requests)
            self.assertIn(name + ' (TESTNET)', self.strings)
            self.assertNotIn('Load avg:', ' '.join(self.strings))
        self.state['diagnostics'] = dict(getnetworkinfo=dict(subversion='/Bitcoin Cash Node:29.2.0/'))
        self.strings.clear()
        monitor.draw_window(self.state, self.window, self.requests)
        self.assertIn('Bitcoin Cash Node v29.2.0 (TESTNET)', self.strings)
        self.receive(getnetworkinfo=dict(version=320100, subversion='/Satoshi:32.1.0/'))
        self.assertIn('Bitcoin Core v32.1.0', next(diagnostics.status_rows(self.state))[0])

    def test_wallet_first_visit_pending_and_explicit_refresh(self):
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.requests.get_nowait(), 'getwalletinfo')
        self.assertEqual(self.requests.get_nowait(), 'listsinceblock')
        self.press(curses.KEY_LEFT)
        self.press(curses.KEY_RIGHT)
        self.receive(getwalletinfo={'unlocked_until': 0})
        self.assertTrue(self.requests.empty())
        self.assertIn('Loading wallet transactions...', self.strings)
        self.assertNotIn("press 'W' to refresh", self.strings)
        entries = [dict(txid=str(n), confirmations=10 - n, time=n, amount=1, category='receive')
                   for n in range(3)]
        self.receive(listsinceblock=dict(transactions=entries))
        self.press(curses.KEY_END)
        self.press(curses.KEY_LEFT)
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.state['wallet']['cursor'], 2)
        self.assertTrue(self.requests.empty())
        self.press('W')
        self.assertEqual(self.requests.get_nowait(), 'getwalletinfo')
        self.assertEqual(self.requests.get_nowait(), 'listsinceblock')

    def test_arrow_pages_load_only_their_required_data_and_keep_late_results(self):
        self.state['mode'] = 'wallet'
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.requests.get_nowait(), 'getpeerinfo')
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.requests.get_nowait(), 'getrawmempool')
        self.assertIn('Loading mempool...', self.strings)
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.requests.get_nowait(), 'getbestblockhash')
        self.receive(getrawmempool=['a', 'b'])
        self.press(curses.KEY_LEFT)
        self.assertEqual(self.state['mempool']['cursor'], 0)
        self.assertIn('Transactions in mempool: 2', self.strings)
        self.press(curses.KEY_RIGHT)
        self.press(curses.KEY_RIGHT)
        self.assertIn('No transaction loaded.', self.strings)
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.state['mode'], 'console')
        self.press(curses.KEY_RIGHT)
        self.assertIn('Collecting network samples...', self.strings)
        self.assertTrue(self.requests.empty())
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.requests.get_nowait(), 'getchaintips')
        self.assertIn('Loading chain tips...', self.strings)
        self.receive(getchaintips=[])
        self.press('F')
        self.assertEqual(self.requests.get_nowait(), 'getchaintips')

    def test_block_loads_tip_or_requested_height_and_reuses_cached_block(self):
        self.state['mode'] = 'tx'
        self.press(curses.KEY_LEFT)
        node = Mock()
        node.getbestblockhash.return_value = 'a' * 64
        node.getblock.return_value = dict(hash='a' * 64, height=8, merkleroot='root', time=1,
                                          difficulty=1, version=1, tx=['a', 'b'], size=125)
        rpc.handle_request(node, self.events, self.requests.get_nowait(), 320100, 8)
        process.queue(self.state, self.window, self.events, self.requests)
        node.getblock.assert_called_once_with('a' * 64)
        self.assertEqual(self.state['blocks']['browse_height'], 8)
        self.press(curses.KEY_END)
        self.press(curses.KEY_RIGHT)
        self.press(curses.KEY_LEFT)
        self.assertTrue(self.requests.empty())
        self.assertEqual(self.state['blocks']['cursor'], 1)
        self.state['blocks']['browse_height'] = 7
        self.press('b')
        self.assertEqual(self.requests.get_nowait(), {'getblockhash': 7})

    def test_pending_failure_does_not_replace_current_page_and_can_retry(self):
        self.state['mode'] = 'net'
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.requests.get_nowait(), 'getchaintips')
        self.press(curses.KEY_LEFT)
        self.receive(rpc_error='unsupported', failed_request='getchaintips')
        self.assertNotIn('rpc_error', self.state)
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.requests.get_nowait(), 'getchaintips')

    def test_disabled_wallet_is_skipped_and_offline_pages_do_not_request_data(self):
        self.receive(wallet_unavailable='wallet disabled')
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.state['mode'], 'peers')
        self.assertEqual(self.requests.get_nowait(), 'getpeerinfo')
        self.receive(connection=dict(online=False, error='offline', retry_at=100))
        self.state['updated'] = 10
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.state['mode'], 'mempool')
        self.assertTrue(self.requests.empty())
        self.receive(connection=dict(online=True, session=2, updated=11))
        self.assertEqual(self.requests.get_nowait(), 'getrawmempool')
