import json
import unittest
from decimal import Decimal
from queue import Queue
from unittest.mock import Mock, call, patch

from anycoinrpc.authproxy import JSONRPCException
from console_commands import command_names, complete_command, prepare_request
import console
import global_mod as g
import interface
import process
import rpc


class ConsoleCommandTests(unittest.TestCase):
    def setUp(self):
        self.node = Mock()
        self.events = Queue()
        self.state = interface.init_state()

    def dispatch(self, request):
        rpc.handle_request(self.node, self.events, request, 320100, 0)
        process.queue(self.state, None, self.events)
        return self.state['console']

    @patch('curses.color_pair', return_value=0)
    @patch('curses.newwin')
    def test_console_displays_help_as_plain_text(self, newwin, color_pair):
        commands = ['== Blockchain ==', 'getbestblockhash', 'getblock "blockhash" ( verbosity )',
                    'getblockchaininfo', 'getblockcount', '', '== Wallet ==', 'getwalletinfo']
        details = ['getblock "blockhash" ( verbosity )', '', "  The block's hash."]
        self.node.help.side_effect = ['\n'.join(commands) + '\n', '\\n'.join(details)]
        self.dispatch({'consolecommand': 'help'})
        self.dispatch({'consolecommand': 'help getblock'})
        self.state.update(x=79, y=24, testnet=False)
        with patch.multiple(g, x=79, y=24):
            console.draw_buffer(self.state)
        rows = sorted(draw.args[:3] for draw in newwin.return_value.addstr.call_args_list)
        self.assertEqual([text for y, x, text in rows],
                         ['>> help'] + commands + ['>> help getblock'] + details)

    def test_node_help_populates_completions_without_polluting_history(self):
        self.node.getnetworkinfo.return_value = {'version': 320100}
        self.node.help.return_value = ('== Wallet ==\n\ngetwalletinfo\n'
                                      '== Other ==\ncustommethod "name" ( flag )\ngetwalletinfo\n')
        incoming = Queue()
        incoming.put({'stop': True})
        with patch('rpc.init', return_value=self.node), patch('rpc.update', return_value=0):
            rpc.loop(self.events, incoming, {})
        self.state['mode'] = 'console'
        process.queue(self.state, None, self.events)
        self.node.help.assert_called_once_with()
        self.assertEqual(self.state['console']['commands'], ['custommethod', 'getwalletinfo'])
        self.assertEqual(self.state['console']['cbuffer'], [])

    def test_no_help_permission_does_not_stop_worker(self):
        self.node.getnetworkinfo.return_value = {'version': 320100}
        self.node.help.side_effect = JSONRPCException({'code': 403, 'message': 'Denied'})
        incoming = Queue()
        incoming.put({'stop': True})
        with patch('rpc.init', return_value=self.node), patch('rpc.update', return_value=0) as update:
            rpc.loop(self.events, incoming, {})
        update.assert_called_once()
        self.assertEqual(command_names(None), [])

    def test_tab_completes_command_and_help_but_leaves_arguments_alone(self):
        names = command_names('== Blockchain ==\\ngetblockcount\\ngetblockhash height')
        self.assertEqual(complete_command('getb', 4, 0, names), ('getblock', 8))
        self.assertEqual(complete_command('getb', 4, 1, names), ('getblockcount ', 14))
        self.assertEqual(complete_command('getb', 4, 2, names), ('getblockhash ', 13))
        self.assertEqual(complete_command('getb', 4, 3, names), ('getblockcount ', 14))
        self.assertEqual(complete_command('help getblockh', 14, 0, names), ('help getblockhash ', 18))
        self.assertEqual(complete_command('getblockhXYZ 17', 9, 0, names), ('getblockhash 17', 12))
        self.assertEqual(complete_command('other getb', 10, 0, names), ('other getb', 10))
        self.assertEqual(complete_command('unknown', 7, 0, names), ('unknown', 7))

    def test_prompted_secret_is_one_literal_argument_and_history_is_reusable(self):
        template = 'walletpassphrase "($passphrase)" 120'
        secret = '  pÄss "word" \\ ($other)  '
        ask = Mock(return_value=secret)
        self.node.walletpassphrase.return_value = None
        history = self.dispatch(prepare_request(template, ask))
        ask.assert_called_once_with('passphrase')
        self.node.walletpassphrase.assert_called_once_with(secret, 120)
        self.assertEqual(history['cbuffer'], [template])
        self.assertEqual(history['rbuffer'], [None])
        self.dispatch(prepare_request(history['cbuffer'][0], lambda name: '00123'))
        self.node.walletpassphrase.assert_called_with('00123', 120)

    @patch('anycoinrpc.authproxy.httplib.HTTPConnection')
    def test_secret_only_appears_in_rpc_parameters(self, connection):
        http = connection.return_value
        response = http.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"error":null,"result":null}'
        self.node = rpc.init(None, {'rpcuser': 'user', 'rpcpassword': 'test', 'rpcport': '8332'})
        private = 'mÿ "private" value'
        request = prepare_request('walletpassphrase "($passphrase)" 120', lambda _: private)
        with self.assertLogs('BitcoinRPC', level='DEBUG') as logs:
            history = self.dispatch(request)
        payload = json.loads(http.request.call_args.args[2])
        self.assertEqual(payload['method'], 'walletpassphrase')
        self.assertEqual(payload['params'], [private, 120])
        self.assertNotIn(private, repr(history))
        self.assertNotIn(private, str(logs.output))

    def test_automatic_protection_works_even_with_a_plain_queue_request(self):
        self.node.walletpassphrasechange.return_value = None
        history = self.dispatch({'consolecommand': 'walletpassphrasechange "two words" true'})
        self.node.walletpassphrasechange.assert_called_once_with('two words', 'true')
        self.assertEqual(history['cbuffer'], ['walletpassphrasechange "($oldpassphrase)" "($newpassphrase)"'])
        self.assertNotIn('two words', repr(history))
        self.assertNotIn('true', repr(history))

    def test_private_argument_positions_and_quoted_values(self):
        self.node.createwallet.return_value = {'name': 'demo'}
        history = self.dispatch(prepare_request('createwallet "demo" false false "01234"'))
        self.node.createwallet.assert_called_once_with('demo', False, False, '01234')
        self.assertEqual(history['cbuffer'], ['createwallet "demo" false false "($passphrase)"'])
        self.assertNotIn('01234', repr(history))
        request = prepare_request('importprivkey my-private-key "some label" false')
        self.assertNotIn('my-private-key', request['consolecommand'])
        self.assertEqual(request['console_secrets'], {0: 'my-private-key'})

    def test_repeated_label_prompts_once_and_echoed_values_are_hidden(self):
        ask = Mock(side_effect=['secret one', 'secret two'])
        self.node.echo.return_value = {'nested': ['secret one']}
        history = self.dispatch(prepare_request('echo ($a) "($b)" ($a)', ask))
        self.assertEqual(ask.call_args_list, [call('a'), call('b')])
        self.node.echo.assert_called_once_with('secret one', 'secret two', 'secret one')
        self.assertNotIn('secret', repr(history))

    def test_errors_cannot_echo_a_secret_into_the_history(self):
        self.node.encryptwallet.side_effect = JSONRPCException({'code': -8, 'message': 'invalid my-secret'})
        history = self.dispatch(prepare_request('encryptwallet my-secret'))
        self.assertNotIn('my-secret', repr(history))
        self.assertIn('-8', history['rbuffer'][0])

    def test_unmatched_quotes_or_unquoted_passphrase_fragments_never_enter_history(self):
        for line in ('walletpassphrase "not closed', 'walletpassphrase two words 120',
                     'encryptwallet two words', 'walletpassphrase ($missing) 120'):
            with self.subTest(line=line):
                with self.assertRaises(ValueError):
                    prepare_request(line)

    def test_ordinary_rpc_types_and_paths(self):
        command = r'example 15 0.125 false "two words" "007" C:\backups\wallet'
        self.node.example.return_value = 'ok'
        history = self.dispatch(prepare_request(command))
        self.node.example.assert_called_once_with(15, Decimal('0.125'), False,
                                                 'two words', '007', r'C:\backups\wallet')
        self.assertEqual(history['cbuffer'], [command])
        self.assertEqual(history['rbuffer'], ['ok'])

    @patch('anycoinrpc.authproxy.httplib.HTTPConnection')
    def test_single_address_is_an_array_in_the_rpc_payload(self, connection):
        http = connection.return_value
        response = http.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"error":null,"result":[]}'
        self.node = rpc.init(None, {'rpcuser': 'user', 'rpcpassword': 'test', 'rpcport': '8332'})
        address = 'bitcoincash:example'
        for coin, template, destination, expected in (
                ('BCH', 'listunspent 1 9999999 %s', address, [1, 9999999, [address]]),
                ('BTC', 'sendall %s 6 "economical"', 'destination', [['destination'], 6, 'economical'])):
            for form in ('["%s"]', """'["%s"]'""", '''"['%s']"''', '[ "%s" ]'):
                command = template % (form % destination)
                with self.subTest(command=command), patch.object(g, 'coinmode', coin):
                    http.request.reset_mock()
                    history = self.dispatch(prepare_request(command))
                    http.request.assert_called_once()
                    payload = json.loads(http.request.call_args.args[2])
                    self.assertEqual(payload['method'], command.split()[0])
                    self.assertEqual(payload['params'], expected)
                    self.assertEqual(history['cbuffer'][-1], command)

    def test_listunspent_keeps_addresses_and_trailing_arguments_separate(self):
        for addresses, expected in (('[]', []), ('[ "a", "b" ]', ['a', 'b']),
                                    ('''"['a', 'b']"''', ['a', 'b'])):
            with self.subTest(addresses=addresses):
                command = 'listunspent 0 100 %s false {"minimumAmount": 0.00000001}' % addresses
                self.node.listunspent.reset_mock()
                self.dispatch(prepare_request(command))
                self.node.listunspent.assert_called_once_with(
                    0, 100, expected, False, {'minimumAmount': Decimal('0.00000001')})

    def test_multiple_array_parameters_preserve_nested_types_and_spaces(self):
        command = '''createrawtransaction [{"txid": "abc", "vout": 1}] "[{'dest': 0.0123}]" 0 true'''
        self.dispatch(prepare_request(command))
        self.node.createrawtransaction.assert_called_once_with(
            [{'txid': 'abc', 'vout': 1}], [{'dest': Decimal('0.0123')}], 0, True)

    def test_fork_method_accepts_an_array_without_a_builtin_signature(self):
        for array in (r'''["O'Brien", "a ] \"quote\"", [true, null, 0.01]]''',
                      r'''"['O\'Brien', 'a ] \"quote\"', [true, null, 0.01]]"'''):
            with self.subTest(array=array):
                self.node.custommethod.reset_mock()
                self.dispatch(prepare_request('custommethod 7 %s false' % array))
                self.node.custommethod.assert_called_once_with(
                    7, ["O'Brien", 'a ] "quote"', [True, None, Decimal('0.01')]], False)

    def test_array_after_a_json_object_stays_in_position(self):
        self.dispatch(prepare_request('sendmany "" {"dest": 0.01} 1 "" ["dest"]'))
        self.node.sendmany.assert_called_once_with('', {'dest': Decimal('0.01')}, 1, '', ['dest'])

    def test_bracketed_addresses_are_still_strings(self):
        self.dispatch(prepare_request('addnode [::1]:8333 add'))
        self.node.addnode.assert_called_once_with('[::1]:8333', 'add')

    def test_private_arrays_are_hidden_even_when_one_element_is_echoed(self):
        self.node.signrawtransactionwithkey.return_value = {'errors': ['invalid secret-two']}
        command = 'signrawtransactionwithkey hex [ "secret-one", "secret-two" ] []'
        history = self.dispatch(prepare_request(command))
        self.node.signrawtransactionwithkey.assert_called_once_with('hex', ['secret-one', 'secret-two'], [])
        self.assertEqual(history['cbuffer'], ['signrawtransactionwithkey hex "($privkeys)" []'])
        self.assertNotIn('secret-', repr(history))
        self.node.signrawtransactionwithkey.return_value = {'complete': True}
        self.dispatch(prepare_request(history['cbuffer'][0], lambda _: '["secret-three"]'))
        self.node.signrawtransactionwithkey.assert_called_with('hex', ['secret-three'], [])
        self.assertEqual(history['rbuffer'][-1], {'complete': True})
        self.assertNotIn('secret-', repr(history))

    def test_private_array_of_objects_does_not_expose_nested_keys(self):
        self.node.importmulti.return_value = [{'warning': 'invalid secret-key'}]
        command = 'importmulti [{"keys": ["secret-key"], "timestamp": "now"}] {"rescan": false}'
        history = self.dispatch(prepare_request(command))
        self.node.importmulti.assert_called_once_with(
            [{'keys': ['secret-key'], 'timestamp': 'now'}], {'rescan': False})
        self.assertEqual(history['cbuffer'], ['importmulti "($requests)" {"rescan": false}'])
        self.assertNotIn('secret-key', repr(history))

    def test_sendall_preview_keeps_null_fee_rate_and_options_object(self):
        self.node.sendall.return_value = {'psbt': 'test'}
        for options in ("""'{"psbt": true}'""", '{"psbt": true}'):
            with self.subTest(options=options):
                self.node.sendall.reset_mock()
                command = """sendall '["destination"]' 6 "economical" null """ + options
                self.dispatch(prepare_request(command))
                self.node.sendall.assert_called_once_with(['destination'], 6, 'economical', None, {'psbt': True})

    def test_rejects_malformed_json_before_rpc(self):
        for line in ('sendall [destination]', 'sendall {"destination": 1}',
                     'sendall ["destination"] 6 economical null {"psbt":}',
                     'sendall ["destination"] 6 economical null []',
                     'listunspent 1 100 [address]', 'listunspent 1 100 ["a"]suffix',
                     """listunspent 1 100 '["a",]'""", '''listunspent 1 100 "['a'] + ['b']"'''):
            with self.subTest(line=line):
                with self.assertRaises(ValueError):
                    rpc.console_command(self.node, line)
        self.node.sendall.assert_not_called()
        self.node.listunspent.assert_not_called()

    def test_json_looking_passphrases_and_labels_remain_text(self):
        self.node.walletpassphrase.return_value = None
        self.dispatch(prepare_request("""walletpassphrase '["word"]' 120"""))
        self.node.walletpassphrase.assert_called_once_with('["word"]', 120)
        self.node.setlabel.return_value = None
        self.dispatch(prepare_request("""setlabel destination '["label"]'"""))
        self.node.setlabel.assert_called_once_with('destination', '["label"]')


if __name__ == '__main__':
    unittest.main()
