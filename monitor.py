#!/usr/bin/env python
import curses, time, math

import global_mod as g
import diagnostics
import footer
import os
from console import _wrap_line


def _alert_lines(state, height, width):
    """Reserve the bottom of Home for warnings, above the navigation bar."""
    limit = min(8, max(1, height - 12))
    lines = []
    for text, color in diagnostics.alert_rows(state):
        for line in _wrap_line(text, width):
            if len(lines) == limit:
                # All messages remain available in the scrollable status view.
                suffix = ' ... Debug/Status'
                last, style = lines[-1]
                lines[-1] = next(_wrap_line(last, width - len(suffix))).rstrip() + suffix, style
                return lines
            lines.append((line.rstrip(), color))
    return lines


def draw_window(state, old_window, rpc_queue, do_clear = True):

    window = curses.newwin(g.y - 1, g.x, 0, 0)

    if do_clear:
        old_window.clear()
        old_window.refresh()

    (this_y, this_x) = window.getmaxyx()
    if state.get('debug_options', {}).get('local'):
        diagnostics.refresh_host(state)
    alerts = _alert_lines(state, this_y, this_x - 2)
    body_height = this_y - len(alerts)
    # Give up blank lines before hiding optional statistics on small terminals.
    padline = [int(body_height > 12 + i) for i in range(4)]
    chain_row = 10 + sum(padline)

    testnet = state.get('testnet')
    unit = g.coin_unit_test if testnet else g.coin_unit
    client = ''
    if 'version' in state:
        color = curses.color_pair(2 if testnet else 1)
        client = diagnostics.client_name(state) + (' (TESTNET)' if testnet else '')
        client = client[:this_x // 2]
        window.addstr(1, 1, client, color | curses.A_BOLD)
        window.addstr(0, 1, g.rpc_deamon + "-ncurses " + g.version, color + curses.A_BOLD)

    if 'peers' in state:
        if state['peers'] > 0:
            color = 0
        else:
            color = curses.color_pair(3)
        g.addstr_ljust(window, 0, str(state['peers']) + " peers", color + curses.A_BOLD, 0, 10, 4)
        
    if 'balance' in state and g.wallet_support:
        balance_string = "%0.8f" % state['balance'] + " " + unit
        if 'unconfirmedbalance' in state:
            if state['unconfirmedbalance'] != 0:
                balance_string += " (+" + "%0.8f" % state['unconfirmedbalance'] + " unconf)"
    else:
        reason = state.get('wallet_unavailable', 'wallet disabled')
        balance_string = "- " + reason + " -"
    balance_x = max(this_x * 4 // 10, len(client) + 3)
    window.addstr(1, balance_x, balance_string[:this_x - balance_x - 1], curses.A_BOLD)
    if hasattr(os, 'getloadavg'):
        load = "Load avg: {:.2f} / {:.2f} / {:.2f}".format(*os.getloadavg())
        if balance_x + len(balance_string) + 2 + len(load) < this_x:
            g.addstr_rjust(window, 1, load, curses.A_BOLD, 1)
        
    if 'mininginfo' in state:
        height = str(state['mininginfo']['blocks'])
        if height in state['blocks']:
            blockdata = state['blocks'][str(height)]

            if 'new' in blockdata:
                window.attrset(curses.A_REVERSE + curses.color_pair(5) + curses.A_BOLD)
                blockdata.pop('new')

            window.addstr(2 + padline[0], 1, "{:7d}".format(int(height)) + ": " + str(blockdata['hash']))
            window.addstr(3 + padline[0], 1, "{:,d}".format(int(blockdata['size'])) + " bytes (" + "{:,.2f}".format(float(blockdata['size']/1024)) + " KB)       ")
            tx_count = len(blockdata['tx'])
            bytes_per_tx = blockdata['size'] / tx_count
            window.addstr(4 + padline[0], 1, "Transactions: " + "{:,d}".format(int(tx_count)) + " (" + "{:,d}".format(int(bytes_per_tx)) + " bytes/tx)")

            if 'coinbase_amount' in blockdata:
                block_subsidy = float(float(g.reward_base) / (2 ** (state['mininginfo']['blocks'] // g.halving_blockamount)))
                
                if block_subsidy:
                    coinbase_amount = float(blockdata['coinbase_amount'])
                    total_fees = float(coinbase_amount) - block_subsidy # assumption, mostly correct

                    if coinbase_amount > 0:
                        fee_percentage = "%0.2f" % ((total_fees / coinbase_amount) * 100)
                        coinbase_amount_str = "%0.8f" % coinbase_amount
                        window.addstr(5 + padline[0] + padline[1], 1, "Total block reward: " + coinbase_amount_str + " " + unit + " (" + str(block_subsidy) + " " + unit + " +" + fee_percentage + "% fees)")

                    if tx_count > 1:
                        tx_count -= 1 # the coinbase can't pay a fee
                        fees_per_tx = (total_fees / tx_count) * 1000
                        fees_per_kb = ((total_fees * 1024) / blockdata['size']) * 1000
                        total_fees_str = "%0.8f" % total_fees + " " + unit
                        fees_per_tx = "%0.5f" % fees_per_tx + " m" + unit + "/tx"
                        fees_per_kb = "%0.5f" % fees_per_kb + " m" + unit + "/KB"
                        window.addstr(6 + padline[0] + padline[1], 1, "Fees: " + total_fees_str + " (avg " +  fees_per_tx + ", ~" + fees_per_kb + ")")


            g.addstr_rjust(window, 3 + padline[0], "Block timestamp: " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(blockdata['time'])), curses.A_NORMAL, 1)
            
            if state['lastblocktime'] == 0:
                recvdelta_string = "        "
            else:
                recvdelta = int(time.time() - state['lastblocktime'])
                m, s = divmod(recvdelta, 60)
                h, m = divmod(m, 60)
                recvdelta_string = "{:02d}:{:02d}:{:02d}".format(h,m,s)

            stampdelta = int(time.time() - blockdata['time'])
            if stampdelta > 3600*3: # probably syncing if it's three hours old
                stampdelta_string = "             (syncing)"
            elif stampdelta > 0:
                m, s = divmod(stampdelta, 60)
                h, m = divmod(m, 60)
                d, h = divmod(h, 24)
                stampdelta_string = "({:d}d {:02d}:{:02d}:{:02d} by stamp)".format(d,h,m,s)
            else:
                stampdelta_string = "     (stamp in future)"

            g.addstr_rjust(window, 4 + padline[0], "Age: " + recvdelta_string + " " + stampdelta_string, curses.A_NORMAL, 1)

            if 'chainwork' in blockdata and chain_row < body_height:
                log2_chainwork = math.log(int(blockdata['chainwork'], 16), 2)
                window.addstr(chain_row, 1, "Chain work: 2**" + "%0.6f" % log2_chainwork)

        diff = int(state['mininginfo']['difficulty'])
        window.addstr(7 + padline[0] + padline[1] + padline[2], 1, "Diff:        " + "{:,d}".format(diff))

    for block_avg in state['networkhashps']:
        index = 7 + padline[0] + padline[1] + padline[2]

        if block_avg == 'diff':
            pass
        elif block_avg == 2016:
            index += 1
        elif block_avg == g.blocks_per_day:
            index += 2
        else:
            break

        if index >= body_height:
            continue
        rate = state['networkhashps'][block_avg]
        if block_avg != 'diff':
            nextdiff = (rate*600)/(2**32)
            if state['testnet'] == 1:
                nextdiff *= 2 # testnet has 1200 est. block interval, not 600
            try:
                window.addstr(index, 1, "Est (" + str(block_avg).rjust(4) + "): ~" + "{:,d}".format(int(nextdiff)))
            except:
                window.addstr(index, 1, "Est (" + str(block_avg).rjust(4) + "): ~" + "{:,d}".format(int(nextdiff)))

        if rate > 10**18:
            rate /= 10**18
            suffix = " EH/s"
        elif rate > 10**12:
            rate /= 10**12
            suffix = " TH/s"
        else:
            rate /= 10**6
            suffix = " MH/s"
        try:
            rate_string = "{:9.4f}".format(float(rate)) + suffix
            g.addstr_rjust(window, index, "Hashrate (" + str(block_avg).rjust(4) + "): " + rate_string.rjust(13), curses.A_NORMAL, 1)
        except:
            g.addstr_rjust(window, index, "Hashrate (" + str(block_avg).rjust(4) + "): ?????????????", curses.A_NORMAL, 1)
    if state['networkhashps'] and chain_row < body_height:
        pooledtx = state['mininginfo']['pooledtx']
        g.addstr_rjust(window, chain_row, "Mempool transactions: " + "{:5,d}".format(int(pooledtx)), curses.A_NORMAL, 1)
        
    if 'totalbytesrecv' in state:
        recvmb = "{:,.2f}".format(float(state['totalbytesrecv']*1.0/1048576))
        sentmb = "{:,.2f}".format(float(state['totalbytessent']*1.0/1048576))
        recvsent_string = "D/U: " + recvmb + " / " + sentmb + " MB"
        g.addstr_rjust(window, 0, recvsent_string, curses.A_BOLD, 1)

    if 'estimatefee' in state and chain_row + 1 < body_height:
        string = "estimatefee:"
        for item in state['estimatefee']:
            if item['value'] is not None:
                if item['value'] > 0:
                    string += " (" + str(item['blocks']) + ")" + "%4.2f" % (item['value']*1000) + " m" + unit
        if len(string) > 12:
            g.addstr_rjust(window, chain_row + 1, string, curses.A_NORMAL, 1)

    if alerts:
        window.attrset(curses.A_NORMAL)
        for y, (line, color) in enumerate(alerts, body_height):
            window.addstr(y, 1, line, curses.color_pair(color) | curses.A_BOLD | curses.A_REVERSE)

    window.refresh()
    footer.draw_window(state, rpc_queue)
