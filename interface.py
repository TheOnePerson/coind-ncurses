#!/usr/bin/env python
import curses, sys, textwrap, time

import global_mod as g

import monitor
import peers
import forks
import process
import hotkey
import splash
import tx_search
import debug_view
import footer
import rpc

MIN_WIDTH, MIN_HEIGHT = 79, 11


def _size_warning(window, height, width):
    window.erase()
    size = '{}x{}'.format(MIN_WIDTH, MIN_HEIGHT)
    # Leave the last column free, including on a one-line terminal.
    if height and width > 1:
        for message in (
            ("Window is too small - must be at least {}.".format(size),
             "Please enlarge window or press 'Q' to quit."),
            ("Enlarge window to {} or press Q to quit.".format(size),),
            ("{}  Q:quit".format(size),),
            ("Q:quit",),
        ):
            lines = [line for part in message for line in textwrap.wrap(part, width - 1)]
            if len(lines) <= height:
                break
        top = max(0, (height - len(lines)) // 2)
        for i, line in enumerate(lines[:height]):
            window.addstr(top + i, (width - len(line)) // 2, line, curses.A_BOLD)
    window.refresh()


def check_window_size(state, window, rpc_queue):
    height, width = window.getmaxyx()
    valid = height >= MIN_HEIGHT and width >= MIN_WIDTH
    if (height, width) == state.get('terminal_size'):
        return valid
    state['terminal_size'] = (height, width)
    if not valid:
        _size_warning(window, height, width)
        return False

    # Redraw even when the previous valid size was exactly the same.
    state['x'] = g.x = min(width, 130)
    state['y'] = g.y = min(height, 80)
    if state['mode'] == 'splash':
        splash.draw_window(state, window, rpc_queue)
    else:
        process.resize({}, state, window, rpc_queue)
    return True

def init_curses():
    window = curses.initscr()
    curses.noecho() # prevents user input from being echoed
    curses.cbreak() # is this actually necessary or useful?
    curses.curs_set(0) # make cursor invisible

    curses.start_color()
    curses.init_pair(1, curses.COLOR_GREEN, curses.COLOR_BLACK)
    curses.init_pair(2, curses.COLOR_CYAN, curses.COLOR_BLACK)
    curses.init_pair(3, curses.COLOR_RED, curses.COLOR_BLACK)
    curses.init_pair(4, curses.COLOR_MAGENTA, curses.COLOR_BLACK)
    curses.init_pair(5, curses.COLOR_YELLOW, curses.COLOR_BLACK)
    # xterm 186 is a muted straw yellow. On basic terminals use non-bold yellow.
    pale_yellow = 186 if curses.COLORS >= 256 else curses.COLOR_YELLOW
    curses.init_pair(g.PALE_YELLOW_PAIR, pale_yellow, curses.COLOR_BLACK)

    window.timeout(50)
    window.keypad(1) # interpret arrow keys, etc

    return window

def init_state():
    state = {
        'mode': "splash",
        'testnet': False,
        'blocks': { 'cursor': 0, 'offset': 0 },
        'networkhashps': {},
        'peer_view': peers.PeerView(),
        'fork_view': forks.ForkView(),
        'console': { 'cbuffer': [], 'rbuffer': [], 'offset': 0 },
        'x': -1,
        'y': -1,
        'history': { 'getnettotals': [] }
    }

    return state

def loop(state, window, interface_queue, rpc_queue):
    next_tick = 0
    while 1:
        if not check_window_size(state, window, rpc_queue):
            # Keep RPC replies queued until their handlers can draw safely.
            if window.getch() in (ord('q'), ord('Q')):
                return False
            continue
        error_message = process.queue(state, window, interface_queue, rpc_queue)
        if error_message:
            return error_message # ends if stop command sent by rpc

        if state['mode'] == 'debug':
            debug_view.tick(state, window, rpc_queue)
        if time.monotonic() >= next_tick:
            next_tick = time.monotonic() + 1
            if state['mode'] == "home":
                monitor.draw_window(state, window, rpc_queue, False)
            elif state['mode'] == 'peers':
                peers.tick(state, window, rpc_queue)
            elif tx_search.visible(state) and state['address_search']['running']:
                tx_search.draw(state)
            if not state.get('online'):
                footer.draw_window(state, rpc_queue)

        if hotkey.check(state, window, rpc_queue): # poll for user input
            break # returns 1 when quit key is pressed

    return False

def main(interface_queue, rpc_queue, search_queue=None, debug_options=None, spend_queue=None):
    window = init_curses()
    error_message = False
    state = init_state()
    try:
        state['search_queue'] = search_queue
        state['spend_queue'] = spend_queue
        state['online'] = False
        state['debug_options'] = debug_options or {}
        rpc_queue = rpc.SessionQueue(rpc_queue, state)
        error_message = loop(state, window, interface_queue, rpc_queue)
    finally: # restore sane terminal state, end RPC thread
        curses.nocbreak()
        curses.endwin()
        rpc_queue.put({ 'stop': True })
        debug_view.close(state)
    
        if error_message:
            sys.stderr.write(g.rpc_deamon + "-ncurses encountered an error\n")
            sys.stderr.write("Message: " + error_message + "\n")
