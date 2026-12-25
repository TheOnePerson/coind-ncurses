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
