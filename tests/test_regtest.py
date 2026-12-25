"""Set BITCOIND to a local bitcoind executable to run the isolated regtest."""
import multiprocessing
import os
from pathlib import Path
from queue import Queue
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import address_search
import diagnostics
import global_mod as g
import interface
import process
import rpc
import spend_search
from logview import LogView
from anycoinrpc.authproxy import JSONRPCException


@unittest.skipUnless(os.environ.get('BITCOIND'), 'set BITCOIND to run a local regtest')
class Regtest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='coind-regtest-')
        self.addCleanup(directory.cleanup)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        args = [os.environ['BITCOIND'], '-regtest', '-datadir=' + directory.name,
                '-server=1', '-nosettings', '-rpcbind=127.0.0.1', '-rpcport=' + str(port),
                '-listen=0', '-connect=0', '-dnsseed=0', '-discover=0', '-listenonion=0',
                '-printtoconsole=0', '-fallbackfee=0.0002', '-blockfilterindex=1']
        self.args = args
        self.logfile = Path(directory.name, 'regtest', 'debug.log')
        self.node = subprocess.Popen(args, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.addCleanup(self.stop_node)
        cookie = Path(directory.name, 'regtest', '.cookie')
        for _ in range(150):
            if self.node.poll() is not None:
                self.fail('Regtest node exited during startup')
            try:
                user, password = cookie.read_text().strip().split(':', 1)
                self.cfg = dict(rpcuser=user, rpcpassword=password, rpcport=str(port))
                self.client = rpc.init(None, self.cfg)
                self.version = self.client.getnetworkinfo()['version']
                self.assertEqual(self.client.getblockchaininfo()['chain'], 'regtest')
                return
            except (OSError, JSONRPCException):
                if hasattr(self, 'client'):
                    self.client.close()
                time.sleep(0.1)
        self.fail('Regtest node did not start')

    def stop_node(self):
        if self.node.poll() is None:
            try:
                self.client.stop()
                self.client.close()
            except (AttributeError, OSError, JSONRPCException):
                self.node.terminate()
            self.node.wait(timeout=45)

    def test_debug_during_restart(self):
        requests, events = multiprocessing.Queue(), multiprocessing.Queue()
        # Use fixed RPC credentials for this restart test. Regtest cookies rotate.
        self.stop_node()
        user, password = 'regtest', os.urandom(16).hex()
        cfg = dict(self.cfg, rpcuser=user, rpcpassword=password, disablewallet='1')
        worker = multiprocessing.Process(target=rpc.loop, args=(events, requests, cfg, 'BTC'))
        worker.start()

        def wait_for(key, online=None):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                event = events.get(timeout=max(0.1, deadline - time.monotonic()))
                self.assertNotIn('stop', event)
                if key in event and (online is None or event[key]['online'] == online):
                    return event[key]
            self.fail('Timed out waiting for ' + key)

        def restart(manual=False):
            args = self.args + ['-rpcuser=' + user, '-rpcpassword=' + password]
            self.node = subprocess.Popen(args, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.client = rpc.init(None, cfg)
            for _ in range(150):
                try:
                    self.client.getnetworkinfo()
                    break
                except (OSError, JSONRPCException):
                    self.client.close()
                    time.sleep(0.1)
            if manual:
                requests.put({'reconnect': True})
            return wait_for('connection', True)['session']

        try:
            wait_for('connection', False)
            reader = LogView(self.logfile)
            reader.poll(True)
            while reader.scan:
                reader.poll()
            self.assertTrue(reader.rows)
            session = restart(manual=True)
            requests.put({'session': session, 'request': 'diagnostics'})
            data = wait_for('diagnostics')
            self.assertEqual(data['getblockchaininfo']['chain'], 'regtest')
            self.assertEqual(Path(data['logpath']).resolve(), self.logfile.resolve())
            settings = diagnostics.options(dict(cfg, datadir=str(self.logfile.parent.parent / 'other')))
            rows = diagnostics.host_rows(settings, {}, logpath=data['logpath'], chain='regtest')
            self.assertIn('Blocks path   %s' % (self.logfile.parent / 'blocks').resolve(), rows)
            self.assertIn('basic block filter index', data['getindexinfo'])
            self.assertGreaterEqual(data['uptime'], 0)
            self.stop_node()
            wait_for('connection', False)
            self.assertGreater(restart(), session)
        finally:
            requests.put({'stop': True})
            worker.join(timeout=5)
            if worker.is_alive():
                worker.terminate()
                worker.join()
            requests.close()
            events.close()

    def test_address_search_in_mempool_and_blocks_without_txindex(self):
        if self.version < 290000:
            self.skipTest('getdescriptoractivity requires Core 29 or newer')
        node = self.client
        node.createwallet('mining')
        source = node.getnewaddress()
        other = node.getnewaddress()
        first = node.generatetoaddress(1, source)[0]
        coinbase = node.getblock(first)['tx'][0]
        point = dict(txid=coinbase, vout=0, blockhash=first, script=node.validateaddress(source)['scriptPubKey'])
        node.generatetoaddress(100, other)
        raw = node.createrawtransaction([{'txid': coinbase, 'vout': 0}],
                                        {source: 20, other: 29.9999})
        spend = node.sendrawtransaction(node.signrawtransactionwithwallet(raw)['hex'])

        requests, events = multiprocessing.Queue(), multiprocessing.Queue()
        worker = multiprocessing.Process(target=address_search.loop, args=(events, requests, self.cfg))
        worker.start()
        try:
            for number in (1, 2):
                requests.put({'id': number, 'address': source})
                rows = []
                while True:
                    event = events.get(timeout=20)
                    self.assertEqual(event['address_result'], number)
                    self.assertFalse(event.get('error'), event)
                    rows.extend(event.get('rows', []))
                    if event.get('finished'):
                        break
                self.assertEqual([r['txid'] for r in rows], [spend, coinbase])
                self.assertEqual([r['net'] for r in rows], [-30, 50])
                self.assertEqual(rows[1]['blockhash'], first)
                with patch.object(g, 'coinmode', 'BTC'):
                    child = spend_search.lookup(node, point, lambda *_: None, lambda: None)
                self.assertEqual(child['txid'], spend)
                self.assertEqual(child['_navigation']['focus_input'], 0)
                self.assertIn('time', rows[1])
                if number == 1:
                    self.assertIsNone(rows[0]['height'])
                    mined = node.generatetoaddress(1, other)[0]
                else:
                    self.assertEqual(rows[0]['blockhash'], mined)
                    self.assertEqual(rpc.transaction(node, rows[0], self.version)['txid'], spend)
        finally:
            requests.put(None)
            worker.join(timeout=5)
            if worker.is_alive():
                worker.terminate()
                worker.join()
            requests.close()
            events.close()
        self.assertEqual(worker.exitcode, 0)

    def test_sendall_to_own_address_before_and_after_confirmation(self):
        if self.version < 240000:
            self.skipTest('sendall requires Core 24 or newer')
        node = self.client
        node.createwallet('miner')
        mining = node.getnewaddress()
        node.generatetoaddress(102, mining)
        node.createwallet('receiver')
        miner = rpc.init(None, dict(self.cfg, rpcwallet='miner'))
        receiver = rpc.init(None, dict(self.cfg, rpcwallet='receiver'))
        self.addCleanup(miner.close)
        self.addCleanup(receiver.close)
        a, b, destination = [receiver.getnewaddress(label) for label in ('A', 'B', 'New')]
        funding = miner.sendmany('', {a: 1, b: 2})
        miner.generatetoaddress(1, mining)
        txid = receiver.sendall([destination], 6, 'economical')['txid']
        fee = receiver.gettransaction(txid)['fee']
        self.assertLess(fee, 0)
        cache, events = {}, Queue()
        state = interface.init_state()
        for confirmations in (0, 1):
            if confirmations:
                miner.generatetoaddress(1, mining)
            for request in ('listsinceblock', 'listreceivedbyaddress'):
                rpc.handle_request(receiver, events, request, self.version, 0, cache)
            with patch.multiple(g, coin_unit='BTC', x=79):
                process.queue(state, None, events)
            data = state['wallet']
            transfer, = [e for e in data['transactions'] if e['txid'] == txid]
            self.assertEqual(transfer['category'], 'self-transfer')
            self.assertEqual(transfer['counts'], (2, 1))
            self.assertEqual(transfer['confirmations'], confirmations)
            self.assertEqual(transfer['delta'], fee)
            self.assertEqual(transfer['moved'], 3 + fee)
            self.assertEqual(transfer['cumulative_balance'], 3 + fee)
            self.assertEqual(transfer['address'], destination)
            balances = {e['address']: e['amount'] - e['amount_out'] for e in data['addresses']}
            self.assertEqual(balances, {a: 0, b: 0, destination: 3 + fee})
            self.assertEqual(sum(balances.values()), receiver.getbalance('*', 0))
            history = {e['address']: e['activity'] for e in data['addresses']}
            self.assertEqual([(r['txid'], r['net']) for r in history[a]], [(txid, -1), (funding, 1)])
            self.assertEqual(history[a][0]['confirmations'], confirmations)
            self.assertEqual(history[b][0]['net'], -2)
            self.assertEqual(history[destination][0]['net'], 3 + fee)

        # Two own destinations plus change. The change is an output, but not
        # part of the explicit transfer amount. The fee still applies only once.
        split = receiver.sendmany('', {a: 0.25, b: 0.75})
        split_fee = receiver.gettransaction(split)['fee']
        for request in ('listsinceblock', 'listreceivedbyaddress'):
            rpc.handle_request(receiver, events, request, self.version, 0, cache)
        with patch.multiple(g, coin_unit='BTC', x=79):
            process.queue(state, None, events)
        data = state['wallet']
        transfer, = [e for e in data['transactions'] if e['txid'] == split]
        self.assertEqual(transfer['counts'], (1, 3))
        self.assertEqual(transfer['moved'], 1)
        self.assertEqual(transfer['delta'], split_fee)
        self.assertEqual(transfer['cumulative_balance'], 3 + fee + split_fee)
        balances = {e['address']: e['amount'] - e['amount_out'] for e in data['addresses']}
        self.assertEqual((balances[a], balances[b], balances[destination]), (0.25, 0.75, 0))
        history = {e['address']: e['activity'] for e in data['addresses']}
        self.assertEqual([(r['txid'], r['net']) for r in history[a]],
                         [(split, 0.25), (txid, -1), (funding, 1)])
        self.assertEqual(history[destination][0]['net'], -(3 + fee))

    def test_wallet_and_block_explorer(self):
        # Exercise the actual worker at height zero, before any wallet exists.
        incoming, outgoing = multiprocessing.Queue(), multiprocessing.Queue()
        incoming.put({'stop': True})
        worker = multiprocessing.Process(target=rpc.loop, args=(outgoing, incoming, self.cfg, 'BTC'))
        worker.start()
        events = {}
        try:
            while 'estimatefee' not in events and 'stop' not in events:
                events.update(outgoing.get(timeout=15))
        finally:
            worker.join(timeout=15)
            if worker.is_alive():
                worker.terminate()
                worker.join()
            incoming.close()
            outgoing.close()
        self.assertEqual(worker.exitcode, 0)
        self.assertNotIn('stop', events)
        self.assertIn('wallet_unavailable', events)
        self.assertEqual(events['getblock']['height'], 0)

        self.client.createwallet('sender', False, False, 'test-passphrase')
        address = self.client.getnewaddress('mining', 'bech32m')
        self.client.generatetoaddress(101, address)
        self.assertEqual(rpc.balances(self.client, self.version)['getbalance'], 50)
        self.client.createwallet('watch only', True, True)
        sender = rpc.init(None, dict(self.cfg, rpcwallet='sender'))
        watch = rpc.init(None, dict(self.cfg, rpcwallet='watch only'))
        self.addCleanup(sender.close)
        self.addCleanup(watch.close)
        dest = sender.getnewaddress('recipient', 'bech32m')
        rpc.import_address(watch, dict(address=dest, account='recipient', rescan=False), self.version)
        self.assertEqual(watch.listreceivedbyaddress(0, True)[0]['label'], 'recipient')

        payment = dict(address=dest, amount='1.00000000', comment='test', comment_to='')
        if self.version >= 310000:
            payment['fee_rate'] = '0.00002345'
        else:
            self.assertTrue(sender.settxfee('0.00002345'))
        out = Queue()
        rpc.handle_request(sender, out, {'walletpassphrase': 'test-passphrase',
                                         'sendtoaddress': payment}, self.version, 101)
        txid = out.get_nowait()['sendtoaddress']
        self.assertEqual(sender.getwalletinfo()['unlocked_until'], 0)
        self.assertIn(txid, sender.getrawmempool())
        self.assertEqual(rpc.balances(watch, self.version)['getunconfirmedbalance'], 1)
        blockhash = sender.generatetoaddress(1, address)[0]
        self.assertEqual(rpc.balances(watch, self.version)['getbalance'], 1)
        request = dict(txid=txid, blockhash=blockhash, verbose=True)
        tx = rpc.transaction(sender, request, self.version)
        self.assertEqual(tx['txid'], txid)
        if self.version >= 250000:
            self.assertEqual(tx['total_inputs'], 50)
