import curses
from decimal import Decimal
from queue import Queue
import unittest
from unittest.mock import Mock, patch

import global_mod as g
import hotkey
import interface
import peer_info
import peers
import process
import rpc
from anycoinrpc.authproxy import JSONRPCException


ONION = 'a' * 52 + '7rad.onion:18444'


def peer(number, **fields):
    row = dict(id=number, addr='192.0.2.%d:8333' % number, network='ipv4',
               inbound=False, conntime=100, subver='/Satoshi:32.1.0/')
    row.update(fields)
    return row


class PeerInfoTests(unittest.TestCase):
    def test_tor_endpoint_is_not_the_identity_of_an_incoming_peer(self):
        incoming = peer(0, network='onion', inbound=True, addr='127.0.0.1:51647')
        row = peer_info.columns(incoming, 105)
        self.assertEqual((row['ID'], row['Dir'], row['Net'], row['Address']),
                         ('0', 'In', 'Tor', '(hidden)'))
        details = dict(peer_info.details(incoming, 105))
        self.assertEqual(details['Address'], 'Hidden by Tor')
        self.assertEqual(details['Tor connection'], incoming['addr'])
        self.assertEqual(peer_info.network(dict(addr=incoming['addr'])), 'IPv4')
        self.assertEqual(peer_info.network(dict(addr=ONION)), 'Tor')
        self.assertEqual(peer_info.network(dict(addr='[2001:db8::1]:8333')), 'IPv6')
        self.assertEqual(peer_info.network(dict(addr='2001:db8::1')), 'IPv6')
        self.assertEqual(peer_info.network(dict(addr='example.b32.i2p:0')), 'I2P')
        self.assertEqual(peer_info.network(peer(1, network='cjdns')), 'CJDNS')
        self.assertEqual(peer_info.network(peer(1, network='not_publicly_routable')), 'Other')

    @patch.object(g, 'coinmode', 'BTC')
    def test_core_units_unknown_values_and_legacy_fields(self):
        data = peer(1, conntime=90, minfeefilter=Decimal('0.00001000'), bytesrecv=12,
                    bytessent=3*1024**3, pingtime=Decimal('0.042'), synced_headers=-1,
                    last_block=0, lastrecv=99, servicesnames=['NETWORK', 'WITNESS'],
                    timeoffset=0, inflight=[100, 101], relaytxes=False, permissions=[],
                    transport_protocol_type='v2', connection_type='outbound-full-relay')
        row = peer_info.columns(data, 100)
        self.assertEqual((row['Client'], row['Duration'], row['Headers']), ('Sat32.1.0', '00:00:10', '-'))
        self.assertEqual((row['Ping'], row['Recv'], row['Sent']), ('42 ms', '12 B', '3.0 GiB'))
        details = dict(peer_info.details(data, 100))
        for field, value in {'Common headers': '-', 'Minimum ping': '-', 'Last block': '-',
                             'Last received': '1 second ago', 'Time offset': '+0 s',
                             'Minimum fee': '1.00 sat/vB', 'Transport': 'v2 (encrypted)',
                             'Connection type': 'Full relay', 'Services': 'NETWORK, WITNESS',
                             'Blocks in flight': '100, 101', 'Transaction relay': 'No',
                             'Permissions': 'None'}.items():
            self.assertEqual(details[field], value)
        legacy = dict(addr='old-client', syncnode=True, services='00000001')
        self.assertEqual(peer_info.columns(legacy, 100)['ID'], '-')
        self.assertEqual(dict(peer_info.details(legacy, 100))['Connection type'], 'Sync node')


class PeerViewTests(unittest.TestCase):
    def setUp(self):
        self.window, self.requests = Mock(), Queue()
        self.state = dict(interface.init_state(), mode='peers', online=True, updated=100)
        self.view = self.state['peer_view']
        for ctx in (patch.multiple(g, x=79, y=11), patch('curses.newwin', self.newwin),
                    patch('curses.color_pair', lambda n: n << 8), patch('peers.time.time', return_value=200)):
            ctx.start()
            self.addCleanup(ctx.stop)

    def newwin(self, height, width, top, left):
        win = Mock()
        win.getmaxyx.return_value = (height, width)
        if top == 0:
            self.body = win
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

    def receive(self, rows):
        process.getpeerinfo({'getpeerinfo': rows}, self.state, self.window, self.requests)

    def press(self, key):
        self.window.getch.return_value = ord(key) if isinstance(key, str) else key
        hotkey.check(self.state, self.window, self.requests)

    def test_navigation_markers_and_return_to_same_page(self):
        self.receive([peer(i) for i in range(25)])
        self.assertEqual(self.lines[-1][1], 'v')
        self.press(curses.KEY_NPAGE)
        self.assertEqual((self.view.cursor, self.view.offset), (6, 6))
        self.assertIn('^>', self.lines[4])
        self.assertIn('192.0.2.6:8333', self.lines[4])
        self.press(curses.KEY_PPAGE)
        self.assertEqual((self.view.cursor, self.view.offset), (0, 0))
        self.press(curses.KEY_END)
        self.assertEqual((self.view.cursor, self.view.offset), (24, 19))
        self.assertEqual(self.lines[-1][1], ' ')
        self.press(curses.KEY_HOME)
        self.press(curses.KEY_DOWN)
        self.press(curses.KEY_NPAGE)
        self.press('\r')
        self.assertIn('Peer #7', self.lines[0])
        self.press(curses.KEY_NPAGE)
        self.assertEqual(self.view.detail_top, 8)
        self.press(curses.KEY_PPAGE)
        self.assertEqual(self.view.detail_top, 0)
        self.press(curses.KEY_END)
        self.assertIn('Minimum fee', self.lines[-1])
        self.press(curses.KEY_UP)
        self.assertEqual(self.lines[-1][1], 'v')
        self.press(curses.KEY_HOME)
        self.assertIn('Connection', self.lines[2])
        self.press('k')
        self.assertIn('Peer #8', self.lines[0])
        self.press('J')
        self.press(27)
        self.assertEqual((self.view.cursor, self.view.offset), (7, 6))
        self.assertTrue(self.requests.empty())

    def test_selection_survives_refresh_loss_and_reordering(self):
        self.receive([peer(i) for i in range(25)])
        self.press(curses.KEY_NPAGE)
        self.press(curses.KEY_DOWN)
        self.press(curses.KEY_ENTER)
        self.receive([peer(i, bytesrecv=123) for i in range(24, 2, -1)])
        self.assertEqual((self.view.cursor, self.view.offset), (4, 3))
        self.assertEqual(self.view.detail['bytesrecv'], 123)
        self.receive([peer(i) for i in range(3, 25) if i != 7])
        self.assertIn('Disconnected', self.lines[0])
        self.assertEqual(self.view.detail['id'], 7)
        self.assertEqual(self.view.rows[self.view.cursor]['id'], 8)
        self.press('j')
        self.assertEqual(self.view.detail['id'], 6)
        self.receive([peer(6, conntime=150)])
        self.assertIn('Disconnected', self.lines[0])
        self.receive([])
        self.press(27)
        self.press('\n')
        self.assertIsNone(self.view.detail)
        self.assertIn('No connected peers', self.lines[4])

    def test_filters_and_navigation_in_filtered_order(self):
        self.receive([peer(0), peer(1, network='ipv6'), peer(2, network='onion', addr=ONION),
                      peer(3, network='onion', inbound=True, addr='127.0.0.1:50341')])
        for mode, ids in [('IPv4', [0]), ('IPv6', [1]), ('Tor', [2, 3]),
                          ('Inbound', [3]), ('Outbound', [0, 1, 2]), ('All', [0, 1, 2, 3])]:
            self.press('i')
            self.assertEqual(self.view.filter, mode)
            self.assertEqual([p['id'] for p in self.view.rows], ids)
            if mode == 'Tor':
                self.assertIn('2 of 4   In: 1   Out: 1', self.lines[0])
                self.assertIn('(hidden)', self.lines[5])
                self.assertNotIn('127.0.0.1', self.lines[5])
                self.press('\n')
                self.press('K')
                self.assertIn('Peer #3', self.lines[0])
                self.press(27)
        self.press('I')
        self.receive([peer(4, network='i2p')])
        self.assertIn('No matching peers', self.lines[4])
        self.press(curses.KEY_END)
        for _ in range(5):
            self.press('I')
        self.assertEqual(self.view.filter, 'I2P')
        self.receive([])
        self.press('I')
        self.assertEqual(self.view.filter, 'All')
        self.assertTrue(self.requests.empty())

    def test_all_sort_keys_are_numeric_and_preserve_selection(self):
        self.receive([peer(11, network='ipv6', pingtime=.1, conntime=1, bytesrecv=12, bytessent=80),
                      peer(2, network='onion', pingtime=.03, conntime=5, bytesrecv=1000, bytessent=9),
                      peer(9, conntime=3, bytesrecv=8, bytessent=101)])
        for sort, ids in [('Network', [9, 11, 2]), ('Duration', [11, 9, 2]), ('Ping', [2, 11, 9]),
                          ('Recv', [2, 11, 9]), ('Sent', [9, 11, 2]), ('ID', [2, 9, 11])]:
            self.press('s')
            self.assertEqual(self.view.sort, sort)
            self.assertEqual([p['id'] for p in self.view.rows], ids)
            self.assertEqual(self.view.rows[self.view.cursor]['id'], 2)
            self.assertIn('Net' if sort == 'Network' else sort, self.lines[3])
        self.assertTrue(self.requests.empty())

    def test_layout_at_minimum_and_maximum_width_and_resize_in_detail(self):
        data = peer(123456, network='onion', addr=ONION, subver='a\x1b[2J' + 'x'*100)
        for g.x in (79, 80, 90, 100, 110, 130):
            self.receive([data])
            self.assertIn('.onion:18444', self.lines[4])
            self.assertIn('>', self.lines[4])
            self.assertTrue(self.lines[0].endswith('(P: refresh) '))
            self.assertTrue(self.lines[2].endswith('Enter: view) '))
            self.assertTrue(any(c.args[2].strip() == 'Tor' and c.args[3] == curses.color_pair(2)
                                for c in self.body.addstr.call_args_list))
        self.assertIn('Headers', self.lines[3])
        self.assertGreater(self.lines[3].index('Headers'), 100)
        g.x = 79
        self.press('\n')
        self.assertIn(ONION, '\n'.join(self.lines))
        self.press(curses.KEY_END)
        g.y = 42
        process.resize({}, self.state, self.window, self.requests)
        self.assertEqual(self.view.detail_top, 0)
        self.assertNotIn('PgUp', self.lines[1])
        self.assertIn('Minimum fee', '\n'.join(self.lines))

    def test_long_connections_keep_seconds_and_active_sort_column(self):
        data = peer(1234567890, network='onion', addr=ONION, conntime=100, bytesrecv=994)
        with patch('peers.time.time', return_value=100 + 123*86400 + 3661):
            self.receive([data])
            for width in range(79, 131):
                g.x = width
                for sort in peers.SORTS:
                    layout, gap = peers._layout([data], sort, peers.time.time())
                    self.assertIn('Net' if sort == 'Network' else sort, layout)
                    self.assertEqual(sum(layout.values()) + (len(layout) - 1) * gap, width - 5)
                    self.assertGreaterEqual(layout['Address'], 21)
                    self.assertGreaterEqual(layout['Duration'], len('123d 01:01:01'))
            g.x = 79
            for _ in range(4):
                self.press('s')
            self.assertIn('123d 01:01:01', self.lines[4])
            self.assertIn('994 B', self.lines[4])

    @patch('peers.time.monotonic')
    def test_auto_refresh_clock_manual_refresh_and_offline_cache(self, clock):
        clock.return_value = 10
        self.state['mode'] = 'wallet'
        self.press(curses.KEY_RIGHT)
        self.assertEqual(self.requests.get_nowait(), 'getpeerinfo')
        self.press('p')
        self.assertTrue(self.requests.empty())
        self.receive([peer(1)])
        self.assertIn('00:01:40', self.lines[4])
        clock.return_value = 19
        with patch('peers.time.time', return_value=209):
            peers.tick(self.state, self.window, self.requests)
        self.assertIn('00:01:49', self.lines[4])
        self.assertTrue(self.requests.empty())
        clock.return_value = 20
        peers.tick(self.state, self.window, self.requests)
        self.assertEqual(self.requests.get_nowait(), 'getpeerinfo')
        self.receive([peer(1)])
        self.press('\n')
        clock.return_value = 30
        peers.tick(self.state, self.window, self.requests)
        self.assertEqual(self.requests.get_nowait(), 'getpeerinfo')
        self.receive([peer(1, bytesrecv=12)])
        self.press('P')
        self.assertEqual(self.requests.get_nowait(), 'getpeerinfo')
        self.assertIn('Peer #1', self.lines[0])
        process.connection(dict(online=False, error='lost', retry_at=35),
                           self.state, self.window, self.requests)
        clock.return_value = 50
        peers.tick(self.state, self.window, self.requests)
        self.assertIn('Offline', self.lines[1])
        self.assertNotIn('Disconnected', self.lines[0])
        self.assertTrue(self.requests.empty())
        self.press(27)
        process.connection(dict(online=True, session=2, updated=210),
                           self.state, self.window, self.requests)
        self.assertEqual(self.requests.get_nowait(), 'getpeerinfo')
        self.assertTrue(self.requests.empty())

    def test_background_poll_failure_does_not_change_wallet_screen(self):
        node, events, requests = Mock(), Queue(), Queue()
        node.getnetworkinfo.return_value = dict(version=320100)
        node.help.return_value = ''
        node.getpeerinfo.side_effect = JSONRPCException(dict(code=-1, message='unavailable'))
        self.receive([peer(1)])
        self.press('p')
        requests.put(dict(session=1, request=self.requests.get_nowait()))
        requests.put(dict(stop=True))
        with patch('rpc.update', return_value=0):
            rpc._session(node, events, requests, {}, 1)
        self.state.update(mode='wallet', wallet={'mode': 'sendtoaddress'})
        process.queue(self.state, self.window, events, self.requests)
        self.assertEqual(self.state['wallet']['mode'], 'sendtoaddress')
        self.assertFalse(self.view.pending)
        self.assertTrue(self.view.error)
        self.assertEqual(self.view.rows[0]['id'], 1)
        self.press('p')
        self.assertEqual(self.requests.get_nowait(), 'getpeerinfo')
        self.receive([peer(2)])
        self.assertIsNone(self.view.error)
