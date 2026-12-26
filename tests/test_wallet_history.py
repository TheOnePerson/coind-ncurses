import unittest
from decimal import Decimal
from queue import Queue
from unittest.mock import Mock, patch

import global_mod as g
import interface
import process
import rpc
import wallet_history
from anycoinrpc.authproxy import JSONRPCException


def payment(txid, category, amount, address, vout=0, **kwargs):
    entry = dict(txid=txid, category=category, amount=Decimal(amount), address=address,
                 vout=vout, time=10, confirmations=1)
    entry.update(kwargs)
    return entry


class WalletHistoryTests(unittest.TestCase):
    def setUp(self):
        self.address = 'bc1p' + 'a' * 58
        self.fee = Decimal('-0.00001605')
        self.send = payment('a' * 64, 'send', '-0.78622163', self.address, fee=self.fee,
                            blockhash='block', comment='My transfer')
        self.receive = payment('a' * 64, 'receive', '0.78622163', self.address)
        self.previous = payment('b' * 64, 'receive', '0.78623768', 'source', confirmations=2)
        self.entries = [self.receive, self.previous, self.send]

    def test_self_transfer_is_one_row_with_fee_and_full_address_but_two_csv_entries(self):
        for verbose in (0, 1):
            state = interface.init_state()
            history = dict(transactions=self.entries[:], counts={'a' * 64: (12, 1)}, verbose=verbose)
            with patch.multiple(g, coin_unit='BTC', x=79):
                process.listsinceblock({'listsinceblock': history}, state, None, None)
            data = state['wallet']
            transfer, previous = data['transactions']
            self.assertEqual(transfer['category'], 'self-transfer')
            self.assertEqual(transfer['blockhash'], 'block')
            self.assertEqual(transfer['delta'], self.fee)
            self.assertEqual(transfer['cumulative_balance'], self.receive['amount'])
            self.assertEqual(previous['cumulative_balance'], self.previous['amount'])
            self.assertEqual(len(data['view_string']), 2 * (4 + verbose))
            self.assertTrue(all(len(line) <= 75 for line in data['view_string']))
            self.assertIn('-0.00001605 BTC', data['view_string'][0])
            self.assertIn('self-transfer  0.78622163 BTC', data['view_string'][2])
            self.assertIn('Fee 0.00001605 BTC', data['view_string'][2])
            self.assertIn('12 in / 1 out', data['view_string'][2])
            self.assertIn(self.address, data['view_string'][3])
            if verbose:
                self.assertIn('My transfer', data['view_string'][4])
            self.assertEqual([e['Type'] for e in data['csv_data']], ['receive', 'send', 'receive'])
            self.assertEqual(self.send['category'], 'send')

    def test_verbose_wallet_details_keep_notes_and_use_available_output_metadata(self):
        receive = dict(self.previous, label='Income', blockheight=981555, blockindex=0)
        send = dict(self.send, comment='Transfer to bitcoin.de', to='Bitcoin.de')
        self.assertEqual(process._wallet_detail(receive, 'BTC', 67),
                         'Label: Income  Block 981555  Tx index 0  Output 0')
        detail = process._wallet_detail(send, 'BTC', 67)
        self.assertIn('Transfer to bitcoin.de  To: Bitcoin.de', detail)
        self.assertIn('Tx fee 0.00001605 BTC', detail)
        self.assertIn('Output 0', process._wallet_detail(self.previous, 'BCH', 67))
        pending = dict(self.previous, confirmations=0, comment=None, to='Bob', vout=2)
        self.assertEqual(process._wallet_detail(pending, 'BCH', 67), 'To: Bob  Unconfirmed  Output 2')
        self.assertIn('Abandoned', process._wallet_detail(dict(pending, abandoned=True), 'BCH', 67))

    def test_verbose_long_notes_remain_on_one_line_and_keep_both_fields(self):
        send = dict(self.send, comment='Note\n\x1b[2J' + 'x'*80, to='Recipient' + 'y'*80)
        detail = process._wallet_detail(send, 'BTC', 67)
        self.assertIn('Note', detail)
        self.assertIn('To: Recipient', detail)
        self.assertTrue(detail.isprintable())
        self.assertLessEqual(len(detail), 67)
        self.assertEqual(send['to'], 'Recipient' + 'y'*80)

    def test_self_transfer_preserves_destination_label_and_credit_metadata(self):
        credit = dict(self.receive, label='Savings', to='My wallet')
        row, = wallet_history.transaction_rows([self.send, credit], {})
        detail = process._wallet_detail(row, 'BTC', 67)
        self.assertIn('Label: Savings', detail)
        self.assertIn('My transfer  To: My wallet', detail)
        self.assertNotIn('label', self.send)

    def test_fee_is_counted_once_for_several_destinations(self):
        another_send = payment('a' * 64, 'send', '-2', 'other', 1, fee=self.fee)
        another_receive = payment('a' * 64, 'receive', '2', 'other', 1)
        combined, = wallet_history.transaction_rows(
            [another_send, self.send, self.receive, another_receive], {})
        self.assertEqual(combined['delta'], self.fee)
        self.assertEqual(combined['moved'], Decimal('2.78622163'))
        self.assertEqual(combined['destinations'], 2)
        self.assertNotIn('address', combined)
        self.assertNotIn('vout', combined)
        # A payment to a third party alongside a wallet output is not internal.
        mixed = wallet_history.transaction_rows([self.send, another_send, self.receive], {})
        self.assertNotIn('self-transfer', [e['category'] for e in mixed])
        self.assertEqual(sum(e['delta'] for e in mixed), -2 + self.fee)
        self.assertEqual({e['cumulative_balance'] for e in mixed}, {-2 + self.fee})
        self.assertFalse(wallet_history.self_transfer([self.send, dict(self.receive, vout=4)]))

    def test_only_active_transactions_change_balances(self):
        ignored = [dict(self.send, txid='lost', confirmations=-2),
                   dict(self.send, txid='abandoned', confirmations=0, abandoned=True),
                   dict(self.receive, txid='old', confirmations=0, replaced_by_txid='new'),
                   dict(self.receive, txid='conflict', confirmations=0, mempoolconflicts=['new']),
                   dict(self.receive, txid='reward', category='immature')]
        rows = wallet_history.transaction_rows([self.previous] + ignored, {})
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]['cumulative_balance'], self.previous['amount'])
        target, = wallet_history.address_totals([{'address': self.address}], ignored, {})
        self.assertEqual((target['amount'], target['amount_out']), (0, 0))

    def test_wallet_debits_match_exact_previous_outputs_including_reused_addresses(self):
        credits = [payment('parent', 'receive', '1', 'A', 1),
                   payment('parent', 'receive', '2', 'A', 2),
                   payment('parent', 'receive', '3', 'B', 3),
                   payment('old', 'receive', '0.25', 'A')]
        details = {'transfer': ((('parent', 1), ('parent', 3), ('old', 0), ('external', 0)), 1)}
        addresses = [{'address': a} for a in ('A', 'B', 'C', 'unused')]
        entries = credits + [payment('transfer', 'receive', '4.24', 'C')]
        a, b, c, unused = wallet_history.address_totals(addresses, entries, details)
        self.assertEqual((a['amount'], a['amount_out']), (Decimal('3.25'), Decimal('1.25')))
        self.assertCountEqual(a['txids'], ['parent', 'old', 'transfer'])
        self.assertEqual({row['txid']: row['net'] for row in a['activity']},
                         {'parent': 3, 'old': Decimal('0.25'), 'transfer': Decimal('-1.25')})
        self.assertEqual((b['amount'], b['amount_out']), (3, 3))
        self.assertEqual((c['amount'], c['amount_out']), (Decimal('4.24'), 0))
        self.assertEqual((unused['amount'], unused['amount_out']), (0, 0))

    def test_address_activity_combines_both_directions_even_when_net_is_zero(self):
        entries = [payment('parent', 'receive', '1.5', 'A', confirmations=2),
                   payment('move', 'send', '-1.5', 'A'),
                   payment('move', 'receive', '1.5', 'A', blockheight=34, blockhash='block34'),
                   payment('next', 'send', '-1', 'B', confirmations=0)]
        details = {'move': ((('parent', 0),), 1), 'next': ((('move', 0),), 1)}
        address, = wallet_history.address_totals([{'address': 'A'}], entries, details)
        self.assertEqual(address['txids'], ['next', 'move', 'parent'])
        self.assertEqual([row['net'] for row in address['activity']], [Decimal('-1.5'), 0, Decimal('1.5')])
        self.assertEqual(address['activity'][1]['blockhash'], 'block34')
        self.assertIsNone(address['activity'][0]['height'])

    def test_address_refresh_reuses_only_immutable_inputs_and_fetches_new_history(self):
        node, events, cache = Mock(), Queue(), {}
        node.listsinceblock.return_value = {'transactions': self.entries}
        node.listreceivedbyaddress.return_value = [{'address': 'source'}, {'address': self.address}]
        node.batch_.return_value = [dict(txid=self.send['txid'], decoded={
            'vin': [{'txid': self.previous['txid'], 'vout': 0}], 'vout': [{}]})]
        rpc.handle_request(node, events, 'listsinceblock', 320100, 1, cache)
        self.assertEqual(events.get()['listsinceblock']['counts'], {self.send['txid']: (1, 1)})
        rpc.handle_request(node, events, 'listreceivedbyaddress', 320100, 1, cache)
        src, dst = events.get()['listreceivedbyaddress']
        self.assertEqual((src['amount_out'], dst['amount_out']), (self.previous['amount'], 0))
        node.listsinceblock.assert_called_with(include_change=True)
        node.batch_.assert_called_once()
        node.listsinceblock.return_value = {'transactions': [self.previous]}
        rpc.handle_request(node, events, 'listreceivedbyaddress', 320100, 1, cache)
        src, dst = events.get()['listreceivedbyaddress']
        self.assertEqual((src['amount_out'], dst['amount']), (0, 0))
        node.getrawtransaction.assert_not_called()

    def test_unavailable_inputs_are_not_reported_as_unspent(self):
        node, events = Mock(), Queue()
        node.listsinceblock.return_value = {'transactions': self.entries}
        node.listreceivedbyaddress.return_value = [{'address': 'source'}]
        unavailable = JSONRPCException({'code': -5, 'message': 'unavailable'})
        node.batch_.side_effect = node.gettransaction.side_effect = unavailable
        rpc.handle_request(node, events, 'listreceivedbyaddress', 320100, 1)
        state = dict(interface.init_state(), wallet={})
        with patch.multiple(g, x=79, coin_unit='BTC'):
            process.queue(state, None, events)
        lines = state['wallet']['addresses_view_string']
        self.assertIn('balance unknown', lines[0])
        self.assertIn('out: unknown', lines[1])

    def test_legacy_wallet_decodes_its_own_transaction(self):
        node = Mock()
        node.gettransaction.return_value = {'hex': '0000'}
        node.decoderawtransaction.return_value = {'vin': [{'txid': 'prev', 'vout': 1}], 'vout': [{}]}
        self.assertEqual(rpc.wallet_details(node, {'tx'}, 0), {'tx': ((('prev', 1),), 1)})
        node.batch_.assert_not_called()
        node.decoderawtransaction.assert_called_once_with('0000')


if __name__ == '__main__':
    unittest.main()
