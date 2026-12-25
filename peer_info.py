"""Format getpeerinfo fields without modifying the daemon's response."""
from collections import Counter
import ipaddress
import time

import diagnostics
import global_mod as g


NETWORKS = ('IPv4', 'IPv6', 'Tor', 'I2P', 'CJDNS', 'Other')
_NAMES = {name.lower(): name for name in NETWORKS}
_NAMES['onion'] = 'Tor'


def network(peer):
    # An inbound onion connection can have a loopback address. Only Core
    # knows which listener accepted it, so prefer its explicit network tag.
    if peer.get('network'):
        return _NAMES.get(peer['network'].lower(), 'Other')
    address = (peer.get('addr') or '').lower()
    if address.startswith('['):
        address = address[1:].partition(']')[0]
    elif address.count(':') == 1:
        address = address.partition(':')[0]
    if address.endswith('.onion'):
        return 'Tor'
    if address.endswith('.i2p'):
        return 'I2P'
    try:
        return 'IPv%d' % ipaddress.ip_address(address).version
    except ValueError:
        return 'Other'


def direction(peer):
    if peer.get('inbound') is not None:
        return 'Inbound' if peer['inbound'] else 'Outbound'
    if peer.get('connection_type'):
        return 'Inbound' if peer['connection_type'] == 'inbound' else 'Outbound'
    return '-'


def network_counts(peers):
    """Keep the main networks visible even when they have no connections."""
    groups = {name: Counter() for name in NETWORKS}
    for peer in peers:
        groups[network(peer)][direction(peer)] += 1
    return {name: counts for name, counts in groups.items()
            if counts or name in ('IPv4', 'IPv6', 'Tor')}


def identity(peer):
    if peer.get('id') is not None:
        return peer['id']
    return peer.get('addr'), peer.get('conntime')


def _headers(value):
    return str(value) if value is not None and value >= 0 else '-'


def _size(value, detail=False):
    if value is None:
        return '-'
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if value < 1024 or unit == 'TiB':
            if unit == 'B':
                return '%d B' % value
            if detail:
                return '%.2f %s' % (value, unit)
            return ('%.1f %s' if value < 10 else '%.0f %s') % (value, unit)
        value /= 1024


def _ping(seconds):
    if seconds is None or seconds < 0:
        return '-'
    if seconds >= 10:
        return '%.1f s' % seconds
    return '%.0f ms' % (seconds * 1000)


def duration(since, now):
    if not since:
        return '-'
    value = diagnostics.duration(max(0, now - since))
    return value[3:] if value.startswith('0d ') else value


def _ago(timestamp, now):
    if not timestamp:
        return '-'
    seconds = max(0, int(now - timestamp))
    for unit, period in (('day', 86400), ('hour', 3600), ('minute', 60), ('second', 1)):
        if seconds >= period or period == 1:
            count = seconds // period
            return '%d %s%s ago' % (count, unit, '' if count == 1 else 's')


def _since(timestamp):
    if timestamp:
        try:
            return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(timestamp))
        except (ValueError, OverflowError, OSError):
            pass
    return '-'


def _fee(rate):
    if rate is None:
        return '-'
    if (g.coinmode or g.get_default_coinmode()) == 'BTC':
        return '%.2f sat/vB' % (rate * 100000)
    return '%.8f %s/kB' % (rate, g.coin_unit or g.coinmode)


def columns(peer, now):
    client = (peer.get('subver') or '').strip('/').replace('Satoshi:', 'Sat')
    net, side = network(peer), direction(peer)
    hidden = net == 'Tor' and side == 'Inbound'
    return {
        'ID': str(peer['id']) if peer.get('id') is not None else '-',
        'Dir': side.replace('bound', ''),
        'Net': net,
        'Address': '(hidden)' if hidden else peer.get('addr') or '-',
        'Client': client or '-',
        'Recv': _size(peer.get('bytesrecv')),
        'Sent': _size(peer.get('bytessent')),
        'Ping': _ping(peer.get('pingtime')),
        'Duration': duration(peer.get('conntime'), now),
        'Headers': _headers(peer.get('synced_headers')),
    }


def details(peer, now):
    """Yield section headings and labelled values for the detail view."""
    kind = peer.get('connection_type') or ('sync node' if peer.get('syncnode') else '')
    transport = peer.get('transport_protocol_type') or '-'
    net, side = network(peer), direction(peer)
    yield 'Connection', None
    yield 'Network', net
    yield 'Direction', side
    yield 'Connection type', kind.replace('outbound-', '').replace('-', ' ').capitalize() or '-'
    if net == 'Tor' and side == 'Inbound':
        yield 'Address', 'Hidden by Tor'
        yield 'Tor connection', peer.get('addr') or '-'
    else:
        yield 'Address', peer.get('addr') or '-'
    yield 'Connected since', _since(peer.get('conntime'))
    yield 'Duration', duration(peer.get('conntime'), now)
    yield 'Transport', {'v2': 'v2 (encrypted)', 'v1': 'v1 (plaintext)'}.get(transport, transport)

    yield 'Software', None
    yield 'Client', peer.get('subver') or '-'
    yield 'Protocol', str(peer.get('version') or '-')
    yield 'Services', ', '.join(peer.get('servicesnames') or []) or peer.get('services') or '-'
    permissions = peer.get('permissions')
    yield 'Permissions', (', '.join(permissions) or 'None') if permissions is not None else '-'

    yield 'Traffic', None
    yield 'Received', _size(peer.get('bytesrecv'), detail=True)
    yield 'Sent', _size(peer.get('bytessent'), detail=True)
    yield 'Last received', _ago(peer.get('lastrecv'), now)
    yield 'Last sent', _ago(peer.get('lastsend'), now)
    yield 'Ping', _ping(peer.get('pingtime'))
    yield 'Minimum ping', _ping(peer.get('minping'))
    offset = peer.get('timeoffset')
    yield 'Time offset', '%+d s' % offset if offset is not None else '-'

    yield 'Blockchain', None
    yield 'Common headers', _headers(peer.get('synced_headers'))
    yield 'Common blocks', _headers(peer.get('synced_blocks'))
    blocks = peer.get('inflight')
    yield 'Blocks in flight', (', '.join(map(str, blocks)) or 'None') if blocks is not None else '-'
    yield 'Last block', _ago(peer.get('last_block'), now)
    yield 'Last transaction', _ago(peer.get('last_transaction'), now)
    yield 'Transaction relay', {True: 'Yes', False: 'No'}.get(peer.get('relaytxes'), '-')
    yield 'Minimum fee', _fee(peer.get('minfeefilter'))
