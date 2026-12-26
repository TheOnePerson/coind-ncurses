import curses
from decimal import Decimal
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from anycoinrpc.authproxy import JSONRPCException
import debug_view
import diagnostics
import global_mod as g
import interface
import monitor
import process
import rpc


DAY = 86400
EXPIRY = 1810382400


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.chain = dict(chain='main', blocks=1000, bestblockhash='tip',
                          difficulty=Decimal('5'), initialblockdownload=False)
        self.node = Mock()
        self.node.getblockchaininfo.return_value = self.chain
        self.node.getblockhash.return_value = 'past'
        self.node.getblockheader.return_value = dict(difficulty=Decimal('5'))
        self.state = dict(interface.init_state(), mode='home', online=True)
        coin = patch.multiple(g, coinmode='BCH', blocks_per_day=144, coin_unit='BCH',
                              rpc_deamon='bitcoind', reward_base=50, halving_blockamount=210000)
        coin.start()
        self.addCleanup(coin.stop)

    def sample(self):
        self.state['chain_status'] = rpc.chain_status(self.node, self.state.get('chain_status', {}))
        return list(diagnostics.alert_rows(self.state))

    def test_deadline_changes_color_on_home_without_another_rpc_or_new_block(self):
        self.chain['upgrade_status'] = dict(software_expiration_time=EXPIRY)
        stamp = time.strftime('%Y-%m-%d %H:%M local', time.localtime(EXPIRY))
        with patch('time.time', return_value=EXPIRY - 42 * DAY - 1):
            self.assertEqual(self.sample(), [])
            self.assertIn(('Software expiry  ' + stamp, 0), list(diagnostics.status_rows(self.state)))
        for remaining, expected, color in [(42 * DAY, '42 days', 5), (30 * DAY, '30 days', 5),
                                            (14 * DAY + 1, 'expires', 5), (14 * DAY, '14 days', 3),
                                            (DAY, '1 day', 3), (3600, '1 hour', 3), (1, '1 minute', 3),
                                            (0, 'EXPIRED', 3), (-DAY, 'EXPIRED', 3)]:
            with self.subTest(remaining=remaining), patch('time.time', return_value=EXPIRY - remaining):
                (text, style), = diagnostics.alert_rows(self.state)
                self.assertIn(expected, text)
                self.assertIn(stamp, text)
                self.assertEqual(style, color)
        self.node.getblockchaininfo.assert_called_once_with()
        self.chain = dict(self.chain, upgrade_status=dict(software_expiration_time=EXPIRY + 365 * DAY))
        self.node.getblockchaininfo.return_value = self.chain
        with patch('time.time', return_value=EXPIRY):
            self.assertEqual(self.sample(), [])

    def test_disabled_or_invalid_expiration_never_creates_a_deadline(self):
        for value in (None, False, 0, -1, 'unknown', 10**100):
            self.chain['upgrade_status'] = dict(software_expiration_time=value)
            self.assertEqual(self.sample(), [])
        self.chain['upgrade_status'] = None
        self.assertEqual(self.sample(), [])

    def test_warning_sources_are_merged_and_cleared(self):
        self.state['mininginfo'] = dict(errors='old', warnings=['shared', ''])
        self.chain['warnings'] = [' shared ', 'low\ndisk', None, '  ']
        self.assertEqual(self.sample(), [('shared | low disk | old', 5)])
        self.state['diagnostics'] = dict(getnetworkinfo=dict(warnings='shared'))
        self.assertEqual([r for r in diagnostics.status_rows(self.state) if r[0].startswith('Warning:')],
                         [('Warning: shared', 5), ('Warning: low disk', 5), ('Warning: old', 5)])
        self.state['mininginfo'].clear()
        self.chain['warnings'] = ''
        self.assertEqual(self.sample(), [])

    def test_ibd_uses_daemon_uptime_and_clears_on_sync(self):
        self.chain['initialblockdownload'] = True
        self.node.uptime.return_value = 3599
        self.assertFalse(self.sample())
        self.node.uptime.return_value = 3600
        self.assertIn('IBD', self.sample()[0][0])
        self.chain['initialblockdownload'] = False
        self.assertFalse(self.sample())
        self.assertEqual(self.node.uptime.call_count, 2)

    def test_missing_uptime_requires_continuous_observation(self):
        self.node.uptime.side_effect = JSONRPCException(dict(code=-32601, message='unsupported'))
        self.chain['initialblockdownload'] = True
        with patch('rpc.time.monotonic', side_effect=[100, 3700, 3800]):
            self.assertFalse(self.sample())
            self.assertIn('observed', self.sample()[0][0])
            self.chain['initialblockdownload'] = False
            self.assertFalse(self.sample())
            self.chain['initialblockdownload'] = True
            self.assertFalse(self.sample())

    @patch('time.time', return_value=EXPIRY)
    def test_stale_tip_requires_sync_and_prefers_observed_arrival(self, now):
        self.chain.update(headers=1000, time=EXPIRY - 3600)
        self.assertFalse(self.sample())
        self.chain['time'] -= 1
        self.assertIn('by block timestamp', self.sample()[0][0])
        self.state['lastblocktime'] = EXPIRY - 5
        self.assertFalse(self.sample())
        self.state['lastblocktime'] = EXPIRY - 3601
        self.assertEqual(self.sample(), [('No new block for 0d 01:00:01', 5)])
        self.state['blocks']['1000'] = dict(hash='tip', time=EXPIRY - 3601)
        self.chain.update(bestblockhash='replacement', time=EXPIRY - 1)
        self.assertFalse(self.sample())
        self.chain.update(bestblockhash='tip', time=EXPIRY - 3601)
        self.chain['headers'] += 1
        self.assertFalse(self.sample())
        self.chain.update(headers=1000, initialblockdownload=True)
        self.node.uptime.return_value = 120
        self.assertFalse(self.sample())
        self.chain['initialblockdownload'] = False
        self.state['online'] = False
        self.assertFalse(self.sample())

    @patch('time.monotonic')
    def test_peer_outage_needs_five_continuous_minutes_and_resets_after_disconnect(self, clock):
        def count(at, peers):
            clock.return_value = at
            process.getconnectioncount({'getconnectioncount': peers}, self.state, None)
            return list(diagnostics.alert_rows(self.state))

        self.assertFalse(count(0, 0))
        self.assertFalse(count(299, 0))
        self.assertEqual(count(300, 0), [('No peers connected for 0d 00:05:00', 5)])
        self.assertFalse(count(301, 1))
        self.assertFalse(count(302, 0))
        process.connection(dict(online=False, error='offline', retry_at=303), self.state, None, None)
        process.connection(dict(online=True, session=2, updated=900), self.state, None, None)
        self.assertFalse(count(901, 0))
        self.assertTrue(count(1201, 0))

    @patch('diagnostics.shutil.disk_usage')
    @patch('diagnostics._storage')
    def test_only_usable_space_on_confirmed_blocks_volume_triggers_alerts(self, storage, usage):
        data, blocks = Mock(), Mock()
        data.stat.return_value.st_dev = 1
        blocks.stat.return_value.st_dev = 2
        storage.return_value = data, blocks, None, {}
        self.state['debug_options'] = dict(local=True)
        gib = 1024 ** 3
        root = Mock(total=58*gib, used=57*gib, free=0)
        # 30 GiB reserved for root do not count as available to the daemon.
        for free, color in [(91, None), (90, 5), (46, 5), (45, 3), (0, 3), (99, None)]:
            with self.subTest(free=free):
                usage.side_effect = [root, Mock(total=930*gib, used=(900-free)*gib, free=free*gib)]
                diagnostics.refresh_host(self.state, force=True)
                alerts = list(diagnostics.alert_rows(self.state))
                if color:
                    self.assertEqual(alerts[0][1], color)
                    self.assertIn(diagnostics.size(free*gib) + ' free', alerts[0][0])
                    self.assertIn(alerts[0], list(diagnostics.status_rows(self.state)))
                else:
                    self.assertFalse(alerts)
        usage.side_effect = [root, OSError('unmounted')]
        diagnostics.refresh_host(self.state, force=True)
        self.assertFalse(list(diagnostics.alert_rows(self.state)))
        storage.return_value = data, None, None, {}
        usage.side_effect = [root]
        diagnostics.refresh_host(self.state, force=True)
        self.assertFalse(list(diagnostics.alert_rows(self.state)))

    @patch('curses.color_pair', return_value=0)
    @patch('curses.newwin')
    @patch('footer.draw_window')
    def test_home_finds_local_blocks_without_opening_debug_and_shares_cache(self, footer, newwin, color):
        with TemporaryDirectory() as folder, patch.multiple(g, x=79, y=11):
            root = Path(folder).resolve()
            blocks = root / 'node' / 'blocks'
            blocks.mkdir(parents=True)
            (blocks / 'blk00100.dat').touch()
            self.node.getnetworkinfo.return_value = dict(version=29020000)
            self.node.help.return_value = ''
            self.node.getrpcinfo.return_value = dict(logpath=str(blocks.parent / 'debug.log'),
                                                      active_commands=[dict(method='unused')])
            self.state['debug_options'] = diagnostics.options(dict(datadir=str(root)))
            requests, events = Queue(), Queue()
            requests.put({'stop': True})
            with patch('rpc.update', return_value=1000):
                rpc._session(self.node, events, requests, {}, 1)
            process.queue(self.state, None, events)
            self.assertNotIn('active_commands', self.state['chain_status'])
            newwin.return_value.getmaxyx.return_value = (10, 79)
            with patch('diagnostics.shutil.disk_usage', return_value=Mock(used=95, free=5, total=100)) as usage, \
                    patch('time.monotonic', return_value=100) as clock:
                monitor.draw_window(self.state, None, None, False)
                newwin.return_value.addstr.assert_any_call(
                    9, 1, 'Block storage CRITICAL, 5.0 B free (5.0%)', curses.A_BOLD | curses.A_REVERSE)
                monitor.draw_window(self.state, None, None, False)
                usage.assert_called_once_with(blocks)
                clock.return_value += 30
                usage.return_value = Mock(used=80, free=20, total=100)
                monitor.draw_window(self.state, None, None, False)
                self.assertFalse(list(diagnostics.alert_rows(self.state)))
                self.assertEqual(usage.call_count, 2)
                usage.return_value = Mock(used=93, free=7, total=100)
                debug_view._status(self.state, requests)
                self.assertIn('Block storage low', list(diagnostics.alert_rows(self.state))[0][0])
                self.assertIn('Blocks path   %s' % blocks, self.state['host_rows'])

    def test_remote_node_does_not_use_local_storage_or_request_logpath_on_startup(self):
        requests, events = Queue(), Queue()
        requests.put({'stop': True})
        cfg = dict(rpcconnect='remote.example')
        self.node.getnetworkinfo.return_value = dict(version=320100)
        self.node.help.return_value = ''
        with patch('rpc.update', return_value=1000):
            rpc._session(self.node, events, requests, cfg, 1)
        self.node.getrpcinfo.assert_not_called()
        self.state.update(debug_options=diagnostics.options(cfg), host_samples={'blocks_free': (0, 0)})
        with patch('diagnostics.shutil.disk_usage') as usage:
            diagnostics.refresh_host(self.state)
            self.assertFalse(list(diagnostics.alert_rows(self.state)))
            usage.assert_not_called()

    def test_difficulty_against_historical_header_on_first_poll_and_same_height_reorg(self):
        self.node.getblockheader.return_value = dict(difficulty=Decimal('10'))
        expected = [('Difficulty down 50.0% vs 144 blocks ago', 5)]
        self.assertEqual(self.sample(), expected)
        self.assertEqual(self.sample(), expected)
        self.node.getblockhash.assert_called_once_with(856)
        self.node.getblockheader.assert_called_once_with('past')
        self.node.getblockchaininfo.return_value = dict(self.chain, bestblockhash='new', difficulty=5.01)
        self.assertFalse(self.sample())
        self.assertEqual(self.node.getblockheader.call_count, 2)

    def test_no_difficulty_alarm_on_testnet_short_chains_or_unavailable_headers(self):
        for info in (dict(self.chain, chain='test'), dict(self.chain, blocks=143)):
            self.node.getblockchaininfo.return_value = info
            self.assertFalse(self.sample())
        self.node.getblockhash.assert_not_called()
        self.node.getblockchaininfo.return_value = dict(self.chain, warnings='Notice')
        self.node.getblockheader.side_effect = JSONRPCException(dict(code=403, message='restricted'))
        self.assertEqual(self.sample(), [('Notice', 5)])
        self.node.getblockchaininfo.side_effect = JSONRPCException(dict(code=-28, message='starting'))
        with self.assertRaises(JSONRPCException):
            self.sample()

    def test_periodic_poll_refreshes_even_if_height_never_changes_and_debug_is_closed(self):
        events, requests = Queue(), Mock()
        self.node.getnetworkinfo.return_value = dict(version=29020000)
        self.node.help.return_value = ''
        self.node.getblockchaininfo.side_effect = [self.chain, dict(self.chain, warnings='new warning')]
        clock = [0]

        def wait(*args):
            if clock[0] == 30:
                return {'stop': True}
            clock[0] += 2
            raise Empty

        requests.get.side_effect = wait
        with patch('rpc.time.monotonic', side_effect=lambda: clock[0]), patch('rpc.update', return_value=1000):
            rpc._session(self.node, events, requests, {}, 1)
        process.queue(self.state, None, events)
        self.assertEqual(self.node.getblockchaininfo.call_count, 2)
        self.assertEqual(list(diagnostics.alert_rows(self.state)), [('new warning', 5)])
        self.assertNotIn('diagnostics', self.state)

    @patch('footer.draw_window')
    @patch('curses.color_pair', new=lambda n: n << 8)
    @patch('curses.newwin')
    @patch('time.time', return_value=EXPIRY - 30 * 60)
    def test_home_reserves_warning_space_above_footer_even_at_minimum_size(self, now, newwin, footer):
        self.chain.update(upgrade_status=dict(software_expiration_time=EXPIRY),
                          initialblockdownload=True, warnings='long\x1b[2J message ' * 60)
        self.node.uptime.return_value = 7200
        self.node.getblockheader.return_value = dict(difficulty=40)
        self.sample()
        self.state.update(mininginfo=dict(blocks=1000, difficulty=5, pooledtx=13), lastblocktime=0,
                          networkhashps={'diff': 100, 144: 3, 2016: 2}, estimatefee=[dict(blocks=2, value=1)])
        self.state['blocks']['1000'] = dict(hash='a' * 64, tx=['id'], size=900, chainwork='aa', time=EXPIRY)
        win = newwin.return_value
        for height, width in ((11, 79), (14, 80), (16, 79), (24, 130)):
            with self.subTest(size=(height, width)), patch.multiple(g, y=height, x=width):
                win.reset_mock()
                win.getmaxyx.return_value = (height - 1, width)
                monitor.draw_window(self.state, win, None)
                writes = [c.args for c in win.addstr.call_args_list]
                alerts = [args for args in writes if len(args) == 4 and args[3] & curses.A_REVERSE]
                self.assertIn('expires in 30 minutes', alerts[0][2])
                self.assertIn('local)', alerts[0][2])
                self.assertEqual(alerts[0][3], curses.A_BOLD | curses.A_REVERSE | curses.color_pair(3))
                self.assertEqual(alerts[-1][0], height - 2)
                self.assertIn('Debug/Status', alerts[-1][2])
                for y, x, text, *attrs in writes:
                    self.assertLess(y, height - 1)
                    self.assertLess(x + len(text), width)
                    self.assertNotIn('\x1b', text)
                    if not attrs or not attrs[0] & curses.A_REVERSE:
                        self.assertLess(y, alerts[0][0])
