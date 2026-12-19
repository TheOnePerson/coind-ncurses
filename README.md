# coind-ncurses v0.0.34

For everyone who does not want to manage the BTC/BCH/BSV/BTG/LTC deamon (aka 'bitcoind') by a bloated desktop application: a python ncurses front-end for the console. Uses the JSON-RPC API.

![ScreenShot](/screenshots/coind_animated.gif)

-  Basing on the great work of azeteki (https://github.com/esotericnonsense/bitcoind-ncurses), but heavily enhanced.

## Dependencies

* Python 3 with curses and Unidecode. On Windows, install windows-curses as well.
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
python -m pip install Unidecode
# Windows only
python -m pip install windows-curses
```

Use a private configuration file with `rpcuser` and `rpcpassword` matching the node.
The default file is `bitcoin.conf` in the current directory. Use `--config` to select
another file. The default Bitcoin RPC endpoint is `127.0.0.1:8332`. Set `rpcip` and
`rpcport` to override it.

## Launch

```
python main.py
python main.py --config=/path/to/bitcoin.conf --wallet "wallet name"
python main.py -m BCH --config=/path/to/bch.conf
```

## Editing commands and text fields

Press **C** and then **G** to enter a console command. Use **Up** and **Down**
to browse previous commands. Moving down past the most recent command restores
your draft and cursor position. **Enter** runs the command and **Esc** cancels it.

The console, block and transaction searches, and wallet fields share these keys.

| Keys | Action |
| --- | --- |
| Left / Right | Move one character. |
| Ctrl+Left / Ctrl+Right | Jump to the previous or next word start. Spaces separate words. |
| Home / End | Jump to the start or end of the line. |
| Backspace / Delete | Remove the character before or under the cursor. |

Typing inserts text at the cursor. Long commands scroll horizontally and are
submitted in full. Passphrases stay masked while you edit them.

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
python -m unittest discover -s tests -v
```
