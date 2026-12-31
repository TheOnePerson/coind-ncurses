import json
import unittest
from decimal import Decimal
from queue import Queue
from unittest.mock import ANY, Mock, call, patch

import global_mod as g
import getstr
import interface
import monitor
import process
import rpc
import tx
import wallet
from anycoinrpc.authproxy import AuthServiceProxy, JSONRPCException


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.node = Mock()
        self.out = Queue()

    def test_proxy_distinguishes_null_from_rpc_error(self):
        self.assertIsNone(AuthServiceProxy._result({'error': None, 'result': None}))
        self.assertEqual(AuthServiceProxy._result({'result': 0}), 0)
        error = {'code': -32601, 'message': 'Method not found'}
        for response in ({'result': None, 'error': error}, {'error': error}):
            with self.assertRaises(JSONRPCException) as raised:
                AuthServiceProxy._result(response)
            self.assertEqual(raised.exception.code, -32601)

    def test_wallet_endpoint_and_named_parameters(self):
        conn = Mock()
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"result":"txid","error":null}'
        with patch('anycoinrpc.authproxy.httplib.HTTPConnection', return_value=conn):
            client = rpc.init(self.out, dict(rpcuser='user', rpcpassword='p#/ss',
                                             rpcport='8332', rpcwallet='test wallet/a'))
            client.sendtoaddress(address='recipient', amount='1', fee_rate='2.345')
        method, path, body, headers = conn.request.call_args.args
        self.assertEqual((method, path), ('POST', '/wallet/test%20wallet%2Fa'))
        self.assertEqual(json.loads(body)['params']['fee_rate'], '2.345')
        self.assertEqual(headers['Authorization'], b'Basic dXNlcjpwIy9zcw==')

    def test_balance_preserves_one_confirmation(self):
        self.node.getbalance.return_value = 2
        self.node.getbalances.return_value = {'mine': {'trusted': 3, 'untrusted_pending': 1}}
        for version in (230200, 320100):
            self.assertEqual(rpc.balances(self.node, version),
                             {'getbalance': 2, 'getunconfirmedbalance': 1})
        self.assertEqual(self.node.getbalance.call_args_list, [call('*', 1, True), call('*', 1)])
        self.node.getunconfirmedbalance.assert_not_called()

    def test_wallet_queries_omit_obsolete_arguments(self):
        self.node.listsinceblock.return_value = {'transactions': []}
        self.node.listreceivedbyaddress.return_value = []
        for version in (230200, 320100):
            rpc.handle_request(self.node, self.out, 'listsinceblock', version, 0)
            rpc.handle_request(self.node, self.out, 'listreceivedbyaddress', version, 0)
        self.assertEqual(self.node.listsinceblock.call_args_list, [call('', 1, True), call()])
        self.assertEqual(self.node.listreceivedbyaddress.call_args_list, [call(0, True, True), call(0, True)])

    def test_descriptor_import_and_nested_error(self):
        self.node.getwalletinfo.return_value = {'descriptors': True, 'private_keys_enabled': False}
        self.node.getdescriptorinfo.return_value = {'descriptor': 'addr(test)#checksum'}
        request = dict(address='test', account='label', rescan=False)
        self.node.importdescriptors.return_value = [{'success': True}]
        rpc.import_address(self.node, request, 320100)
        self.node.getdescriptorinfo.assert_called_once_with('addr(test)')
        self.node.importdescriptors.assert_called_once_with(
            [{'desc': 'addr(test)#checksum', 'label': 'label', 'timestamp': 'now'}])
        self.node.importdescriptors.return_value = [
            {'success': False, 'error': {'code': -4, 'message': 'import failed'}}]
        with self.assertRaisesRegex(JSONRPCException, 'import failed'):
            rpc.import_address(self.node, dict(request, rescan=True), 230200)
        self.assertEqual(self.node.importdescriptors.call_args.args[0][0]['timestamp'], 0)
        self.node.importaddress.assert_not_called()

    def test_legacy_and_fork_wallets(self):
        self.node.getwalletinfo.return_value = {'descriptors': False}
        for version in (0, 230200):
            rpc.import_address(self.node, dict(address='test', account='old', rescan=True), version)
            self.node.importaddress.assert_called_with('test', 'old', True)
        self.node.getunconfirmedbalance.return_value = Decimal('0.5')
        self.assertEqual(rpc.balances(self.node, 0)['getunconfirmedbalance'], Decimal('0.5'))
        self.node.getbalances.assert_not_called()

    def test_unavailable_estimate_does_not_disable_smart_fees(self):
        self.node.estimatesmartfee.side_effect = [
            {'errors': ['Insufficient data'], 'blocks': 0}, {'feerate': Decimal('0.00002'), 'blocks': 3}]
        self.assertEqual(rpc.estimate_fees(self.node, 320100),
                         [{'blocks': 3, 'value': Decimal('0.00002')}])
        self.node.estimatefee.assert_not_called()

    def test_fee_units_and_automatic_fee(self):
        request = dict(address='destination', amount='0.50000000', comment='', comment_to='')
        rpc.sendtoaddress(self.node, dict(request, fee_rate=Decimal('0.00002345')))
        self.node.sendtoaddress.assert_called_once_with(fee_rate='2.345', **request)
        rpc.sendtoaddress(self.node, dict(request, fee_rate=0))
        self.node.sendtoaddress.assert_called_with('destination', '0.50000000', '', '')
        self.assertIsNone(wallet.read_amount('0.000000001'))
        self.assertIsNone(wallet.read_amount('nan'))
        self.assertEqual(wallet.read_amount('0.00000001'), Decimal('1e-8'))

    def test_unlock_failure_never_sends_and_failed_send_relocks(self):
        request = {'walletpassphrase': 'test', 'sendtoaddress':
                   dict(address='destination', amount='1', comment='', comment_to='')}
        error = JSONRPCException({'code': -14, 'message': 'incorrect passphrase'})
        self.node.walletpassphrase.side_effect = error
        with self.assertRaises(JSONRPCException):
            rpc.handle_request(self.node, self.out, request, 320100, 0)
        self.node.sendtoaddress.assert_not_called()
        self.node.walletpassphrase.side_effect = None
        self.node.sendtoaddress.side_effect = JSONRPCException({'code': -6, 'message': 'insufficient funds'})
        with self.assertRaises(JSONRPCException):
            rpc.handle_request(self.node, self.out, request, 320100, 0)
        self.node.walletlock.assert_called_once_with()
        self.assertTrue(self.out.empty())

    def test_block_lookup_and_prevouts(self):
        self.node.getrawtransaction.return_value = {
            'txid': 'tx', 'size': 100, 'vin': [{'txid': 'parent', 'vout': 0, 'prevout': {'value': 2}}],
            'vout': [{'n': 0, 'value': 1}], 'confirmations': 1}
        self.node.gettxout.return_value = None
        result = rpc.transaction(self.node, dict(txid='tx', blockhash='block', verbose=True), 320100)
        self.node.getrawtransaction.assert_called_once_with('tx', 2, 'block')
        self.assertEqual(result['total_inputs'], 2)
        self.assertEqual(result['vout'][0]['spent'], 'confirmed')
        rpc.raw_transaction(self.node, 'tx', 230200, 'block', verbose=True)
        self.node.getrawtransaction.assert_called_with('tx', 1, 'block')

    def test_transaction_reuses_height_only_for_the_matching_block(self):
        data = dict(txid='tx', size=100, vin=[{'coinbase': '00'}], vout=[],
                    blockhash='mined', confirmations=2)
        request = dict(txid='tx', blockhash='mined', blockheight=41)
        self.node.getrawtransaction.return_value = dict(data)
        self.assertEqual(rpc.transaction(self.node, request, 320100)['blockheight'], 41)
        self.node.getrawtransaction.return_value = dict(data, height=42)
        self.assertEqual(rpc.transaction(self.node, {'txid': 'tx'}, 0)['blockheight'], 42)
        self.node.getrawtransaction.return_value = dict(data, confirmations=0)
        self.assertNotIn('blockheight', rpc.transaction(self.node, request, 320100))
        self.node.getblockheader.assert_not_called()

        self.node.getrawtransaction.return_value = dict(data, blockhash='replacement')
        self.node.getblockheader.return_value = {'height': 43}
        self.assertEqual(rpc.transaction(self.node, request, 0)['blockheight'], 43)
        self.node.getblockheader.assert_called_once_with('replacement')

    def test_unavailable_header_does_not_hide_transaction(self):
        self.node.getrawtransaction.return_value = dict(txid='tx', size=100, vin=[{'coinbase': '00'}],
                                                        vout=[], blockhash='block', confirmations=3)
        self.node.getblockheader.side_effect = JSONRPCException(dict(code=-32601, message='unsupported'))
        rpc.handle_request(self.node, self.out, {'txid': 'tx'}, 0, 100)
        state = dict(interface.init_state(), mininginfo={'blocks': 100})
        process.txid(self.out.get_nowait(), state, None, None)
        self.assertEqual(state['tx']['blockheight'], 98)
        # A new tip between the mining info poll and transaction lookup can
        # make the fallback stale. The block fetched by hash settles the height.
        process.getblock(dict(getblock=dict(height=99, hash='block', queried=True), focus_txid='tx'),
                         state, None)
        self.assertEqual(state['tx']['blockheight'], 99)

    def test_wallet_entry_without_address_and_modern_scripts(self):
        state = interface.init_state()
        entry = dict(txid='test', time=1, category='send', confirmations=1, amount=0)
        with patch.object(g, 'x', 80), patch.object(g, 'coin_unit', 'BTC'):
            process.listsinceblock({'listsinceblock': {'transactions': [entry]}}, state, None, None)
        self.assertEqual(state['wallet']['csv_data'][0]['Address'], '')
        self.assertEqual(tx.output_destination({'address': 'bc1p...', 'asm': 'OP_1'}), 'bc1p...')
        self.assertEqual(tx.output_destination({'type': 'pubkeyhash', 'addresses': ['old']}), 'old')
        self.assertEqual(tx.output_destination({'asm': 'OP_RETURN'}), 'OP_RETURN')

    @patch.object(process, 'unidecode', None)
    def test_wallet_display_without_unidecode(self):
        state = interface.init_state()
        entry = dict(txid='test', time=1, category='receive', confirmations=1, amount=1,
                     address='addr', label='Straße', comment='Café', to='Müller')
        with patch.multiple(g, x=79, coin_unit='BTC'):
            process.listsinceblock({'listsinceblock': {'transactions': [entry], 'verbose': 1}},
                                   state, None, None)
            process.listreceivedbyaddress({'listreceivedbyaddress': [dict(entry, txids=['test'])]},
                                          state, None, None)
        wallet = state['wallet']
        self.assertIn('Cafe', wallet['view_string'][3])
        self.assertTrue(wallet['view_string'][3].endswith(' To: Muller'))
        self.assertEqual(wallet['addresses_view_string'][2], ' Strasse')
        self.assertEqual(wallet['csv_data'][0]['Label'], 'Straße')
        self.assertEqual(entry['comment'], 'Café')

    @patch('curses.color_pair', return_value=0)
    @patch('curses.newwin')
    def test_home_handles_old_and_new_warnings(self, newwin, color_pair):
        screen = newwin.return_value
        screen.getmaxyx.return_value = (23, 80)
        with patch.multiple(g, coinmode='BTC', rpc_deamon='bitcoind', coin_unit='BTC',
                            x=80, y=24, testnet=False):
            for version, warnings, expected in ((230200, 'old', 'old'), (320100, ['a', 'b'], 'a | b')):
                state = dict(interface.init_state(), mode='home', testnet=0)
                process.getnetworkinfo({'getnetworkinfo': {'version': version}}, state, screen, None)
                self.assertEqual(state['per_tx_fee'], version == 320100)
                state['mininginfo'] = dict(blocks=1, difficulty=1, warnings=warnings)
                monitor.draw_window(state, screen, None)
                screen.addstr.assert_any_call(22, 1, expected, ANY)

    @patch('curses.color_pair', return_value=0)
    @patch('wallet.draw_window')
    @patch('getstr.UserInput')
    def test_fee_key_and_send_confirmation(self, user_input, draw, color_pair):
        ui = user_input.return_value
        ui._y = 10
        ui.continue_yesno.return_value = True
        address = 'bc1p' + 'q' * 58
        state = dict(per_tx_fee=True, wallet={'mode': 'settxfee'})
        with patch.multiple(g, coinmode='BTC', coin_unit='BTC', testnet=False, x=79, y=24):
            ui.getstr.side_effect = ['0.00002345', '0.1', address, '', '']
            wallet.draw_fee_input_window(state, None, self.out)
            self.assertTrue(self.out.empty())
            wallet.draw_send_coins_window(state, None, self.out)
            sent = self.out.get_nowait()['sendtoaddress']
            self.assertEqual(sent['fee_rate'], Decimal('0.00002345'))
            self.assertEqual(sent['amount'], '0.10000000')
            self.assertEqual(sent['address'], address)
            ui.getstr.side_effect = ['0', '0.1', address, '', '']
            wallet.draw_fee_input_window(state, None, self.out)
            wallet.draw_send_coins_window(state, None, self.out)
            self.assertNotIn('fee_rate', self.out.get_nowait()['sendtoaddress'])

    @patch('curses.color_pair', return_value=0)
    @patch('curses.curs_set')
    @patch('curses.newwin')
    def test_long_input_scrolls_without_truncating(self, newwin, cursor, color_pair):
        value = 'a' * 89
        newwin.return_value.getch.side_effect = list(map(ord, value + 'x')) + [127, 10]
        with patch.object(g, 'x', 79):
            self.assertEqual(getstr.getstr(93, 2, 1), value)
        newwin.assert_called_once_with(1, 78, 2, 1)


if __name__ == '__main__':
    unittest.main()
