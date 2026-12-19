# coind-ncurses v0.0.35

For everyone who does not want to manage the BTC/BCH/BSV/BTG/LTC deamon (aka 'bitcoind') by a bloated desktop application: a python ncurses front-end for the console. Uses the JSON-RPC API.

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
* View connected peers and chain tips
* Network bandwidth monitor
* Basic debug console functionality (WARNING: do not use for transactions)

## Additional features (of this version)

* Capability to handle several coins / daemons: BTC, BCH, BSV, BTG and also LTC (use startup parameter -m for this)
* Slightly enhanced GUI: tables and texts are dynamically placed and spaced
* Wallet support for setting transaction fees, viewing addresses and sending coins
* Wallet functionality can also be completely disabled (put 'disablewallet=1' in your bitcoin.conf)
* Mempool monitor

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

## Editing commands and text fields

Press **C** and then **G** to enter a console command. Use **Up** and **Down**
to browse previous commands. Moving down past the most recent command restores
your draft and cursor position. **Enter** runs the command and **Esc** cancels it.

After you run a command, the console wraps the command and its output to fit
the window, including long values without spaces. Resizing reflows the history.
Outside the input field, **Up** and **Down** scroll one displayed line at a time.
Use **Page Up** and **Page Down** to scroll by page.

**Tab** completes a command name, including after `help `. If several names
match, Tab extends the common prefix when possible. Keep pressing Tab to cycle
through the matches. Existing arguments stay in place. The command list comes
from the node's `help` RPC at startup. A small built-in list is available if
the node does not provide help.

The console, block and transaction searches, and wallet fields share these keys.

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

### Sending to one address with `sendall`

The console accepts the recipient array as `["ADDRESS"]` or `'["ADDRESS"]'`.
Replace `ADDRESS` with the verified receiving address. The following example
requests a [PSBT without broadcasting](https://bitcoincore.org/en/doc/32.0.0/rpc/wallet/sendall/).

```
sendall ["ADDRESS"] 6 "economical" null {"psbt":true}
```

Here `null` leaves the fee rate unset so the options object is the fifth argument.
Keep the returned PSBT private. It may contain signatures. **Without the PSBT
option, the command can immediately broadcast a transaction spending all eligible
wallet funds, less fees.** Check the selected wallet, destination and fees first.

### Private console arguments

Use `($name)` as a whole argument to enter a value in a separate masked field.
For example, enter the following command and then type the passphrase at the
`passphrase:` prompt.

```
walletpassphrase "($passphrase)" 120
```

The prompt passes the entire value as one string, including spaces, quotes,
backslashes and leading zeros. Do not add quotes around the value in the prompt.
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
