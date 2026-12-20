#!/usr/bin/env python
# -*- coding: latin-1 -*-
import curses, time
from decimal import Decimal, InvalidOperation

import global_mod as g
import getstr
import footer
import readhashmap
import csv
import os
import inspect

def fee_description(state, unit):
	if state.get('per_tx_fee'):
		fee = state.get('session_fee')
		if not fee:
			return "Fee (session): automatic"
		return "Fee (session): {:.8f} {}/kvB".format(fee, unit)
	if 'paytxfee' in state.get('walletinfo', {}):
		return "Fee: {:.8f} {} per kB".format(state['walletinfo']['paytxfee'], unit)

def read_amount(value):
	try:
		amount = Decimal(value)
		if amount.is_finite() and amount >= 0 and amount == amount.quantize(Decimal('0.00000001')):
			return amount
	except InvalidOperation:
		pass
	return None

def _draw_header(state, window):
	unit = g.coin_unit_test if state.get('testnet') else g.coin_unit
	addresses = state['wallet']['mode'] == 'addresses'

	def row(y, text, hint, short, style=curses.A_BOLD):
		window.addstr(y, 1, text, style)
		space = g.x - len(text) - 3
		if len(hint) > space:
			hint = short
		if len(hint) <= space:
			g.addstr_rjust(window, y, hint, curses.A_BOLD, 1)

	balance = ''
	if 'balance' in state:
		balance = 'Balance: {:.8f} {}'.format(state['balance'], unit)
		if state.get('unconfirmedbalance'):
			balance += ' ({:+.8f} unconf)'.format(state['unconfirmedbalance'])
	if addresses:
		row(0, balance, '(W: transactions, A: refresh, R: new address)', 'W:tx A:refresh R:new')
	else:
		row(0, balance, '(W: refresh, A: list addresses, R: new address)', 'W:refresh A:addrs R:new')
	row(1, fee_description(state, unit) or '', '(X: set tx fee, S: send ' + unit + ')', 'X:fee S:send')

	info = state.get('walletinfo')
	status = ''
	style = curses.A_BOLD
	if info is not None:
		status = 'Wallet status: '
		if info.get('private_keys_enabled') is False:
			status += 'watch-only'
		elif 'unlocked_until' not in info:
			status += 'not encrypted!'
			style |= curses.A_REVERSE
		elif info['unlocked_until'] == 0:
			status += 'locked'
		else:
			try:
				status += 'unlocked until ' + time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(info['unlocked_until']))
			except (ValueError, OverflowError, OSError):
				status += 'unlocked'
			style |= curses.A_REVERSE
	if addresses:
		row(2, status, '(L: export wallet.dat)', 'L:backup', style)
	else:
		row(2, status, '(E: export all txs, L: export wallet.dat)', 'E:export L:backup', style)
	window.refresh()


def draw_window(state, window, rpc_queue=None, do_clear=True):
	if do_clear:
		window.clear()
		window.refresh()

	if 'wallet' in state:
		mode = state['wallet']['mode']
		if mode in ('tx', 'addresses'):
			_draw_header(state, window)
			if mode == 'tx':
				draw_transactions(state)
			else:
				draw_addresses(state)
		elif mode == 'settxfee':
			draw_fee_input_window(state, window, rpc_queue)
		elif mode == 'newaddress':
			draw_new_address_window(state, window, rpc_queue)
		elif mode == 'sendtoaddress':
			draw_send_coins_window(state, window, rpc_queue)
		elif mode == 'backupwallet':
			draw_backup_wallet_window(state, window, rpc_queue)
		elif mode == 'exporttx':
			draw_exporttx_window(state, window, rpc_queue)
	else:
		win_header = curses.newwin(3, g.x, 0, 0)
		if rpc_queue.qsize() > 0:
			g.addstr_cjust(win_header, 0, "...waiting for wallet information being processed...", curses.A_BOLD + curses.color_pair(3))
		else:
			win_header.addstr(0, 1, "no wallet information loaded.", curses.A_BOLD + curses.color_pair(3))
			win_header.addstr(1, 1, "press 'W' to refresh", curses.A_BOLD)
		win_header.refresh()
	footer.draw_window(state, rpc_queue)


def scroll(state, direction, page=False, edge=False):
	data = state.get('wallet', {})
	if data.get('mode') == 'tx' and data.get('transactions'):
		height = 4 + data['verbose']
		count = len(data['transactions'])
		draw = draw_transactions
	elif data.get('mode') == 'addresses' and data.get('addresses_view_string'):
		height = 4
		count = len(data['addresses_view_string']) // height
		draw = draw_addresses
	else:
		return
	step = max(1, (state['y'] - 6) // height) if page else 1
	cursor = data['cursor']
	target = max(0, min(cursor + direction * (count if edge else step), count - 1))
	if page:
		data['offset'] += (target - cursor) * height
	data['cursor'] = target
	draw(state)


def _draw_lines(win, data, lines, colors, height, marker_line):
	capacity = win.getmaxyx()[0] - 1
	# Keep the entire selected item visible after paging, resize or a change of view.
	first = data['cursor'] * height
	offset = min(data['offset'], first, len(lines) - capacity)
	offset = data['offset'] = max(0, offset, first + height - capacity)
	selected = first + marker_line
	for index in range(offset, min(len(lines), offset + capacity)):
		y = index + 1 - offset
		win.addstr(y, 3, lines[index][:g.x - 4], curses.color_pair(colors[index]))
		if index == selected:
			win.addstr(y, 2 if y == 1 and offset else 1, ">", curses.A_REVERSE | curses.A_BOLD)
	if offset:
		win.addstr(1, 1, "^")
	if offset + capacity < len(lines):
		win.addstr(capacity, 1, "v")


def draw_transactions(state):
	win = curses.newwin(g.y - 5, g.x, 4, 0)
	data = state['wallet']
	style = curses.A_BOLD | curses.color_pair(5)
	rows = len(data['transactions'])
	count = data.get('tx_count', rows)
	title = "{:,d} transactions:".format(count) if count == rows else "{:,d} tx / {:,d} entries:".format(count, rows)
	win.addstr(0, 1, title, style)
	caption = "(Up/Dn PgUp/PgDn Home/End, Enter:view, V:{})".format("less" if data['verbose'] else "verbose")
	g.addstr_rjust(win, 0, caption, style, 1)

	_draw_lines(win, data, data['view_string'], data['view_colorpair'], 4 + data['verbose'], 1)
	win.refresh()


def draw_addresses(state):
	win = curses.newwin(g.y - 5, g.x, 4, 0)
	data = state['wallet']
	if 'addresses_view_string' in data:
		lines = data['addresses_view_string']
		style = curses.A_BOLD | curses.color_pair(5)
		win.addstr(0, 1, "{:,d} addresses:".format(len(lines) // 4), style)
		g.addstr_rjust(win, 0, "(Up/Dn PgUp/PgDn Home/End, Enter:address history)", style, 1)
		_draw_lines(win, data, lines, data['addresses_view_colorpair'], 4, 0)
	else:
		g.addstr_cjust(win, 0, "...waiting for address information being processed...", curses.A_BOLD + curses.color_pair(3))
	win.refresh()


def draw_fee_input_window(state, window, rpc_queue):
	color = curses.color_pair(1)
	unit = g.coin_unit
	if g.testnet:
		color = curses.color_pair(2)
		unit = g.coin_unit_test

	UI = getstr.UserInput(window, "fee input mode")
	fee_string = fee_description(state, unit)
	if fee_string:
		UI.addline(fee_string)

	if 'estimatefee' in state and len(state['estimatefee']):
		string = "Estimatefee: "
		for item in state['estimatefee']:
			if item['value'] and item['value'] > 0:
				string += "{:0.8f}".format(item['value']) + " " + unit + "/kvB (" + str(item['blocks']) + (" blocks) " if int(item['blocks']) > 1 else " block) ")
		UI.addline(string, curses.A_NORMAL)

	if state.get('per_tx_fee'):
		UI.addline("Fee for sends in this session in " + unit + "/kvB (0 = automatic):", curses.A_BOLD)
	else:
		UI.addline("Please enter new transaction fee in " + unit + " per kB:", curses.A_BOLD)
	new_fee = read_amount(UI.getstr(64))
	if new_fee is not None and state.get('per_tx_fee'):
		state['session_fee'] = new_fee
		state['wallet']['mode'] = 'tx'
		draw_window(state, window, rpc_queue)
	elif new_fee is not None:
		s = {'settxfee': "{:0.8f}".format(new_fee)}
		UI.addmessageline("Setting transaction fee value to " + "{:0.8f}".format(new_fee) + " " + unit + " per kB...", color + curses.A_BOLD)
		rpc_queue.put(s)
	else:
		UI.addmessageline("No valid fee amount entered. Aborting.", color + curses.A_BOLD)
		UI.clear()
		state['wallet']['mode'] = 'addresses'
		rpc_queue.put('listsinceblock')

def draw_new_address_window(state, window, rpc_queue):
	color = curses.color_pair(1)
	if g.testnet:
		color = curses.color_pair(2)

	UI = getstr.UserInput(window, "new receiving address mode")

	abort = False
	error_string = ""
	UI.addline("Please enter an address label (optional):", curses.A_BOLD)
	try:
		new_account = str(UI.getstr(128)).strip()
	except:
		abort = True
	
	if not abort:
		UI.addline("Do you want to add a [r]eceiving or a [w]atch-only address? [r/w]", curses.A_BOLD)
		try:
			new_type = str(UI.getstr(1))
		except:
			error_string = "Invalid address type entered. "
			abort = True

		if new_type == 'r':
			state['wallet']['y'] = UI._y + 2
			state['wallet']['newlabel'] = new_account
			rpc_queue.put({'getnewaddress': new_account})
			UI.addmessageline("Creating new receiving address" + (" for account " + "'{}'".format(new_account) if len(new_account) else "") + "...", 
								color + curses.A_BOLD)
		elif new_type == 'w':
			UI.addline("Please enter watch-only address:", curses.A_BOLD)
			new_address = ""
			try:
				new_address = UI.getstr(90).strip()
			except:
				abort = True
			if not check_address(new_address):
				error_string = "Invalid address entered. "
				abort = True
			if not abort:
				UI.addline("Do you want to rescan the entire blockchain for matching transactions? [y/N]", curses.A_BOLD)
				try:
					new_rescan = str(UI.getstr(1))
				except:
					abort = True
				if new_rescan in ['y', 'Y']:
					new_rescan = True
				elif new_rescan in ['', 'n', 'N']:
					new_rescan = False
				else:
					abort = True

				if not abort:
					state['wallet']['newlabel'] = new_account
					state['wallet']['newaddress'] = new_address
					s = {'importaddress': {'account': new_account, 'address': new_address, 'rescan': bool(new_rescan)}}
					rpc_queue.put(s)
					UI.addmessageline("Importing watch-only address" + (" for account " + "'{}'".format(new_account) if len(new_account) else "") + "...", 
										color + curses.A_BOLD)
		else:
			abort = True

	if abort:
		UI.addmessageline(error_string + "Aborting.", color + curses.A_BOLD)
		state['wallet']['mode'] = 'addresses'
		rpc_queue.put('listreceivedbyaddress')
		UI.clear()
		footer.draw_window(state, rpc_queue, True)

def draw_new_address_update(state, window):
	color = curses.color_pair(1)
	if g.testnet:
		color = curses.color_pair(2)

	if 'newaddress' in state['wallet'] and 'y' in state['wallet']:
		y = int(state['wallet']['y'])
		this_y, _ = window.getmaxyx()
		if y >= this_y:
			y -= 1
		window.addstr(y, 1, "Address successfully added: " + state['wallet']['newaddress'], color + curses.A_BOLD)
		window.refresh()
		time.sleep(4)

def draw_backup_wallet_window(state, window, rpc_queue):
	color = curses.color_pair(1)
	if g.testnet:
		color = curses.color_pair(2)

	UI = getstr.UserInput(window, "backup wallet.dat mode")

	UI.addline("Please enter destination file or directory name:", curses.A_BOLD)
	try:
		backup = str(UI.getstr(254)).strip()
	except ValueError:
		backup = ""
	
	state['wallet']['y'] = UI._y + 1
	if backup != "":
		backup = backup.replace('~', os.path.expanduser('~'))
		rpc_queue.put({'backupwallet': backup })
		UI.addmessageline("Backing up wallet.dat to file '" + backup + "'...", color + curses.A_BOLD)
	else:
		UI.addmessageline("Invalid file or directory name. Aborting.", color + curses.A_BOLD)
		state['wallet']['mode'] = 'tx'
		rpc_queue.put('getwalletinfo')
		rpc_queue.put('listsinceblock')
		UI.clear()

def draw_exporttx_window(state, window, rpc_queue):
	color = curses.color_pair(1)
	if g.testnet:
		color = curses.color_pair(2)

	UI = getstr.UserInput(window, "export transactions to csv file")

	# check for csv data in state
	if 'csv_data' in state['wallet']:
		if len(state['wallet']['csv_data']) > 0:
			UI.addline("Please enter destination file name (existing file will be overwritten):", curses.A_BOLD)
			try:
				backup = str(UI.getstr(254)).strip()
			except ValueError:
				backup = ""
			if backup != '':
				backup = backup.replace('~', os.path.expanduser('~'))
				state['wallet']['y'] = UI._y + 1
				UI.addmessageline("Saving " + str(len(state['wallet']['csv_data'])) + " tx...", color + curses.A_BOLD)
				_csv = readhashmap.get(os.path.dirname(os.path.abspath(inspect.getframeinfo(inspect.currentframe()).filename)) + \
					os.path.sep + 'csv_export_de.tpl')	# template hard coded here!!!
				try:
					with open(backup, 'w') as f:
						csv.register_dialect('coindDialect', quoting=csv.QUOTE_ALL, skipinitialspace=True)
						writer = csv.writer(f, dialect='coindDialect')
						writer.writerow([_csv['Confirmed'], _csv['Date'], _csv['Type'], _csv['Label'], _csv['Address'], _csv['Amount'] + ' (' + g.coin_unit + ')', _csv['ID']])
						for tx in state['wallet']['csv_data']:
							writer.writerow([tx['Confirmed'].encode('utf-8'), tx['Date'].encode('utf-8'), _csv[tx['Type']], tx['Label'].encode('utf-8'), tx['Address'].encode('utf-8'), str(tx['Amount']).encode('utf-8'), tx['ID'].encode('utf-8')])
					f.close()
					UI.addmessageline("File '" + backup + "' sucessfully written.", color + curses.A_BOLD)
				except:
					UI.addmessageline("An error occured on saving the file...", color + curses.A_BOLD)
			else:
				UI.addmessageline("Invalid file or directory name. Aborting.", color + curses.A_BOLD)
		else:
			UI.addmessageline("There are no transactions to save...", color + curses.A_BOLD)
	else:
		UI.addmessageline("No wallet data loaded yet...", color + curses.A_BOLD)
		
	# return to tx view
	state['wallet']['mode'] = 'tx'
	rpc_queue.put('getwalletinfo')
	rpc_queue.put('listsinceblock')
	UI.clear()

def draw_send_coins_window(state, window, rpc_queue):
	color = curses.color_pair(2 if g.testnet else 1)
	unit = g.coin_unit_test if g.testnet else g.coin_unit
	UI = getstr.UserInput(window, "send " + unit + " mode")

	def abort(message):
		UI.addmessageline(message + " Aborting.", color + curses.A_BOLD)
		UI.clear()
		state.pop('newtransaction', None)
		state['wallet']['mode'] = 'tx'
		rpc_queue.put('listsinceblock')

	if 'balance' in state and g.y >= 17:
		display_string = "Current balance: " + "%0.8f" % state['balance'] + " " + unit
		if state.get('unconfirmedbalance'):
			display_string += " (+" + "%0.8f" % state['unconfirmedbalance'] + " unconf)"
		UI.addline(display_string)

	fee_string = fee_description(state, unit)
	if fee_string:
		UI.addline(fee_string, curses.A_NORMAL)
	if state.get('estimatefee') and g.y >= 19:
		estimates = ["{:.8f} {}/kvB ({} blocks)".format(item['value'], unit, item['blocks'])
					 for item in state['estimatefee'] if item['value'] and item['value'] > 0]
		UI.addline("Estimates: " + " ".join(estimates), curses.A_NORMAL)

	UI.addline("Please enter amount of " + unit + " to send:", curses.A_BOLD)
	amount = read_amount(UI.getstr(32))
	if not amount:
		return abort("Invalid amount.")
	UI.addline("Please enter receiving address:", curses.A_BOLD)
	address = UI.getstr(90).strip()
	if not check_address(address):
		return abort("Invalid receiving address.")

	UI.addline("Please enter a comment on the transaction (optional):", curses.A_BOLD)
	comment = UI.getstr(128).strip()
	UI.addline("Please enter a comment on the recipient (optional):", curses.A_BOLD)
	comment_to = UI.getstr(128).strip()
	transaction = {'address': address, 'amount': format(amount, '.8f'),
				   'comment': comment, 'comment_to': comment_to}
	if state.get('per_tx_fee') and state.get('session_fee'):
		transaction['fee_rate'] = state['session_fee']

	if UI._y + 7 >= g.y:
		UI = getstr.UserInput(window, "confirm transaction")
		if fee_string:
			UI.addline(fee_string)
	UI.addline("Send {:.8f} {} (+ fee) to:".format(amount, unit))
	for start in range(0, len(address), g.x - 3):
		UI.addline(address[start:start + g.x - 3])
	request = {'sendtoaddress': transaction}
	if 'unlocked_until' in state.get('walletinfo', {}):
		UI.addline("Confirm by providing your wallet's passphrase:", curses.A_BOLD)
		password = UI.getpasswdstr(128)
		if not password:
			return abort("No passphrase entered.")
		request['walletpassphrase'] = password
	elif not UI.continue_yesno(False):
		return abort("")

	rpc_queue.put(request)
	UI.addmessageline("Sending transaction...", color + curses.A_BOLD)
	state['wallet']['y'] = UI._y

def draw_transaction_update(state, window):
	color = curses.color_pair(1)
	if g.testnet:
		color = curses.color_pair(2)

	if 'newtransaction' in state:
		if 'y' in state['wallet']:
			y = min(int(state['wallet']['y']), g.y - 3)
			if 'result' in state['newtransaction']:
				if len(state['newtransaction']['result']) != 64:
					window.addstr(y, 1, "Sending error - transaction failed.".ljust(g.x - 2, " "), color + curses.A_BOLD)
				else:
					window.addstr(y, 1, "Transaction successful. Tx id:", color + curses.A_BOLD)
					window.addstr(y + 1, 1, state['newtransaction']['result'], color + curses.A_BOLD)
				window.refresh()
				time.sleep(4)

def check_address(address):
	if g.coinmode == 'LTC':
		# Addresses for litecoin:
		return bool(len(address) >= 26 and len(address) <= 35 and ((not g.testnet and (address.startswith('L') or address.startswith('3') or address.startswith('M'))) or (g.testnet and (address.startswith('m') or address.startswith('n') or address.startswith('2')))))
	elif g.coinmode == 'BCH' or g.coinmode == 'BCHA':
		# Addresses for bitcoin cash:
		return bool(len(address) >= 26 and len(address) <= 54 and ((not g.testnet and (address.startswith('1') or address.startswith('3') or address.startswith('q') or address.startswith('bitcoincash:q'))) or (g.testnet and (address.startswith('m') or address.startswith('n') or address.startswith('2') or address.startswith('bchtest:')))))
	elif g.coinmode == 'BSV':
		# Addresses for bitcoin cash sv:
		return bool(len(address) >= 26 and len(address) <= 54 and ((not g.testnet and (address.startswith('1') or address.startswith('3') or address.startswith('q') or address.startswith('bitcoincash:q'))) or (g.testnet and (address.startswith('m') or address.startswith('n') or address.startswith('2') or address.startswith('bchtest:')))))
	elif g.coinmode == 'BTG':
		# Addresses for bitcoin gold:
		return bool(len(address) >= 26 and len(address) <= 35 and ((not g.testnet and (address.startswith('G'))) or (g.testnet and (address.startswith('m') or address.startswith('n') or address.startswith('2')))))
	else:
		# Core validates the checksum and network when it processes the address.
		prefixes = ('tb1', 'bcrt1') if g.testnet else ('bc1',)
		if address.lower().startswith(prefixes):
			return 14 <= len(address) <= 90 and (address.islower() or address.isupper()) and address.isalnum()
		return bool(len(address) >= 26 and len(address) <= 35 and ((not g.testnet and (address.startswith('1') or address.startswith('3'))) or (g.testnet and (address.startswith('m') or address.startswith('n') or address.startswith('2')))))
