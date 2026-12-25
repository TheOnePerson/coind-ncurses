"""Read-only node and local host statistics for the Debug status tab."""
from collections import Counter
import ipaddress
import os
from pathlib import Path
import re
import shutil
import sys
import time

import global_mod as g


def log_path(paths):
    """Keep the preferred path for error reporting if no log is readable yet."""
    for path in paths:
        if os.path.isfile(path) and os.access(path, os.R_OK):
            return path
    return paths[0] if paths else None


def _network_dir(chain):
    return {'test': 'testnet3', 'testnet': 'testnet3', 'testnet4': 'testnet4',
            'signet': 'signet', 'regtest': 'regtest'}.get(chain, '')


def options(cfg, logfile=None, journal=None, config=None, blocksdir=None):
    """Keep passwords and other unrelated configuration out of the viewer."""
    host = cfg.get('rpcip', cfg.get('rpcconnect', '127.0.0.1')).strip('[]')
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host.lower() == 'localhost'

    name = g.coin_smallname or 'bitcoin'
    if os.name == 'nt':
        root = Path(os.environ.get('APPDATA', str(Path.home()))) / name.capitalize()
    elif sys.platform == 'darwin':
        root = Path.home() / 'Library/Application Support' / name.capitalize()
    else:
        root = Path.home() / ('.' + name)
    data_base = Path(cfg.get('datadir') or root).expanduser()
    chain = cfg.get('chain', 'main')
    for flag in ('testnet', 'testnet4', 'signet', 'regtest'):
        if cfg.get(flag) == '1':
            chain = flag
    root = data_base / _network_dir(chain)
    config_dir = Path(config).expanduser().parent if config else None

    paths = []
    if logfile and not journal:
        paths.append(Path(logfile).expanduser())
    if local and not journal and cfg.get('nodebuglogfile') != '1' and cfg.get('debuglogfile') != '0':
        paths.append(root / Path(cfg.get('debuglogfile') or 'debug.log').expanduser())
        if config_dir:
            paths.append(config_dir / 'debug.log')
    pidfile = Path(cfg['pid']).expanduser() if cfg.get('pid') else None
    return dict(local=local, datadir=root, data_base=data_base, chain=chain,
                config_dir=config_dir, pidfile=pidfile, path=log_path(paths),
                blocks_base=Path(cfg['blocksdir']).expanduser() if cfg.get('blocksdir') else None,
                blocks_override=Path(blocksdir).expanduser() if blocksdir else None,
                log_paths=paths, unit=journal)


def size(value):
    if value is None:
        return 'n/a'
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if value < 1024 or unit == 'TiB':
            return '%.1f %s' % (value, unit)
        value /= 1024


def duration(seconds):
    if seconds is None:
        return 'n/a'
    days, seconds = divmod(int(seconds), 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return '%dd %02d:%02d:%02d' % (days, hours, minutes, seconds)


def _fields(path):
    return dict(line.split(':', 1) for line in path.read_text().splitlines() if ':' in line)


def _daemon(proc, pidfiles):
    """Only inspect the process identified by a matching local daemon PID file."""
    if not proc.is_dir():
        return None, {}
    for pidfile in dict.fromkeys(pidfiles):
        try:
            if not pidfile.is_file():
                continue
            with pidfile.open() as stream:
                pid = int(stream.read(32).strip())
            directory = proc / str(pid)
            status = _fields(directory / 'status')
            if status.get('Name', '').strip() == g.rpc_deamon:
                return directory, status
        except (OSError, ValueError):
            continue
    return None, {}


_BLOCK_FILE = re.compile(r'blk[0-9]{5,}\.dat')


def _block_folder(path):
    """A blocks/index directory alone is not evidence that the block data lives here."""
    try:
        path = path.resolve(strict=True)
        if (path / 'blk00000.dat').is_file():
            return path
        # Pruned nodes may have removed the earliest block files.
        with os.scandir(path) as entries:
            for entry in entries:
                if _BLOCK_FILE.fullmatch(entry.name) and entry.is_file():
                    return path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _active_blocks(daemon):
    """Core holds a lock on the block directory even between block writes."""
    if daemon is None:
        return None
    try:
        for descriptor in (daemon / 'fd').iterdir():
            try:
                target = Path(os.readlink(descriptor))
            except OSError:
                continue  # Closed between listing and reading the link.
            if target.is_absolute() and (target.name == '.lock' or _BLOCK_FILE.fullmatch(target.name)):
                folder = _block_folder(target.parent)
                if folder:
                    return folder
    except OSError:
        pass  # /proc may restrict access when bitcoind runs as a service.
    return None


def _storage(settings, proc, logpath, chain):
    network = _network_dir(chain or settings.get('chain'))
    data = settings['data_base'] / network if 'data_base' in settings else settings['datadir']
    roots = []
    if logpath and '\0' not in logpath and Path(logpath).is_absolute():
        roots.append(Path(logpath).parent)
    roots.append(data)
    if settings.get('config_dir'):
        roots.append(settings['config_dir'] / network)
    if settings.get('path') and network == _network_dir(settings.get('chain')):
        roots.append(settings['path'].parent)
    roots = list(dict.fromkeys(roots))
    # A default PID from a different network could belong to a second node.
    pidfiles = [root / ((g.rpc_deamon or 'bitcoind') + '.pid') for root in roots]
    if settings.get('pidfile'):
        pidfiles.insert(0, data / settings['pidfile'])
    daemon, status = _daemon(proc, pidfiles)

    override = settings.get('blocks_override')
    if override:
        blocks = _block_folder(override) or _block_folder(override / network / 'blocks')
    else:
        blocks = _active_blocks(daemon)
        if not blocks and settings.get('blocks_base'):
            # Core appends both the network name and "blocks" to -blocksdir.
            blocks = _block_folder(settings['blocks_base'] / network / 'blocks')
        elif not blocks:
            for root in roots:
                blocks = _block_folder(root / 'blocks')
                if blocks:
                    break
    return data, blocks, daemon, status


def _volume_rows(data, blocks):
    shared = False
    try:
        shared = blocks is not None and data.stat().st_dev == blocks.stat().st_dev
    except OSError:
        pass
    if not shared:
        try:
            usage = shutil.disk_usage(data)
            yield 'Data volume   %s free of %s' % (size(usage.free), size(usage.total))
        except OSError:
            yield 'Data volume   n/a  (check datadir)'
    if blocks is None:
        yield 'Blocks volume n/a  (no local block files found, check --blocksdir)'
        return
    yield 'Blocks path   %s' % blocks
    label = 'Data + blocks' if shared else 'Blocks volume'
    try:
        usage = shutil.disk_usage(blocks)
        # Available space may exclude filesystem blocks reserved for root.
        usable = usage.used + usage.free
        percent = ' (%.1f%%)' % (100 * usage.used / usable) if usable else ''
        yield '%-14s%s used%s   %s free   %s total' % (
            label, size(usage.used), percent, size(usage.free), size(usage.total))
    except OSError:
        yield '%-14sn/a  (cannot read filesystem usage)' % label


def host_rows(settings, previous, proc=Path('/proc'),
              sensor=Path('/sys/class/thermal/thermal_zone0/temp'), logpath=None, chain=None):
    if not settings.get('local'):
        return ['Remote RPC. Host metrics unavailable.']
    data, blocks, daemon, status = _storage(settings, proc, logpath, chain)
    rows = list(_volume_rows(data, blocks))
    try:
        cpu = [int(n) for n in (proc / 'stat').read_text().splitlines()[0].split()[1:9]]
        total, idle = sum(cpu), cpu[3] + cpu[4]
        last, last_idle = previous.get('cpu', (total, idle))
        previous['cpu'] = (total, idle)
        if total > last:
            rows.append('CPU usage     %.1f%%' % (100 * (1 - (idle - last_idle) / (total - last))))
    except (OSError, ValueError, IndexError):
        pass
    if hasattr(os, 'getloadavg'):
        try:
            rows.append('Load average  %.2f / %.2f / %.2f  (1 / 5 / 15 min)' % os.getloadavg())
        except OSError:
            pass
    try:
        degrees = int(sensor.read_text()) / 1000
        rows.append('Temperature   %.1f C  (thermal zone 0)' % degrees)
    except (OSError, ValueError):
        pass
    try:
        info = _fields(proc / 'meminfo')
        for label, key, free in (('RAM', 'MemTotal', 'MemAvailable'), ('Swap', 'SwapTotal', 'SwapFree')):
            total = int(info[key].split()[0]) * 1024
            available = int(info[free].split()[0]) * 1024
            rows.append('%-14s%s used of %s' % (label, size(total - available), size(total)))
    except (OSError, ValueError, KeyError, IndexError):
        pass
    try:
        if daemon is not None:
            rss = int(status['VmRSS'].split()[0]) * 1024
            rows.append('Daemon RSS    %s  (PID %s)' % (size(rss), daemon.name))
    except (OSError, ValueError, KeyError, IndexError):
        pass
    return rows


def _flag(value):
    return {None: 'n/a', False: 'no', True: 'yes'}.get(value, 'n/a')


def _bar(fraction):
    fraction = min(1, max(0, fraction))
    full = int(14 * fraction)
    return '[%s%s] %6.2f%%' % ('#' * full, '-' * (14 - full), 100 * fraction)


def index_rows(indexes, blocks):
    if indexes is None:
        yield 'Index information unavailable (getindexinfo)', 5
        return
    names = list(indexes)
    if g.coinmode == 'BTC':
        for name in ('txindex', 'basic block filter index', 'coinstatsindex', 'txospenderindex'):
            if name not in indexes:
                names.append(name)
    if not names:
        yield 'No active indexes', 0
    for name in names:
        label = name.ljust(24)
        if name not in indexes:
            yield label + '  disabled', 0
            continue
        index = indexes[name]
        height = index.get('best_block_height')
        status = 'synced' if index.get('synced') else 'syncing'
        if height is not None and blocks:
            detail = '%s  %s  %s' % (_bar(height / blocks), format(height, ','), status)
        else:
            detail = '%s  height %s' % (status, height if height is not None else 'n/a')
        yield label + '  ' + detail, 1 if index.get('synced') else 5


def _peer_rows(net, groups, fallback):
    active = _flag(net.get('networkactive'))
    if groups is None:
        # A restricted RPC account may still be allowed to read the totals.
        yield 'Peers         %s total   %s in / %s out   Network active %s' % (
            net.get('connections', fallback), net.get('connections_in', '?'),
            net.get('connections_out', '?'), active), 0
        yield 'Peer networks n/a  (getpeerinfo unavailable)', 0
        return

    # Connections can change between the two RPCs. Sum the same snapshot used
    # for the individual networks so the rows always add up to the total.
    totals = sum(groups.values(), Counter())
    width = len(str(sum(totals.values())))
    for label, counts in [('Peers', totals), *groups.items()]:
        total = sum(counts.values())
        incoming, outgoing = counts['Inbound'], counts['Outbound']
        if incoming + outgoing != total:  # Older daemons may omit the direction.
            incoming = outgoing = '?'
        unit = 'total' if label == 'Peers' else ('peer' if total == 1 else 'peers')
        row = '%-14s%*d %-5s   %*s in / %*s out' % (
            label, width, total, unit, width, incoming, width, outgoing)
        if label == 'Peers':
            row += '   Network active ' + active
        yield row, 0


def _tor_rows(net, tor, online):
    onion = next((entry for entry in net.get('networks') or []
                  if entry.get('name') in ('onion', 'tor')), {})
    proxy = onion.get('proxy')
    local = net.get('localaddresses')
    addresses = []
    for entry in local or []:
        address = entry.get('address') if isinstance(entry, dict) else None
        if isinstance(address, str):
            host = address.strip().lower().partition(':')[0]
            if host.endswith('.onion') and host not in addresses:
                addresses.append(host)
    disabled = net.get('networkactive') is False

    # A configured proxy and a local address alone are not reachability tests.
    if disabled:
        outbound = 'P2P disabled'
    elif tor.get('Outbound'):
        outbound = 'Active'
    elif not proxy:
        outbound = 'Not configured' if proxy == '' else 'n/a'
    elif onion.get('limited') or onion.get('reachable') is False:
        outbound = 'Restricted'
    else:
        outbound = 'Configured'

    if disabled:
        inbound = 'P2P disabled'
    elif tor.get('Inbound'):
        inbound = 'Active'
    elif local is None:
        inbound = 'n/a'
    elif addresses:
        inbound = 'Address listed'
    else:
        inbound = 'No local onion address'

    endpoint = proxy + '   ' if proxy else ''
    for label, status in (('Tor proxy     ' + endpoint, outbound), ('Onion service ', inbound)):
        if status == 'Active' and not online:
            status += ' (cached)'
        yield label + status, 1 if status == 'Active' else 0
    for address in addresses:
        yield 'Onion address ' + address, 0


def client_name(state):
    # The executable name (used for /proc and PID files) is shared by several
    # clients. Use the node's own user agent, omitting comments such as EB32.0.
    net = state.get('diagnostics', {}).get('getnetworkinfo') or {}
    agent = net.get('subversion') or state.get('subversion') or ''
    match = re.match(r'^/?([^:/()]+):v?([0-9][\w.+-]*)', agent)
    if not match:
        return '%s v%s' % (g.rpc_deamon, state.get('version', '?'))
    name, version = match.groups()
    if name == 'Satoshi':
        name = 'Bitcoin Knots' if '/Knots:' in agent else 'Bitcoin Core'
    return '%s v%s' % (name, version)


def status_rows(state):
    data = state.get('diagnostics', {})
    net = data.get('getnetworkinfo') or {}
    chain = data.get('getblockchaininfo') or {}
    pool = data.get('getmempoolinfo') or {}
    blocks, headers = chain.get('blocks'), chain.get('headers')
    online = state.get('online')
    when = state.get('diagnostics_time')
    stamp = time.strftime('%H:%M:%S', time.localtime(when)) if when else 'no sample yet'
    yield 'RPC %-7s   %s   %s   Uptime %s' % (
        'online' if online else 'offline', client_name(state),
        chain.get('chain', '?'), duration(data.get('uptime'))), 1 if online else 3
    yield 'Last snapshot %s%s' % (stamp, '  (cached)' if not online and when else ''), 0
    if not online:
        yield state.get('connection_error', 'Connecting to the node...'), 5
    warnings = []
    for source in (net, chain, state.get('mininginfo', {})):
        value = source.get('warnings') or source.get('errors') or []
        for warning in ([value] if isinstance(value, str) else value):
            if warning and warning not in warnings:
                warnings.append(warning)
                yield 'Warning: ' + warning, 5

    yield 'Blockchain', 2
    if blocks is not None and headers is not None:
        yield 'Blocks        {:,} / {:,} headers   Gap {:,}   IBD {}'.format(
            blocks, headers, max(0, headers - blocks), _flag(chain.get('initialblockdownload'))), 0
    else:
        yield 'Blockchain information unavailable', 5
    if 'verificationprogress' in chain:
        yield 'Verification  ' + _bar(float(chain['verificationprogress'])), 0
    if chain:
        yield 'Chain size    %s   Pruned %s' % (size(chain.get('size_on_disk')), _flag(chain.get('pruned'))), 0

    yield 'Indexes', 2
    yield from index_rows(data.get('getindexinfo'), blocks)
    yield 'Network & mempool', 2
    groups = data.get('peer_counts')
    yield from _peer_rows(net, groups, state.get('peers', '?'))
    yield from _tor_rows(net, (groups or {}).get('Tor', {}), online)
    if pool:
        yield 'Mempool       %s tx   Memory %s / %s' % (
            pool.get('size', '?'), size(pool.get('usage')), size(pool.get('maxmempool'))), 0
    yield 'Local system' if state.get('debug_options', {}).get('local') else 'System', 2
    for row in state.get('host_rows', []):
        yield row, 0
