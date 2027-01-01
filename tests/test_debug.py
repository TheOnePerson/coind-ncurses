import io
import os
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import curses
import debug_view
import diagnostics
import footer
import global_mod as g
import hotkey
import interface
import logview
import process
import rpc
from anycoinrpc.authproxy import JSONRPCException


class LogTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, 'debug.log')
        self.reader = logview.LogView(self.path)
        self.addCleanup(self.reader.close)
        self.reader.resize(77, 5)

    def rows(self):
        self.reader.poll(True)
        for _ in range(500):
            if not self.reader.scan:
                break
            self.reader.poll()
        self.assertIsNone(self.reader.scan)
        start = self.reader.top
        return [r[2] for r in self.reader.rows[start:start + self.reader.height]]

    def scan_step(self):
        # Allow exactly one checkpoint per UI tick, independent of CPU speed.
        with patch('logview.time.monotonic', side_effect=[0, 0, 1]):
            self.assertTrue(self.reader.poll())
        return self.reader.scan_progress

    def test_scans_agree_across_chunk_boundaries_and_partial_utf8_lines(self):
        data = ('\n\nabc\r\nGrüße\n' + 'x' * 17000 + '\nend').encode()
        with patch.object(logview, 'CHUNK', logview.MAX_LINE + 8):
            forward = [r for r in logview.lines(io.BytesIO(data), 0, len(data)) if r[2] is not None]
            backward = [r for r in logview.lines(io.BytesIO(data), 0, len(data), True) if r[2] is not None]
        self.assertEqual(forward, backward[::-1])
        self.assertEqual([entry[2] for entry in forward[:4]], ['', '', 'abc', 'Grüße'])
        self.assertTrue(forward[-2][2].endswith('[line truncated]'))

    def test_paused_view_stable_and_live_tail_replaces_incomplete_line(self):
        self.path.write_bytes(b'old\npart')
        self.assertEqual(self.rows(), ['old', 'part'])
        with self.path.open('ab') as stream:
            stream.write(b'ial\n')
        self.assertEqual(self.rows(), ['old', 'partial'])
        self.reader.follow = False
        with self.path.open('ab') as stream:
            stream.write(b'first\nsecond\n')
        self.assertEqual(self.rows(), ['old', 'partial'])
        self.assertEqual(self.reader.new, 2)
        self.reader.live()
        self.assertEqual(self.rows(), ['old', 'partial', 'first', 'second'])
        self.assertEqual(self.reader.new, 0)

    def test_rotation_truncation_missing_file_and_recovery(self):
        self.rows()
        self.assertTrue(self.reader.error)
        self.path.write_bytes(b'abc\n')
        self.assertEqual(self.rows(), ['abc'])
        self.assertFalse(self.reader.error)
        self.path.write_bytes(b'changed even after regrowth\n')
        self.assertEqual(self.rows(), ['changed even after regrowth'])
        self.path.write_bytes(b'x')
        self.assertEqual(self.rows(), ['x'])
        self.path.unlink()
        self.path.write_bytes(b'different\n')
        self.assertEqual(self.rows(), ['different'])

    def test_paging_large_file_both_directions_and_wrapped_lines(self):
        self.path.write_bytes(b''.join(b'%d\n' % i for i in range(1200)))
        self.assertEqual(self.rows()[-1], '1199')
        for number in range(1190, -1, -5):
            self.reader.scroll(-5)
            self.assertEqual(self.rows()[0], str(number))
            self.assertLessEqual(len(self.reader.rows), 192)
        for number in range(5, 1200, 5):
            self.reader.scroll(5)
            self.assertEqual(self.rows()[0], str(number))
        self.reader.home()
        self.assertEqual(self.rows()[0], '0')
        self.reader.live()
        self.assertTrue(self.reader.follow)
        self.assertEqual(self.rows()[0], '1195')
        self.path.write_bytes(b'hash=' + b'a' * 180 + b'\n')
        self.assertEqual(''.join(self.rows()), 'hash=' + 'a' * 180)

    def test_search_filter_colors_and_new_matches(self):
        self.path.write_bytes(b'UpdateTip: new best=123\n[net] peer=3\n'
                              b'Warning: low disk\n[walletdb] ok\nERROR: fail\n')
        self.rows()
        self.assertEqual([r[3] for r in self.reader.rows], [1, 2, g.PALE_YELLOW_PAIR, 4, 3])
        self.reader.set_filter('warnings')
        self.assertEqual(self.rows(), ['Warning: low disk'])
        self.reader.search('DISK')
        self.assertEqual(self.rows(), ['Warning: low disk'])
        self.reader.set_filter('[net]')
        self.assertFalse(self.rows())
        with self.path.open('ab') as stream:
            stream.write(b'[net] disk\n[net] next\n')
        self.assertEqual(self.rows(), ['[net] disk'])
        self.reader.search('')
        self.assertEqual(len(self.rows()), 3)
        self.reader.set_filter('blocks')
        self.assertEqual(self.rows(), ['UpdateTip: new best=123'])

    @patch('curses.color_pair', new=lambda color: color << 8)
    def test_wrapped_log_warnings_use_pale_yellow_without_bold(self):
        self.path.write_bytes(b'WARN ' + b'x' * 90 + b'\n')
        rows = self.rows()
        self.assertGreater(len(rows), 1)
        win = Mock()
        win.getmaxyx.return_value = (10, 79)
        with patch.multiple(g, x=79, y=11):
            hints = debug_view._log_hints(self.reader.width)
            debug_view._draw_log(win, {}, self.reader, hints)
        for y, row in enumerate(rows, 3 + len(hints)):
            win.addstr.assert_any_call(y, 1, row, curses.color_pair(g.PALE_YELLOW_PAIR))

    def test_large_append_has_no_gap_and_jump_skips_whole_chunks(self):
        self.path.write_bytes(b'old\n')
        self.assertEqual(self.rows(), ['old'])
        with self.path.open('ab') as stream:
            stream.write(b''.join(b'%d\n' % i for i in range(25000)))
        self.assertEqual(self.rows()[-1], '24999')
        for n in range(24990, 24875, -5):
            self.reader.scroll(-5)
            self.assertEqual(self.rows()[0], str(n))
        self.reader.jump('24999')
        self.assertEqual(self.rows()[0], '24997')

    def test_jump_by_physical_line_time_or_last_day_and_bad_target(self):
        data = ['2026-01-01T22:42:00Z first', '', '2026-01-02T03:04:59.023Z middle',
                '2026-01-02T11:00:00Z last']
        self.path.write_bytes(('\n'.join(data) + '\n').encode())
        self.rows()
        for query, answer in [('1', 0), ('2', 1), ('2026-01-02 03:04', 2),
                              ('03:04:59', 2), ('2026-01-02T10:00:59Z', 3)]:
            self.reader.jump(query)
            self.assertFalse(self.reader.follow)
            self.assertEqual(self.rows()[0], data[answer])
        for bad in ('99', '0', 'yesterday', '25:01'):
            self.reader.jump(bad)
            self.assertEqual(self.rows()[0], data[3])
            self.assertTrue(self.reader.notice)

    def test_search_progress_counts_bytes_in_both_directions_and_resets(self):
        self.path.write_bytes(b'first\n' * 256 + b'x\n' * 512)
        self.rows()
        self.reader.search('first')
        self.assertEqual(self.reader.scan_progress, 0)
        self.assertEqual(self.scan_step(), 0.2)
        self.assertEqual(self.scan_step(), 0.4)
        self.assertEqual(self.rows(), ['first'] * 5)
        self.assertIsNone(self.reader.scan_progress)

        self.reader.search('absent')
        self.reader.home()
        self.assertEqual(self.scan_step(), 0.6)
        self.assertEqual(self.scan_step(), 0.8)
        self.assertFalse(self.rows())
        self.assertIsNone(self.reader.scan_progress)

    def test_progress_across_chunks_and_line_or_time_jumps(self):
        self.path.write_bytes(b'x' * (4 * logview.CHUNK))
        self.rows()
        self.reader.search('absent')
        self.assertEqual(self.scan_step(), 0.25)
        self.reader.jump('2')
        self.assertEqual(self.scan_step(), 0.25)
        self.reader.jump('12:00')
        # With no timestamp the clock lookup scans backwards, then forwards.
        self.assertEqual([self.scan_step() for _ in range(7)], [i / 8 for i in range(1, 8)])
        self.assertFalse(self.rows())
        self.assertIsNone(self.reader.scan_progress)

    def test_paging_progress_uses_only_the_range_outside_the_loaded_page(self):
        self.path.write_bytes(b'x\n' * 512 + b'hit\n' * 64 + b'x\n' * 512)
        self.rows()
        self.reader.search('hit')
        self.assertEqual(self.rows(), ['hit'] * 5)
        self.reader.scroll(-64)
        self.assertEqual(self.scan_step(), 0.5)
        self.reader.home()
        self.assertEqual(self.rows(), ['hit'] * 5)
        self.reader.scroll(64)
        self.assertEqual(self.scan_step(), 0.5)

    def test_sparse_search_can_be_cancelled_and_retains_bounded_page(self):
        self.path.write_bytes(b'line\n' * 350000)
        self.rows()
        self.reader.search('absent')
        self.assertGreater(self.scan_step(), 0)
        self.assertIsNotNone(self.reader.scan)
        self.reader.cancel()
        self.assertIsNone(self.reader.scan)
        self.assertIsNone(self.reader.scan_progress)
        self.assertFalse(self.reader.rows)

    def test_control_codes_and_escape_sequences_are_never_sent_to_the_terminal(self):
        self.path.write_bytes(b'warning: \x1b[2Jhost\x00\n')
        self.assertEqual(self.rows(), [r'warning: \x1b[2Jhost\x00'])

    @patch('logview.os.set_blocking')
    @patch('logview.subprocess.Popen')
    def test_journal_uses_arguments_and_only_keeps_bounded_history(self, popen, blocking):
        proc = popen.return_value
        proc.poll.return_value = None
        proc.stdout.read.side_effect = [b'hello\n' * 10002 + b'par', None, b'tial\n', None]
        journal = logview.Journal('bitcoind.service')
        with patch('logview.os.name', 'posix'):
            self.assertEqual(journal.read(), 10002)
            self.assertEqual(journal.read(), 1)
        self.assertEqual(len(journal.entries), 10000)
        self.assertEqual(journal.entries[-1], b'partial\n')
        self.assertIn('--unit=bitcoind.service', popen.call_args.args[0])
        self.assertFalse(popen.call_args.kwargs.get('shell'))
        journal.close()
        proc.terminate.assert_called_once()
        proc.stdout.close.assert_called_once()


class DebugViewTests(unittest.TestCase):
    @patch('curses.color_pair', new=lambda color: color << 8)
    @patch('footer.draw_window')
    @patch('curses.newwin')
    def test_log_hints_and_page_height_follow_window_width(self, newwin, footer_draw):
        win = newwin.return_value
        log = logview.LogView('debug.log')
        log.rows = [(i, i + 1, 'entry %d' % i, 0) for i in range(50)]
        state = dict(mode='debug', log=log)
        for width, count in ((79, 2), (107, 2), (108, 1), (130, 1), (80, 2)):
            with self.subTest(width=width), patch.multiple(g, x=width, y=11):
                win.reset_mock()
                win.getmaxyx.return_value = (10, width)
                debug_view.draw_window(state, None, None, update=False)
                win.addstr.assert_any_call(2, 1, 'Filter: all    Search: -', 0)
                hints = [call.args for call in win.addstr.call_args_list if 3 <= call.args[0] < 3 + count]
                self.assertEqual([row[0] for row in hints], list(range(3, 3 + count)))
                for y, x, text, style in hints:
                    self.assertTrue(text.startswith('(') and text.endswith(')'))
                    self.assertEqual(x + len(text), width - 1)
                    self.assertEqual(style, curses.A_BOLD | curses.color_pair(5))
                self.assertIn('Up/Down', hints[0][2])
                self.assertIn('R:refresh', hints[-1][2])
                win.addstr.assert_any_call(3 + count, 1, 'entry 0', 0)
                win.addstr.assert_any_call(9, 1, 'entry %d' % (6 - count), 0)
                win.addstr.assert_any_call(9, 0, 'v', curses.color_pair(5))
                with patch.object(log, 'poll'):
                    debug_view.handle_key(curses.KEY_NPAGE, state, None, None)
                    self.assertEqual(log.top, 7 - count)
                    win.addstr.assert_any_call(3 + count, 0, '^', curses.color_pair(5))
                    debug_view.handle_key(curses.KEY_PPAGE, state, None, None)
                    self.assertEqual(log.top, 0)

    def test_log_cancel_hint_wraps_only_if_needed(self):
        for width, count in ((79, 2), (124, 2), (125, 1)):
            hints = debug_view._log_hints(width - 2, scanning=True)
            self.assertEqual(len(hints), count)
            self.assertTrue(hints[-1].endswith('Esc:cancel scan)'))
            self.assertTrue(all(len(line) <= width - 2 for line in hints))

    @patch('curses.color_pair', new=lambda color: color << 8)
    def test_header_colors_and_right_alignment(self):
        win = Mock()
        log = logview.LogView()
        for width in (79, 130):
            win.getmaxyx.return_value = (10, width)
            for follow, count, label, color, scanning in (
                    (True, 0, 'LIVE', 1, False),
                    (False, 1, 'PAUSED   +1 line', 5, False),
                    (False, 42, 'PAUSED   +42 lines', 5, True)):
                log.follow, log.new, log.scan = follow, count, scanning
                log.scan_progress = 0.375 if scanning else None
                win.reset_mock()
                with patch.object(g, 'x', width):
                    debug_view._draw_header(win, log)
                hints = '(Tab: Status, Esc: cancel)' if scanning else '(Tab: Status, Esc: back)'
                win.addstr.assert_any_call(0, 1, 'Debug / Log', curses.A_BOLD)
                win.addstr.assert_any_call(0, width - len(hints) - 1, hints, curses.A_BOLD)
                win.addstr.assert_any_call(0, 16, label, curses.A_BOLD | (color << 8))
                if scanning:
                    progress = '  scan 37.5 %' if width == 79 else '  scanning... (37.5 %)'
                    win.addstr.assert_any_call(0, 16 + len(label), progress, curses.A_BOLD)
                    self.assertLess(16 + len(label) + len(progress), width - len(hints) - 1)

            win.reset_mock()
            with patch.object(g, 'x', width):
                debug_view._draw_header(win)
            hints = '(Tab: Log, R: refresh, Esc: back)'
            win.addstr.assert_any_call(0, 1, 'Debug / Status', curses.A_BOLD)
            win.addstr.assert_any_call(0, width - len(hints) - 1, hints, curses.A_BOLD)

    @patch('hotkey.forks.draw_window')
    @patch('debug_view.draw_window')
    @patch('debug_view.getstr.getstr', return_value='wallet')
    def test_filter_and_forks_have_separate_shortcuts(self, prompt, draw, forks):
        window, requests = Mock(), Queue()
        with patch.object(g, 'y', 24):
            for key in 'iI':
                state = dict(mode='debug')
                window.getch.return_value = ord(key)
                hotkey.check(state, window, requests)
                self.assertEqual(state['log'].filter, 'wallet')
                self.assertEqual(state['mode'], 'debug')
            self.assertTrue(requests.empty())
            prompt.reset_mock()
            for key in 'fF':
                state = dict(mode='debug')
                window.getch.return_value = ord(key)
                hotkey.check(state, window, requests)
                self.assertEqual(state['mode'], 'forks')
                self.assertEqual(requests.get_nowait(), 'getchaintips')
            prompt.assert_not_called()


class DiagnosticsTests(unittest.TestCase):
    def test_log_priority_and_config_directory_fallback(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / 'data'
            data.mkdir()
            config = root / 'settings' / 'node.conf'
            config.parent.mkdir()
            config.touch()
            neighbor = config.with_name('debug.log')
            neighbor.touch()
            default = data / 'debug.log'
            explicit = root / 'other.log'
            cfg = dict(datadir=str(data))

            self.assertEqual(diagnostics.options(cfg, config=config)['path'], neighbor)
            self.assertEqual(diagnostics.options(cfg, explicit, config=config)['path'], neighbor)
            self.assertEqual(diagnostics.options(cfg, data, config=config)['path'], neighbor)
            default.touch()
            self.assertEqual(diagnostics.options(cfg, explicit, config=config)['path'], default)
            explicit.touch()
            self.assertEqual(diagnostics.options(cfg, explicit, config=config)['path'], explicit)
            with patch('diagnostics.os.access', side_effect=lambda path, mode: path == neighbor):
                self.assertEqual(diagnostics.options(cfg, explicit, config=config)['path'], neighbor)
            self.assertIsNone(diagnostics.options(cfg, journal='bitcoind', config=config)['path'])
            self.assertIsNone(diagnostics.options(dict(cfg, nodebuglogfile='1'), config=config)['path'])
            self.assertIsNone(diagnostics.options(dict(cfg, rpcip='node.example'), config=config)['path'])

    def test_log_created_next_to_config_after_startup(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = dict(datadir=str(root / 'data'))
            state = dict(debug_options=diagnostics.options(cfg, config=root / 'node.conf'))
            log = debug_view._log(state)
            self.addCleanup(log.close)
            log.poll()
            self.assertTrue(log.error)
            (root / 'debug.log').write_bytes(b'Node started\n')
            log.next_poll = 0
            debug_view._log(state).poll()
            self.assertFalse(log.error)
            self.assertEqual(log.path, root / 'debug.log')
            self.assertEqual(log.rows[0][2], 'Node started')

    @patch('curses.color_pair', new=lambda color: color << 8)
    def test_status_hints_and_scroll_markers_follow_height_and_wrapping(self):
        state = {}
        win = Mock()

        def check_status(height, width=80, above=False, below=False):
            win.reset_mock()
            win.getmaxyx.return_value = (height - 1, width)
            with patch.multiple(g, x=width, y=height):
                debug_view._draw_status(win, state)
            style = curses.A_BOLD | curses.color_pair(5)
            expected = [(1, 1, 'Refresh: 5s', style)]
            if above or below:
                hint = '(Up/Down, PgUp/PgDn, Home/End)'
                expected.append((1, width - 1 - len(hint), hint, style))
            self.assertEqual([call.args for call in win.addstr.call_args_list if call.args[0] == 1],
                             expected)
            win.addstr.assert_any_call(2, 1, 'line', 0)
            markers = [call.args[:3] for call in win.addstr.call_args_list if call.args[1] == 0]
            self.assertEqual(markers, ([(2, 0, '^')] if above else []) +
                             ([(height - 2, 0, 'v')] if below else []))

        rows = [('line', 0)] * 20 + [('X' * 78, 0)]
        with patch('diagnostics.status_rows', return_value=rows):
            check_status(33)
            check_status(24)
            win.addstr.assert_any_call(22, 1, 'X' * 78, 0)
            check_status(23, below=True)
            state['debug_top'] = 1
            check_status(11, above=True, below=True)
            check_status(24, width=79, above=True)
            check_status(24)
            self.assertEqual(state['debug_top'], 0)

    def test_paths_remote_rpc_and_disabled_logging(self):
        with TemporaryDirectory() as directory:
            cfg = dict(datadir=directory, chain='regtest', debuglogfile='custom.log', rpcpassword='secret')
            settings = diagnostics.options(cfg)
            self.assertEqual(settings['path'], Path(directory, 'regtest', 'custom.log'))
            self.assertNotIn('secret', repr(settings))
            self.assertIsNone(diagnostics.options(dict(cfg, nodebuglogfile='1'))['path'])
            remote = dict(cfg, rpcconnect='bitcoin.example')
            self.assertIsNone(diagnostics.options(remote)['path'])
            other = diagnostics.options(remote, 'mapped.log')
            self.assertFalse(other['local'])
            self.assertEqual(other['path'], Path('mapped.log'))
            self.assertIn('Remote', diagnostics.host_rows(other, {})[0])

    def test_optional_methods_and_actual_index_heights(self):
        node = Mock()
        node.getnetworkinfo.return_value = dict(connections=4, connections_in=1, connections_out=3)
        node.getblockchaininfo.return_value = dict(blocks=1000, headers=1002, verificationprogress=0.98)
        node.getindexinfo.return_value = {'basic block filter index': dict(synced=False, best_block_height=125)}
        node.uptime.return_value = 90100
        node.getmempoolinfo.side_effect = JSONRPCException(dict(code=-32601, message='unsupported'))
        data = rpc.diagnostics(node)
        self.assertNotIn('getmempoolinfo', data)
        with patch.object(g, 'coinmode', 'BTC'):
            text = '\n'.join(row for row, _ in diagnostics.status_rows(dict(online=True, diagnostics=data)))
        for expected in ('Gap 2', '1d 01:01:40', '12.50%', 'syncing', 'txindex', 'disabled', '1 in / 3 out'):
            self.assertIn(expected, text)
        node.getindexinfo.side_effect = JSONRPCException(dict(code=403, message='restricted'))
        self.assertNotIn('getindexinfo', rpc.diagnostics(node))
        self.assertIn('unavailable', list(diagnostics.index_rows(None, 100))[0][0])
        self.assertIn('synced', list(diagnostics.index_rows({'txindex': dict(synced=True, best_block_height=0)}, 0))[0][0])

    def test_pi_metrics_and_pid_validation(self):
        with TemporaryDirectory() as directory, patch.object(g, 'rpc_deamon', 'bitcoind'):
            root = Path(directory)
            (root / 'meminfo').write_text('MemTotal: 2048 kB\nMemAvailable: 1024 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB')
            (root / 'temp').write_text('54300')
            (root / 'bitcoind.pid').write_text('42\n')
            (root / '42').mkdir()
            (root / '42/status').write_text('Name: bitcoind\nVmRSS: 512 kB\n')
            (root / 'stat').write_text('cpu 2 0 0 8 0 0 0 0')
            args = (diagnostics.options(dict(datadir=directory)), {}, root, root / 'temp')
            diagnostics.host_rows(*args)
            (root / 'stat').write_text('cpu 5 0 0 15 0 0 0 0')
            rows = '\n'.join(diagnostics.host_rows(*args))
            for expected in ('1.0 MiB used', '54.3 C', '30.0%', '512.0 KiB', 'PID 42'):
                self.assertIn(expected, rows)
            (root / '42/status').write_text('Name: unrelated\nVmRSS: 512 kB\n')
            self.assertNotIn('PID 42', '\n'.join(diagnostics.host_rows(*args)))


class StorageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.data = self.root / 'data'
        self.data.mkdir()
        self.disk = self.root / 'external drive'
        self.proc = self.root / 'proc'
        self.cfg = dict(datadir=str(self.data))

    def blocks(self, path, number=0):
        path.mkdir(parents=True, exist_ok=True)
        (path / ('blk%05d.dat' % number)).touch()
        return path

    def rows(self, options, **kwargs):
        return diagnostics.host_rows(options, {}, self.proc, self.root / 'temp', **kwargs)

    def test_explicit_core_blocksdir_network_and_pruned_blocks(self):
        self.blocks(self.data / 'regtest' / 'blocks')
        path = self.blocks(self.disk / 'regtest' / 'blocks', number=271)
        settings = diagnostics.options(dict(self.cfg, blocksdir=str(self.disk)))
        rows = self.rows(settings, chain='regtest')
        self.assertIn('Blocks path   %s' % path, rows)
        self.assertIn('Data + blocks', rows[1])
        self.assertIn('used', rows[1])
        self.assertIn('free', rows[1])
        self.assertIn('total', rows[1])
        self.assertFalse(any(row.startswith('Data volume') for row in rows))

    def test_index_alone_is_not_block_storage_and_new_files_are_detected(self):
        (self.data / 'blocks' / 'index').mkdir(parents=True)
        settings = diagnostics.options(self.cfg, config=self.disk / 'bitcoin.conf')
        self.assertIn('Blocks volume n/a', self.rows(settings)[1])
        path = self.blocks(self.disk / 'blocks')
        self.assertIn('Blocks path   %s' % path, self.rows(settings))
        (path / 'blk00000.dat').unlink()
        self.assertIn('Blocks volume n/a', self.rows(settings)[1])

    def test_rpc_log_directory_is_a_hint_and_rpc_commands_are_not_kept(self):
        self.blocks(self.data / 'blocks')
        node = Mock()
        node.getrpcinfo.return_value = dict(logpath=str(self.disk / 'debug.log'),
                                           active_commands=[dict(method='unused')])
        sample = rpc.diagnostics(node)
        self.assertNotIn('getrpcinfo', sample)
        settings = diagnostics.options(self.cfg)
        self.assertIn('Blocks path   %s' % (self.data / 'blocks'),
                      self.rows(settings, logpath=sample['logpath']))
        actual = self.blocks(self.disk / 'blocks')
        self.assertIn('Blocks path   %s' % actual, self.rows(settings, logpath=sample['logpath']))
        node.getrpcinfo.side_effect = JSONRPCException(dict(code=-32601, message='unsupported'))
        self.assertNotIn('logpath', rpc.diagnostics(node))

    def test_running_daemon_block_lock_overrides_stale_config_and_is_rechecked(self):
        stale = self.blocks(self.data / 'blocks')
        active = self.blocks(self.disk / 'blocks')
        (self.data / 'bitcoind.pid').write_text('75\n')
        fd = self.proc / '75' / 'fd'
        fd.mkdir(parents=True)
        (fd / '10').touch()
        status = fd.parent / 'status'
        status.write_text('Name: bitcoind\n')
        with patch.object(g, 'rpc_deamon', 'bitcoind'), patch(
                'diagnostics.os.readlink', return_value=str(active / '.lock')):
            settings = diagnostics.options(self.cfg)
            self.assertIn('Blocks path   %s' % active, self.rows(settings))
            status.write_text('Name: other\n')
            self.assertIn('Blocks path   %s' % stale, self.rows(settings))

    def test_rpc_network_does_not_pick_up_the_mainnet_process(self):
        mainnet = self.blocks(self.data / 'blocks')
        regtest = self.blocks(self.disk / 'regtest' / 'blocks')
        (self.data / 'bitcoind.pid').write_text('75\n')
        (self.proc / '75').mkdir(parents=True)
        (self.proc / '75' / 'status').write_text('Name: bitcoind\n')
        with patch.object(g, 'rpc_deamon', 'bitcoind'), patch(
                'diagnostics._active_blocks', side_effect=lambda daemon: mainnet if daemon else None):
            settings = diagnostics.options(self.cfg)
            rows = self.rows(settings, chain='regtest', logpath=str(regtest.parent / 'debug.log'))
            self.assertIn('Blocks path   %s' % regtest, rows)

    def test_rpc_logpath_updates_status_immediately_without_an_extra_request(self):
        folder = self.blocks(self.disk / 'blocks')
        state = dict(online=True, debug_options=diagnostics.options(self.cfg))
        requests = Queue()
        with patch('debug_view.time.monotonic', return_value=100):
            self.assertTrue(debug_view._status(state, requests))
            self.assertIn('Blocks volume n/a', state['host_rows'][1])
            state['diagnostics'] = {'logpath': str(self.disk / 'debug.log')}
            state['diagnostics_pending'] = False
            self.assertTrue(debug_view._status(state, requests))
            self.assertIn('Blocks path   %s' % folder, state['host_rows'])
            self.assertFalse(debug_view._status(state, requests))
            self.assertEqual(requests.qsize(), 1)

    @unittest.skipUnless(os.name == 'posix', 'POSIX symlink')
    def test_blocks_symlink_resolves_to_real_directory(self):
        real = self.blocks(self.disk / 'block-files')
        (self.data / 'blocks').symlink_to(real, target_is_directory=True)
        self.assertIn('Blocks path   %s' % real, self.rows(diagnostics.options(self.cfg)))

    def test_separate_filesystems_and_reserved_space(self):
        data, blocks = Mock(), Mock()
        data.stat.return_value.st_dev = 1
        blocks.stat.return_value.st_dev = 2
        gib = 1024 ** 3
        volumes = [Mock(total=58*gib, used=8*gib, free=49*gib),
                   Mock(total=930*gib, used=810*gib, free=90*gib)]
        with patch('diagnostics.shutil.disk_usage', side_effect=volumes) as usage:
            rows = list(diagnostics._volume_rows(data, blocks))
        self.assertEqual(usage.call_args.args[0], blocks)
        self.assertIn('49.0 GiB free of 58.0 GiB', rows[0])
        self.assertIn('810.0 GiB used (90.0%)   90.0 GiB free   930.0 GiB total', rows[2])

    def test_override_and_remote_endpoint(self):
        self.blocks(self.data / 'blocks')
        custom = self.blocks(self.disk / 'block files')
        settings = diagnostics.options(self.cfg, blocksdir=custom)
        self.assertIn('Blocks path   %s' % custom, self.rows(settings))
        wrong = diagnostics.options(self.cfg, blocksdir=self.root / 'absent')
        self.assertIn('Blocks volume n/a', self.rows(wrong)[1])
        remote = diagnostics.options(dict(self.cfg, rpcip='node.example'), blocksdir=custom)
        with patch('diagnostics.shutil.disk_usage') as usage:
            self.assertIn('Remote', self.rows(remote)[0])
            usage.assert_not_called()


class NetworkStatusTests(unittest.TestCase):
    def setUp(self):
        self.node = Mock()
        self.onion = dict(name='onion', proxy='127.0.0.1:9050', limited=False, reachable=True)
        self.local = 'a' * 56 + '.onion'
        self.net = dict(connections=4, connections_in=1, connections_out=3,
                        networks=[dict(name='ipv4', proxy='other'), self.onion],
                        networkactive=True, localaddresses=[dict(address=self.local, port=8333)])
        self.node.getnetworkinfo.return_value = self.net
        self.node.getpeerinfo.return_value = []
        self.node.getblockchaininfo.return_value = {}
        self.node.getindexinfo.return_value = {}
        self.node.getmempoolinfo.return_value = dict(size=42)
        self.node.uptime.return_value = 10

    def rows(self, online=True):
        data = rpc.diagnostics(self.node)
        rows = list(diagnostics.status_rows(dict(online=online, diagnostics=data)))
        return {text[:14].strip(): (text[14:].strip(), color)
                for text, color in rows if len(text) > 14}

    def test_connections_counted_from_one_sample_without_copying_peer_addresses(self):
        self.node.getpeerinfo.return_value = [
            dict(network='ipv4', inbound=True), dict(addr='192.0.2.1:8333', inbound=False),
            dict(addr='[2001:db8::1]:8333', inbound=False),
            dict(network='onion', addr='127.0.0.1:51234', inbound=True),
            dict(addr='example.onion:8333', inbound=False), dict(network='i2p', inbound=True)]
        rows = self.rows()
        self.node.getpeerinfo.assert_called_once_with()
        self.assertEqual(rows['Peers'][0], '6 total   3 in / 3 out   Network active yes')
        self.assertEqual(rows['IPv4'][0], '2 peers   1 in / 1 out')
        self.assertEqual(rows['IPv6'][0], '1 peer    0 in / 1 out')
        self.assertEqual(rows['Tor'][0], '2 peers   1 in / 1 out')
        self.assertEqual(rows['I2P'][0], '1 peer    1 in / 0 out')
        self.assertEqual(rows['Tor proxy'], ('127.0.0.1:9050   Active', 1))
        self.assertEqual(rows['Onion service'], ('Active', 1))
        self.assertEqual(rows['Onion address'], (self.local, 0))
        self.assertNotIn('example.onion', repr(rpc.diagnostics(self.node)))
        self.assertIn('42 tx', rows['Mempool'][0])
        cached = self.rows(online=False)
        self.assertEqual(cached['Tor proxy'], ('127.0.0.1:9050   Active (cached)', 0))
        self.assertEqual(cached['Onion service'], ('Active (cached)', 0))

    @patch('curses.color_pair', return_value=0)
    def test_onion_addresses_fit_one_line_each_at_minimum_width(self, colors):
        second = 'b' * 56 + '.onion'
        self.net['localaddresses'].extend([
            dict(address='192.0.2.1'), dict(address='2001:db8::1'),
            dict(address=self.local, port=18333), dict(address=second + ':8333')])
        state = dict(online=True, diagnostics=rpc.diagnostics(self.node))
        win = Mock()
        win.getmaxyx.return_value = (33, 79)
        with patch.multiple(g, x=79, y=34):
            debug_view._draw_status(win, state)
        lines = [call.args[2] for call in win.addstr.call_args_list if call.args[0] >= 2]
        start = lines.index('Onion service Address listed') + 1
        self.assertEqual(lines[start:start+2], ['Onion address ' + self.local, 'Onion address ' + second])
        self.assertTrue(lines[start+2].startswith('Mempool'))

    def test_status_uses_fresh_unfiltered_counts_without_changing_peer_selection(self):
        state = dict(interface.init_state(), online=True, mode='debug', diagnostics_pending=True)
        view = state['peer_view']
        view.filter = 'Tor'
        view.receive([dict(id=7, network='onion', inbound=True)])
        self.node.getpeerinfo.return_value = [dict(network='ipv6', inbound=False)]
        events = Queue()
        rpc.handle_request(self.node, events, 'diagnostics', 320100, 0)
        process.queue(state, None, events)
        self.assertFalse(state['diagnostics_pending'])
        self.assertEqual(view.filter, 'Tor')
        self.assertEqual(view.rows[view.cursor]['id'], 7)
        rows = [text for text, _ in diagnostics.status_rows(state)]
        self.assertIn('IPv6          1 peer    0 in / 1 out', rows)
        self.assertIn('Tor           0 peers   0 in / 0 out', rows)

    def test_idle_service_and_proxy_are_independent(self):
        rows = self.rows()
        for network in ('IPv4', 'IPv6', 'Tor'):
            self.assertEqual(rows[network][0], '0 peers   0 in / 0 out')
        self.assertEqual(rows['Tor proxy'], ('127.0.0.1:9050   Configured', 0))
        self.assertEqual(rows['Onion service'], ('Address listed', 0))
        self.node.getpeerinfo.return_value = [dict(network='onion', inbound=True)]
        self.onion.update(limited=True, reachable=False)
        rows = self.rows()
        self.assertIn('Restricted', rows['Tor proxy'][0])
        self.assertEqual(rows['Onion service'], ('Active', 1))
        self.net.update(localaddresses=[dict(address='192.0.2.12')])
        self.onion.update(limited=False, reachable=True)
        self.node.getpeerinfo.return_value = [dict(network='onion', inbound=False)]
        rows = self.rows()
        self.assertIn('Active', rows['Tor proxy'][0])
        self.assertEqual(rows['Onion service'][0], 'No local onion address')
        self.assertNotIn('Onion address', rows)
        self.net.update(networkactive=False)
        rows = self.rows()
        self.assertIn('P2P disabled', rows['Tor proxy'][0])
        self.assertEqual(rows['Onion service'][0], 'P2P disabled')

    def test_missing_peer_rpc_keeps_totals_and_other_diagnostics(self):
        self.node.getpeerinfo.side_effect = JSONRPCException(dict(code=403, message='restricted'))
        self.net.pop('localaddresses')
        self.onion.update(name='tor', proxy='')
        rows = self.rows()
        self.assertIn('4 total   1 in / 3 out', rows['Peers'][0])
        self.assertIn('unavailable', rows['Peer networks'][0])
        self.assertNotIn('Tor', rows)
        self.assertEqual(rows['Tor proxy'][0], 'Not configured')
        self.assertEqual(rows['Onion service'][0], 'n/a')
        self.assertIn('42 tx', rows['Mempool'][0])
        self.net.pop('networks')
        self.assertEqual(self.rows()['Tor proxy'][0], 'n/a')


class ConnectionTests(unittest.TestCase):
    def test_lost_reply_and_stale_wallet_command_are_never_replayed(self):
        events, requests = Queue(), Queue()
        first, second = Mock(), Mock()
        for node in (first, second):
            node.getnetworkinfo.return_value = dict(version=320100)
            node.help.return_value = ''
        first.sendtoaddress.side_effect = ConnectionResetError('private request')
        payment = {'sendtoaddress': dict(address='example', amount='1', comment='', comment_to='')}
        requests.put(dict(session=1, request=payment))
        requests.put(dict(reconnect=True))
        requests.put(dict(session=1, request=payment))
        requests.put(dict(session=2, request='getpeerinfo'))
        requests.put(dict(stop=True))
        with patch('rpc.init', side_effect=[first, second]), patch('rpc.update', return_value=0):
            rpc.loop(events, requests, {})
        first.sendtoaddress.assert_called_once()
        second.sendtoaddress.assert_not_called()
        second.getpeerinfo.assert_called_once()
        first.close.assert_called_once()
        second.close.assert_called_once()
        messages = list(events.queue)
        self.assertIn(dict(uncertain_result=True), messages)
        self.assertNotIn('private request', repr(messages))
        self.assertEqual([m['connection']['online'] for m in messages if 'connection' in m], [True, False, True])

    def test_startup_warmup_and_manual_retry_or_quit(self):
        node = Mock()
        node.getnetworkinfo.side_effect = JSONRPCException(dict(code=-28, message='Starting'))
        events, requests = Queue(), Queue()
        requests.put(dict(reconnect=True))
        requests.put(dict(stop=True))
        with patch('rpc.init', side_effect=[ConnectionRefusedError(), node]):
            rpc.loop(events, requests, {})
        self.assertEqual([m['connection']['error'] for m in events.queue], ['Connection refused', 'Node starting'])

    def test_offline_cache_session_and_network_counter_reset(self):
        state = dict(interface.init_state(), online=True, session=1, updated=100,
                     mode='wallet', wallet={'mode': 'sendtoaddress'}, balance=5, newtransaction={})
        requests = Queue()
        session = rpc.SessionQueue(requests, state)
        process.connection(dict(online=False, error='Connection lost', retry_at=10), state, None, session)
        self.assertEqual(state['balance'], 5)
        self.assertEqual(state['wallet']['mode'], 'tx')
        self.assertNotIn('newtransaction', state)
        self.assertIn('last', footer.connection_status(state))
        session.put({'consolecommand': 'example'})
        self.assertTrue(requests.empty())
        process.connection(dict(online=True, session=3, updated=200), state, None, session)
        self.assertEqual(requests.get_nowait(), dict(session=3, request='getwalletinfo'))
        self.assertEqual(requests.get_nowait(), dict(session=3, request='listsinceblock'))
        for index in (20, 20, 10):
            process.getnettotals(dict(getnettotals=dict(timemillis=index, totalbytesrecv=index,
                                                       totalbytessent=index)), state, None, session)
        self.assertEqual(len(state['history']['getnettotals']), 1)

    @patch('curses.color_pair', return_value=0)
    @patch('curses.newwin')
    def test_debug_available_during_startup_and_status_throttled(self, newwin, colors):
        state = dict(interface.init_state(), online=False, x=79, y=11)
        window, requests = Mock(), Queue()
        newwin.return_value.getmaxyx.return_value = (10, 79)
        def key(code):
            window.getch.return_value = code
            return hotkey.check(state, window, requests)
        with patch.multiple(g, x=79, y=11):
            key(ord('d'))
            self.assertEqual(state['mode'], 'debug')
            key(9)
            key(curses.KEY_END)
            self.assertGreater(state['debug_top'], 0)
            self.assertTrue(requests.empty())
            key(ord('r'))
            self.assertEqual(requests.get_nowait(), {'reconnect': True})
            process.connection(dict(online=True, session=1, updated=200), state, window, requests)
            self.assertEqual(requests.get_nowait(), 'diagnostics')
            key(ord('r'))
            debug_view.tick(state, window, requests)
            self.assertTrue(requests.empty())
            key(27)
            self.assertEqual(state['mode'], 'home')
            self.assertTrue(key(ord('q')))
