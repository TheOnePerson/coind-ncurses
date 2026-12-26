#!/usr/bin/env python3

###############################################################################
# bitcoind-ncurses by Amphibian
# thanks to jgarzik for bitcoinrpc
# wumpus and kylemanna for configuration file parsing
# all the users for their suggestions and testing
# and of course the bitcoin dev team for that bitcoin gizmo, pretty neat stuff
###############################################################################

import multiprocessing, argparse, signal, sys
from queue import Queue
from threading import Thread

if sys.version_info[0] < 3:
    sys.exit("coind-ncurses requires Python 3. Detected Python %s (%s). "
             "Run python3 main.py with the same options." % (sys.version.split()[0], sys.executable))

import global_mod as g

import rpc
import interface
import config
import address_search
import spend_search
import diagnostics

def interrupt_signal(signal, frame):
    s = {'stop': "Interrupt signal caught"}
    interface_queue.put(s)

def debug(rpc_queue):
    # coinbase testnet transaction for debugging
    #s = {'txid': "cfb8bc436ca1d8b8b2d324a9cb2ef097281d2d8b54ba4239ce447b31b8757df2"}
    # tx with 1001 inputs, 1002 outputs 
    s = {'txid': 'e1dc93e7d1ee2a6a13a9d54183f91a5ae944297724bee53db00a0661badc3005'}
    rpc_queue.put(s)

if __name__ == '__main__':
    # initialise queues
    interface_queue = multiprocessing.Queue()
    rpc_queue = multiprocessing.Queue()

    # parse commandline arguments
    parser = argparse.ArgumentParser()
    parser.add_argument("-c", "--config",
                        help="path to config file (i.e. bitcoin.conf|litecoin.conf)",
                        default="bitcoin.conf")
    parser.add_argument("--alerts", metavar="FILE",
                        help="warning thresholds (default: optional <config name>.alerts.conf "
                             "beside --config, e.g. bitcoin.alerts.conf)")
    parser.add_argument("-m", "--mode",
                        help="coin mode, either BTC (default), BCH, BSV, BTG, or LTC",
                        default="BTC")
    parser.add_argument("--wallet", help="name of the loaded wallet to use for RPC calls")
    parser.add_argument("--blocksdir", metavar="PATH",
                        help="local block file directory for storage warnings and Debug statistics")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--logfile", metavar="PATH", help="read this local debug log in Debug (D)")
    source.add_argument("--journal", metavar="UNIT", help="read this systemd unit with journalctl in Debug (D)")
    args = parser.parse_args()
    try:
        alerts = config.read_alerts(args.config, args.alerts)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    # get coin mode
    try:
        g.coinmode = args.mode.upper()
    except:
        g.coinmode = g.get_default_coinmode()
    g.init_coinmode()
    
    # parse config file
    try:
        cfg = config.read_file(args.config)
        if args.wallet is not None:
            cfg['rpcwallet'] = args.wallet
    except IOError:
        cfg = {}
        s = {'stop': "configuration file [" + args.config + "] does not exist or could not be read"}
        interface_queue.put(s)

    # initialise interrupt signal handler (^C)
    signal.signal(signal.SIGINT, interrupt_signal)

    # start RPC thread
    rpc_process = multiprocessing.Process(target=rpc.loop, args=(
        interface_queue, rpc_queue, cfg, g.coinmode, alerts.difficulty_lookback_blocks))
    rpc_process.daemon = True
    rpc_process.start()

    #debug(rpc_queue)

    # Long address scans must never hold up wallet, monitor or console requests.
    search_queue = None
    if g.coinmode in ('BTC', 'BCH'):
        search_queue = multiprocessing.Queue()
        search_process = multiprocessing.Process(target=address_search.loop,
                                                  args=(interface_queue, search_queue, cfg, g.coinmode))
        search_process.daemon = True
        search_process.start()
    # Following an output must not replace an address scan that is still running.
    spend_queue = Queue()
    Thread(target=spend_search.loop, args=(interface_queue, spend_queue, cfg), daemon=True).start()
    try:
        options = diagnostics.options(cfg, args.logfile, args.journal, config=args.config,
                                      blocksdir=args.blocksdir)
        options['alerts'] = alerts
        interface.main(interface_queue, rpc_queue, search_queue, options, spend_queue)
    finally:
        spend_queue.put(None)
        if search_queue is not None:
            search_queue.put(None)
            search_process.join(timeout=2)
            if search_process.is_alive():
                search_process.terminate()
                search_process.join()
        rpc_process.join(timeout=2)
        if rpc_process.is_alive():
            rpc_process.terminate()
            rpc_process.join()
