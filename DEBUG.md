# Debug and reconnection

Press **D** to open Debug, including while the node is starting. **Tab** switches
between the log and the status page. **Esc** returns to the previous view.
**Q** quits the program.

## RPC connection

Start the program with your usual configuration and RPC credentials. If the
node is starting or the connection fails, the footer shows the last successful
update when available. The program tries again after five seconds. **R** asks
for an immediate retry. A connection attempt may take longer than five seconds.

Cached screens remain available during an outage. Only monitoring and read-only
view refreshes restart automatically. Commands from an old connection are
discarded. If a command was sent and the reply was lost, check its outcome in
the wallet or on the node before submitting it again. **Esc** dismisses the
warning.

## Log

For a local Bitcoin node on Linux the default path is `~/.bitcoin/debug.log`.
The viewer first tries the file specified by `--logfile`, then the node's
log path, taking `datadir`, the network subdirectory and `debuglogfile` into
account. If neither file is readable, it looks for `debug.log` next to the
configuration file selected with `--config`. You can also select a local
systemd unit.

```sh
python3 main.py --logfile /mnt/bitcoin/debug.log
python3 main.py --journal bitcoind.service
```

RPC alone cannot read a remote log. Use a locally accessible file, for example
a mounted log, or run the program on the node. Journal mode requires
`journalctl` and permission to read the unit. It displays the recent journal
window of up to 10,000 lines or 2 MiB. The viewer leaves the daemon's logging
settings unchanged.

| Key | Action |
| --- | --- |
| Up / Down, PgUp / PgDn | Pause and scroll by one display row or page. |
| Home | Go to the first matching entry. |
| End | Resume live output at the tail. |
| Space | Pause or resume. The counter tracks new complete lines while paused. |
| / | Show lines containing a literal string, ignoring case. Enter `*` to clear. |
| I | Filter by `error`, `warning`, `block`, `wallet`, `net` or text such as `[validation]`. Enter `all` to clear. |
| F | Open Forks. |
| G | Jump to a physical line number starting at 1, or to a timestamp. |
| R | Check the log again when connected. |
| Esc | Cancel a prompt or scan, otherwise leave Debug. |

Search and filter apply together. A jump shows the first matching entry at or
after the target. Times use the clock printed in the log. Enter a date such as
`2026-12-19 09:15:00` or just `09:15` for the latest dated day. Journal line
numbers refer to the current journal window.

The viewer reads files in chunks, follows replacement and truncation, and
wraps long entries. It marks individual lines over 16 KiB as truncated. Large
searches may take time. **Esc** cancels a scan and **End** reloads recent
matches.

## Status

The status page refreshes every five seconds while open. Use **R** to refresh
manually and the same scrolling keys to explore the page. It shows RPC
connectivity, uptime, chain progress, indexes, warnings, peer counts and
mempool usage where supported. Index percentages compare the indexed height
with the local block height. The daemon supplies the sync state.

### Warnings on Home and Status

Home shows active warnings above the menu. If space runs out, open
**Debug** and select **Status** with **Tab** to read the full list.
The following thresholds are the defaults.

- A synchronized node with equal block and header heights gets a warning
  after more than 60 minutes without a new block. Until the first block
  arrives, the viewer uses the block timestamp and labels this estimate.
- Five consecutive minutes with zero peers trigger a warning. A peer
  connection or an interruption in RPC monitoring resets the timer.
- The local block volume gets a yellow warning at 10% free space and a
  red warning at 5%. The calculation excludes space reserved for the system.
  Home checks every 30 seconds. Only a volume with detected block files
  qualifies. See **Block storage** below if the path is missing.
- Other warnings cover node messages, an initial block download still
  active after an hour of node uptime, and a mainnet difficulty drop of
  at least 50% compared with 144 blocks earlier (576 for Litecoin).
- When the node reports a software expiration date, Status shows it in
  local time. Home warns in yellow starting 42 days before that date
  and in red from 14 days before expiration onward.

#### Configuring the warnings

Press **End** on the status page to see **Warning thresholds**. This section
shows the file loaded at startup, or indicates that built-in defaults are in
use. It lists the effective limits, including the comparison interval for
the selected coin. Refreshing Status does not reload the file.

The viewer reads an optional file beside the RPC configuration at startup.
For `--config /home/andreas/bitcoin.conf` it looks for
`/home/andreas/bitcoin.alerts.conf`. For `bch.conf` it looks for
`bch.alerts.conf` in the same directory. Keep these settings separate from
the node's own configuration.

Copy [alerts.conf.example](alerts.conf.example) or create a file containing
just the settings you want to change. This example waits 10 minutes for
peers and warns when free space falls to 15% (yellow) or 7.5% (red).

```ini
no_peers_minutes = 10
free_space_warning_percent = 15
free_space_critical_percent = 7.5
```

Use `--alerts FILE` to select a different file for a run. It replaces the
automatically selected file. Omitted values keep their built-in defaults.

```sh
python3 main.py --config /home/andreas/bitcoin.conf --alerts ~/my-alerts.conf
```

Days, minutes and block counts must be positive whole numbers. Percentages
must be greater than zero and at most 100. Use a decimal point and omit the
percent sign. Each critical threshold must be at or below its warning
threshold, including when one of the two uses its default. Invalid settings
produce a startup error. Restart coind-ncurses to apply changes. The node
can keep running.

### Network and system

**Network & mempool** counts incoming and outgoing connections for IPv4, IPv6
and Tor. Additional networks appear when connected. Each update uses the full
peer list, regardless of the filter in Peers. If `getpeerinfo` is unavailable,
the totals come from `getnetworkinfo` where supported.

**Tor proxy** shows the endpoint reported by the node. **Active** indicates
an outgoing Tor connection for the proxy or an incoming Tor connection for
the **Onion service**. With no such connection, **Configured** indicates a
proxy setting and **Address listed** means the node reports a local onion
address. Each local onion address appears on its own line without a port
so you can copy it. The viewer does not make a separate reachability test.

For a loopback RPC endpoint the local section shows the data volume and
available host metrics. Linux can also provide CPU usage, RAM, swap, thermal
zone 0 and the daemon's resident memory. CPU usage requires two samples.
The viewer checks the PID file and process name before displaying daemon memory.
With a tunnel to a remote node, local metrics describe the machine running
the viewer. Non-loopback endpoints omit local metrics.

### Block storage

**Blocks path** shows the resolved directory containing the node's block files.
**Blocks volume** shows used, available and total space on that filesystem.
The percentage uses space available to ordinary users and excludes filesystem
reserves. When the data directory and the block files share a filesystem,
**Data + blocks** shows its usage once. **Chain size** remains the node's
estimate of the size of its block and undo files.

On Linux the viewer checks the running daemon's open block files and directory
lock when permissions allow. It also checks the configured `blocksdir`, the
network's data directory and directories identified by the log and configuration
paths. It verifies the presence of `blk*.dat` files and follows directory
symlinks. An index alone cannot identify the storage volume.

If automatic detection reports `n/a`, point the viewer at the directory
containing the block files. For example, if they are in
`/mnt/disk/bitcoin/blocks`, run

```sh
python3 main.py --blocksdir /mnt/disk/bitcoin/blocks
```

This option affects only the status display. It leaves the node configuration
and all files in place.
