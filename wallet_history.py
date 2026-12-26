"""Accounting for wallet RPC entries. No display formatting or RPC calls."""
from collections import Counter, defaultdict
from decimal import Decimal


def active(entry):
    """Keep inactive transactions visible without adding them to the balance."""
    if entry['category'] in ('immature', 'orphan') or entry['confirmations'] < 0:
        return False
    return entry['confirmations'] > 0 or not (
        entry.get('abandoned') or entry.get('replaced_by_txid') or entry.get('mempoolconflicts'))


def self_transfer(entries):
    """Every payment output must have a matching credit in the same wallet."""
    sent = Counter()
    received = Counter()
    for entry in entries:
        output = (entry.get('vout'), entry.get('address'))
        if output == (None, None):
            return False
        if entry['category'] == 'send':
            sent[output, -entry['amount']] += 1
        elif entry['category'] == 'receive':
            received[output, entry['amount']] += 1
        else:
            return False
    return bool(sent) and sent == received


def transaction_rows(entries, counts):
    """Group transfers to self, keeping individual ordinary payments and receipts."""
    groups = defaultdict(list)
    for entry in entries:
        groups[entry['txid']].append(entry)

    def order(group):
        tx = group[0]
        return -tx['confirmations'], tx.get('blockindex', 0), tx['time']

    balance = Decimal(0)
    rows = []
    for group in sorted(groups.values(), key=order):
        txid = group[0]['txid']
        # Core repeats the *entire* fee on every sent output of a transaction.
        fee = next((e['fee'] for e in group if 'fee' in e), 0)
        if len(group) > 1 and fee <= 0 and self_transfer(group):
            credits = [e for e in group if e['category'] == 'receive']
            destinations = {e.get('address') for e in credits}
            row = dict(next(e for e in group if e['category'] == 'send'))
            row.update(category='self-transfer', amount=0, moved=sum(e['amount'] for e in credits),
                       fee=fee, counts=counts.get(txid), destinations=len(destinations),
                       involvesWatchonly=any(e.get('involvesWatchonly') for e in group))
            for key in ('comment', 'to'):
                if not row.get(key):
                    row[key] = next((e[key] for e in group if e.get(key)), '')
            # A single destination's address-book label may only be on the credit.
            if len(destinations) > 1:
                row.pop('address', None)
                row.pop('label', None)
                row.pop('account', None)
            elif not row.get('label'):
                row['label'] = next((e.get('label') or e.get('account') for e in credits
                                     if e.get('label') or e.get('account')), '')
            if len(credits) > 1:
                row.pop('vout', None)
            group = [row]

        # No intermediate subtotals between outputs of a single transaction.
        if active(group[0]):
            balance += sum(e['amount'] for e in group) + fee
        for entry in group:
            delta = entry['amount']
            if entry['category'] in ('send', 'self-transfer'):
                delta += fee
                fee = 0
            rows.append(dict(entry, delta=delta, cumulative_balance=balance))
    rows.reverse()
    return rows


def address_totals(addresses, entries, details):
    """Use one wallet history snapshot for credits and the outputs actually spent."""
    credits = defaultdict(list)
    transactions = {}
    for entry in entries:
        if not active(entry):
            continue
        transactions[entry['txid']] = entry
        if entry['category'] in ('receive', 'generate') and entry.get('address'):
            credits[entry['address']].append(entry)

    complete = all(io is not None for io in details.values())
    spent = {point: txid for txid, io in details.items() if io for point in io[0]}
    for item in addresses:
        # listreceivedbyaddress supplies the address book and labels. Its totals
        # at minconf=0 can still include replaced or abandoned payments.
        outputs = credits[item['address']]
        item['amount'] = sum((e['amount'] for e in outputs), Decimal(0))
        item['confirmations'] = min((e['confirmations'] for e in outputs), default=0)
        # A transaction may both spend and credit the same address, even at net zero.
        activity = defaultdict(Decimal)
        amount_out = Decimal(0)
        for output in outputs:
            activity[output['txid']] += output['amount']
            spender = spent.get((output['txid'], output.get('vout')))
            if spender is not None:
                amount_out += output['amount']
                activity[spender] -= output['amount']
        known = complete and (not details or all('vout' in e for e in outputs))
        item['amount_out'] = amount_out if known else None
        item['activity'] = []
        for txid, net in activity.items():
            if txid in transactions:
                tx = transactions[txid]
                item['activity'].append(dict(txid=txid, net=net, time=tx['time'],
                                             confirmations=tx['confirmations'], height=tx.get('blockheight'),
                                             blockhash=tx.get('blockhash')))
        item['activity'].sort(key=lambda row: (row['confirmations'], -row['time']))
        item['txids'] = [row['txid'] for row in item['activity']]
    return addresses
