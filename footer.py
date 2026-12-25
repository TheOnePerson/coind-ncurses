#!/usr/bin/env python
import curses
import math
import time

import global_mod as g

def connection_status(state):
    remaining = max(0, math.ceil(state.get('retry_at', 0) - time.monotonic()))
    retry = 'retry in %ds' % remaining if remaining else 'connecting'
    updated = state.get('updated')
    last = '  last ' + time.strftime('%H:%M:%S', time.localtime(updated)) if updated else ''
    return 'RPC: %s  %s%s  D:Debug R:retry Q:quit' % (
        state.get('connection_error', 'offline'), retry, last)


def draw_window(state, rpc_queue = None, only_work_indicator = False):
    win_footer = curses.newwin(1, g.x, g.y - 1, 0)

    message = state.get('rpc_error')
    if state.get('online') is False:
        message = connection_status(state)
    if state.get('uncertain_result'):
        message = 'RPC interrupted. Result unknown! Check before retrying. Press Esc to dismiss.'
    if message:
        message = message.replace('\n', ' ')
        win_footer.addstr(0, 1, message[:g.x - 3], curses.A_BOLD + curses.color_pair(3))
        win_footer.refresh()
        return
    if state['mode'] == 'tx' and ('spend' in state or state.get('tx_notice')):
        text = state['spend']['status'] + '  (Esc:stop)' if 'spend' in state else state['tx_notice']
        win_footer.addstr(0, 1, text[:g.x - 3], curses.A_BOLD | curses.color_pair(5))
        win_footer.refresh()
        return

    x = 1
    if not only_work_indicator:
        for mode_string in g.modes:
            modifier = curses.A_BOLD
            if state['mode'] == mode_string:
                modifier += curses.A_REVERSE
            win_footer.addstr(0, x, mode_string[0].upper(), modifier + curses.color_pair(5)) 
            win_footer.addstr(0, x+1, mode_string[1:], modifier)
            x += len(mode_string) + 2

    if rpc_queue is not None:
        count = rpc_queue.qsize()
        if count > 0:
            working_indicator = 'wrk... (' + str(count) + ')'
            if x + len(working_indicator) >= g.x:
                working_indicator = '*' if x < g.x - 1 else ''
            if working_indicator:
                g.addstr_rjust(win_footer, 0, working_indicator, curses.A_BOLD + curses.color_pair(3), 1)

    win_footer.refresh()
