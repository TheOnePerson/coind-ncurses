#!/usr/bin/env python
import curses

import global_mod as g
import footer
import tx

def draw_window(state, window, rpc_queue=None):
    window.clear()
    window.refresh()
    win_header = curses.newwin(1, g.x, 0, 0)

    if 'mempool' in state:
        if 'num_transactions' in state['mempool']:
            height = state['mempool']['num_transactions']
            if height > 0:
                win_header.addstr(0, 1, "Transactions in mempool: " + "{:,d}".format(int(height)), curses.A_BOLD)
                draw_transactions(state)
            else:
                win_header.addstr(0, 1, "No transactions in mempool - yet...", curses.A_BOLD)

        else:
            if rpc_queue.qsize() > 0:
                g.addstr_cjust(win_header, 0, "...waiting for mempool information being processed...", curses.A_BOLD + curses.color_pair(3))
            else:
                win_header.addstr(0, 1, "no mempool information loaded.", curses.A_BOLD + curses.color_pair(3))
    else:
        win_header.addstr(0, 1, "no mempool information loaded.", curses.A_BOLD + curses.color_pair(3))
        win_header.addstr(0, 32, "press 'M' to load mempool data.", curses.A_BOLD)

    win_header.refresh()
    footer.draw_window(state, rpc_queue)

def draw_transactions(state, center=False):
    g.viewport_height = state['y'] - 2
    win_transactions = curses.newwin(g.viewport_height, g.x, 1, 0)

    txdata = state['mempool']['transactions']

    g.addstr_rjust(win_transactions, 0, "(Up/Down Home/End, g: go to row, Enter: view, M: refresh)", curses.A_BOLD + curses.color_pair(5), 1)
    tx.draw_transaction_rows(win_transactions, state['mempool'], txdata, '6,d', center)
    win_transactions.refresh()
