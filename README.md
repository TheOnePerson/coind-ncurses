# coind-ncurses v0.7.3

For everyone who does not want to manage the BTC/BCH/LTC deamon (aka 'bitcoind') by a bloated desktop application: a python ncurses front-end for the console. Uses the JSON-RPC API.

![ScreenShot](/screenshots/coind_animated.gif)

-  Basing on the great work of azeteki (https://github.com/esotericnonsense/bitcoind-ncurses), but heavily enhanced.

## Dependencies

* Python 3 with curses. On Windows, install `windows-curses`.
* Optional `Unidecode` improves the display of non-Latin wallet labels and comments.
  Without it, the built-in conversion removes accents and shows unsupported characters
  as `?`. This only affects the display.
* The JSON-RPC client based on [python-bitcoinrpc](https://github.com/jgarzik/python-bitcoinrpc) is included.
* Bitcoin Core 23.2 and 32.1 have been tested on regtest with Python 3.12.

## Features (inherited from azeteki's version)

* Updating ticker showing bitcoind's status
* Basic block explorer with fast seeking and no external database required
* View transactions in blocks, trace back through their inputs and display scripts (best with -txindex)
* View wallet transactions (txid, transaction value, cumulative balance)
* View connected peers
* Inspect chain tips
* Network bandwidth monitor

## Additional features (of this version)

* Capability to handle several coins / daemons: BTC, BCH and also LTC (use startup parameter -m for this)
* Enhanced GUI: tables and texts are dynamically placed and spaced
* Wallet support for inspecting addresses and sending coins
* Wallet functionality can also be completely disabled (put 'disablewallet=1' in your bitcoin.conf)
* Mempool monitor
* Enhanced console functionality (auto-complete and build-in help)
* Debug functions: browse Bitcoin client's log file and show status details. Find more information [here.](DEBUG.md)

## Installation

```
git clone https://github.com/TheOnePerson/coind-ncurses
cd coind-ncurses
```

On Debian 12 (Bookworm), the system Python 3 installation with curses is sufficient.
For broader transliteration support, optionally install the Debian package with
`sudo apt install python3-unidecode`. No system-wide pip installation is needed.

On Windows, run `python -m pip install windows-curses`.

Use a private configuration file with `rpcuser` and `rpcpassword` matching the node.
The default file is `bitcoin.conf` in the current directory. Use `--config` to select
another file. The default Bitcoin RPC endpoint is `127.0.0.1:8332`. Set `rpcip` and
`rpcport` to override it.

## Launch

Use the same Python 3 interpreter for installation, launch and tests. On Windows,
replace `python3` below with `python` if that is your Python 3 command.

```
python3 main.py
python3 main.py --config=/path/to/bitcoin.conf --wallet "wallet name"
python3 main.py -m BCH --config=/path/to/bch.conf
```

## Jumping to a transaction

In **Mempool** or a loaded **Block**, press **g**, enter a row number and
press **Enter** to select the transaction. Rows start at 1. Both `1234` and
`1,234` select the same row. Press **Enter** again to open the transaction.
**Esc** or an empty entry cancels the jump. Refreshing the mempool with **M**
can change the row numbers.

In **Block**, use **Shift+G** to look up a block by height, hash or timestamp.
When no block is loaded, **g** also opens the block search.

**Home** and **End** select the first and last transaction in **Mempool**,
**Block** and the wallet transaction list. In the wallet address list they
scroll to the first and last address. Use **j** and **k** to move one block
back or forward and **Shift+J** and **Shift+K** to move 1,000 blocks.

## Inspecting chain tips

Press **F** to open or refresh **Forks**. The default order puts the active
chain first, followed by the other tips in descending height order. The fork
point is the last block a branch shares with the active chain. You can press
**Enter** to compare the selected branch with the active chain and inspect its
block header.

In the hash column, `[0*19]` represents 19 leading zeros. An ellipsis means 
that only the end of those digits fits, as in `[0*19]...c1b1efbc`. The detail 
view always shows the full tip hash.

## Searching by Bitcoin address

Press **T**, then **G**, and enter a transaction ID or a Bitcoin address.
A 64-character hexadecimal transaction ID opens the usual transaction view.
The address search uses only the configured Bitcoin Core node. It needs no
wallet and never imports addresses. It is available in BTC mode with Bitcoin
Core 29 or later and `blockfilterindex=1` enabled on the node. If the index
is still building, the search shows its progress and starts automatically
once it is ready. Direct transaction lookup remains available independently.

The search checks the mempool once, then scans block ranges from the chain
tip backwards using [scanblocks](https://bitcoincore.org/en/doc/30.0.0/rpc/blockchain/scanblocks/).
[Getdescriptoractivity](https://bitcoincore.org/en/doc/30.0.0/rpc/blockchain/getdescriptoractivity/)
verifies matches. Each transaction appears once. The net BTC column shows the
amount received at the address minus the value of its outputs spent by that
transaction. Green indicates an increase, red a decrease, and yellow a
mempool transaction. Dates are local block dates. Pruned or synchronizing
nodes can return partial results, which the status line identifies.

| In the result list | Action |
| --- | --- |
| Up / Down, Page Up / Page Down | Select a transaction or move by page. |
| Home / End, **g** | Go to the first, last or a numbered result. |
| Enter | Open the selected transaction. Press Esc in the details to return to the list. |
| Shift+G | Start a new search by address or transaction ID. |
| R | Update the mempool and chain results while keeping the selected ID when available. |
| Esc | Stop a running search. With results available, press Esc again to leave the list. |

The scanner runs in a separate process. Cancellation discards further results
immediately and lets the current RPC finish. The worker keeps up to three
complete confirmed histories of up to 25,000 rows each in memory for the
session. Refreshing rechecks the cached block hash before reusing those rows.
Transactions confirmed after the displayed block height appear on refresh.

In transaction details, **J** goes back through the last 100 successfully
opened transactions. A failed lookup or a change of verbosity leaves the
history intact. Press **Esc** to reopen the last results without a new scan.

## Editing commands and text fields

Press **C** and then **G** to enter a console command. Use **Up** and **Down**
to browse previous commands. Moving down past the most recent command restores
your draft and cursor position. **Enter** runs the command and **Esc** cancels it.

Outside the input field, **Up** and **Down** scroll one displayed line at a time.
Use **Page Up** and **Page Down** to scroll by page.

**Tab** completes a command name, including after `help `. If several names
match, Tab extends the common prefix when possible. Keep pressing Tab to cycle
through the matches. Existing arguments stay in place. The command list comes
from the node's `help` RPC at startup. A small built-in list is available if
the node does not provide help.

| Keys | Action |
| --- | --- |
| Left / Right | Move one character. |
| Ctrl+Left / Ctrl+Right | Jump to the previous or next word start. Spaces separate words. |
| Home / End | Jump to the start or end of the line. |
| Backspace / Delete | Remove the character before or under the cursor. |
| Insert | Toggle between insert mode (`>`) and overwrite mode (`=`). |
| Shift+Insert or Ctrl+Insert | Insert one space, even in overwrite mode. |

Each field starts in insert mode. Long commands scroll horizontally and are
submitted in full. Some terminals reserve Shift+Insert for paste and Ctrl+Insert
for copy. The editor can only handle shortcuts forwarded by the terminal.

### Arrays in console commands

Use one of following formats to pass an array to an RPC:

```
listunspent 1 9999999 ["ADDRESS"]
listunspent 1 9999999 '["ADDRESS"]'
listunspent 1 9999999 "['ADDRESS']"
```

Use `[]` for an empty array or `["ADDRESS1", "ADDRESS2"]` for multiple addresses. 
Spaces inside the array do not start a new argument.

### Private console arguments

Use `($name)` as a whole argument to enter a value in a separate masked field.
For example, enter the following command and then type the passphrase at the
`passphrase:` prompt.

```
walletpassphrase "($passphrase)" 120
```

For passphrases and other text, the prompt preserves spaces, quotes,
backslashes and leading zeros. Do not add quotes around the value in the prompt.
For private arrays such as the keys in `signrawtransactionwithkey`, enter
the whole JSON array in the masked field, including the square brackets.
**Esc** or an empty prompt cancels the entire command. Repeating a name within
one command reuses the same value. Recalling a command with **Up** restores the
template and asks again when you press **Enter**.

Known passphrase positions in `walletpassphrase`, `walletpassphrasechange`,
`encryptwallet`, `createwallet` and `migratewallet` are also replaced with
prompts in history if typed directly. This also covers selected private key
and descriptor arguments. Direct input is visible while typing. Use a prompt
for sensitive values, especially with other or fork-specific RPCs. The node
receives the actual value. Use a trusted RPC connection.

## Bitcoin Core wallets

* With one loaded wallet, no wallet argument is needed. With several wallets, select one
  using `--wallet` or `rpcwallet` in the client configuration. Without a loaded wallet,
  the node monitor and explorer remain available.
* The balance requires one confirmation. The pending amount comes from
  [getbalances](https://bitcoincore.org/en/doc/32.0.0/rpc/wallet/getbalances/) (`mine.untrusted_pending`).
* [Core 30](https://bitcoincore.org/en/releases/30.0/) removed legacy wallet support.
  Import watch-only addresses with **R** then **w** in a descriptor wallet with private
  keys disabled. The application does not create or migrate wallets.
* [Core 31](https://bitcoincore.org/en/releases/31.0/) removed `settxfee`. On Core 31
  and newer, **X** sets a fee rate in BTC/kvB for sends from this session.
  Enter `0` to restore automatic estimation. The client converts the rate to sat/vB for
  [sendtoaddress](https://bitcoincore.org/en/doc/32.0.0/rpc/wallet/sendtoaddress/).
  On Core 23.2, **X** still uses the wallet's `settxfee` RPC.
* Opening a transaction from an available block works without `txindex`. Looking up
  arbitrary historical transaction IDs may still require `txindex=1`.

## Tests

Run the unit tests from the project directory. To include the integration test,
set the `BITCOIND` environment variable to the path of a Bitcoin Core daemon.
It starts an isolated regtest node with temporary wallets and peer networking disabled.

```
python3 -m unittest discover -s tests -v
```
