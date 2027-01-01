import curses
import unittest
from queue import Queue
from unittest.mock import Mock, call, patch

import console
import getstr
import global_mod as g


class LineEditingTests(unittest.TestCase):
    def setUp(self):
        self.window = Mock()
        self.window.getmaxyx.return_value = (1, 80)
        for context in (
            patch.object(g, 'x', 80),
            patch.object(g, 'rpc_deamon', 'bitcoind'),
            patch.object(curses, 'newwin', return_value=self.window),
            patch.object(curses, 'curs_set', return_value=0),
            patch.object(curses, 'color_pair', return_value=0),
        ):
            context.start()
            self.addCleanup(context.stop)

    def keys(self, *parts):
        codes = []
        for part in parts:
            if isinstance(part, str):
                codes.extend(map(ord, part))
            else:
                codes.append(part)
        self.window.getch.side_effect = codes
        self.window.get_wch.side_effect = lambda: self.window.getch()

    def test_insert_toggles_overwrite_and_reverts_for_next_field(self):
        self.keys('abc', curses.KEY_HOME, curses.KEY_IC, 'X', curses.KEY_IC, 'Y',
                  curses.KEY_IC, 'Z', curses.KEY_END, 'd\n')
        self.assertEqual(getstr.getstr(20, 2, 1), 'XYZcd')
        self.assertIn(call(2), curses.curs_set.call_args_list)
        self.keys('ab', curses.KEY_HOME, 'X\n')
        self.assertEqual(getstr.getstr(20, 2, 1), 'Xab')

    def test_overwrite_works_at_length_limit_without_appending(self):
        self.keys('abc', curses.KEY_IC, 'x', curses.KEY_HOME, curses.KEY_SIC, 'd\n')
        self.assertEqual(getstr.getstr(6, 2, 1), 'dbc')

    def test_modified_insert_always_inserts_a_space(self):
        for key in (curses.KEY_SIC, '\x1b[2;2~', '\x1b[2;5~',
                    getattr(curses, 'SHF_IC', curses.KEY_SIC),
                    getattr(curses, 'CTL_INS', curses.KEY_SIC)):
            with self.subTest(key=key):
                self.keys('abc', curses.KEY_HOME, curses.KEY_RIGHT, '\x1b[2~', key, 'X\n')
                self.assertEqual(getstr.getstr(20, 2, 1), 'a Xc')

    @patch('console.footer.draw_window')
    def test_console_cycles_node_commands_and_preserves_arguments(self, draw_footer):
        state = {'y': 24, 'console': {'cbuffer': ['getb 123'],
                                      'commands': ['getblock', 'getblockhash']}}
        out = Queue()
        right = curses.KEY_RIGHT
        self.keys(curses.KEY_UP, curses.KEY_HOME, right, right, right, right, '\t\t\t\n')
        console.draw_input_box(state, out)
        self.assertEqual(out.get_nowait(), {'consolecommand': 'getblockhash 123'})

    @patch('console.footer.draw_window')
    def test_console_prompts_privately_and_never_completes_passwords(self, draw_footer):
        state = {'y': 24, 'console': {'cbuffer': ['unrelated']}}
        out = Queue()
        self.keys('walletpassphrase "($passphrase)" 120\n', curses.KEY_UP, 'abc\t def\n')
        console.draw_input_box(state, out)
        request = out.get_nowait()
        self.assertEqual(request['consolecommand'], 'walletpassphrase "($passphrase)" 120')
        self.assertEqual(request['console_secrets'], {0: 'abc def'})
        self.window.addstr.assert_any_call('passphrase: ', curses.A_BOLD + curses.A_BLINK)
        self.window.addstr.assert_any_call('*******')
        self.assertNotIn('abc', str(self.window.addstr.call_args_list))
        self.assertEqual(self.window.erase.call_count, 2)

    def test_cancel_or_empty_private_input_aborts_whole_command(self):
        for end in (('\n',), (27, -1)):
            with self.subTest(end=end):
                self.keys('walletpassphrasechange ($old) ($new)\n', 'first\n', *end)
                out = Queue()
                console.draw_input_box({'y': 24, 'console': {'cbuffer': []}}, out)
                self.assertTrue(out.empty())

    def test_insert_and_delete_at_cursor(self):
        self.keys('ad', curses.KEY_LEFT, 'bc', curses.KEY_LEFT, curses.KEY_DC,
                  curses.KEY_BACKSPACE, 'B', curses.KEY_RIGHT, 'e', curses.KEY_ENTER)
        self.assertEqual(getstr.getstr(20, 2, 1), 'aBde')

    def test_home_end_and_line_boundaries(self):
        self.keys('bc', curses.KEY_HOME, curses.KEY_LEFT, 8, 127, 'a',
                  curses.KEY_END, curses.KEY_RIGHT, curses.KEY_DC, 'dx', 8, '\r')
        self.assertEqual(getstr.getstr(20, 2, 1), 'abcd')

    def test_word_movement_across_arguments_and_spaces(self):
        left, right = curses.KEY_MAX + 1, curses.KEY_MAX + 2
        self.keys('getblock   ab.cd-1  true  ', left, left, '*', right, '#', right, right, '!\n')
        with patch.object(curses, 'keyname', side_effect={left: b'kLFT5', right: b'kRIT5'}.__getitem__):
            self.assertEqual(getstr.getstr(40, 2, 1), 'getblock   *ab.cd-1  #true  !')

    @unittest.skipUnless(hasattr(curses, 'CTL_LEFT'), 'PDCurses key codes')
    def test_windows_word_movement(self):
        self.keys('one two three', curses.CTL_LEFT, curses.CTL_LEFT, '2',
                  curses.CTL_RIGHT, '3\n')
        self.assertEqual(getstr.getstr(30, 2, 1), 'one 2two 3three')

    def test_untranslated_escape_sequences(self):
        self.keys('one two three', '\x1b[1;5D', '3', '\x1b[H', '\x1b[1;5C', '2',
                  '\x1b[F', '!\n')
        self.assertEqual(getstr.getstr(30, 2, 1), 'one 2two 3three!')
        self.window.timeout.assert_called_with(-1)

    def test_history_restores_draft_and_cursor_without_changing_commands(self):
        history = ['help', 'getblockhash 12']
        self.keys('ac', curses.KEY_LEFT, curses.KEY_UP, '3', curses.KEY_UP,
                  curses.KEY_DOWN, curses.KEY_DOWN, 'b\n')
        self.assertEqual(getstr.getstr(30, 2, 1, history=history), 'abc')
        self.assertEqual(history, ['help', 'getblockhash 12'])

    def test_scroll_in_both_directions_and_edit_at_field_limit(self):
        self.keys('abcdefgh', curses.KEY_HOME, 'X', curses.KEY_DC, 'A',
                  curses.KEY_END, 127, 'H', curses.KEY_LEFT, '\n')
        with patch.object(g, 'x', 9):
            self.assertEqual(getstr.getstr(11, 2, 1), 'AbcdefgH')
        self.window.addstr.assert_any_call('Abcde')
        self.window.addstr.assert_any_call('defgH')
        self.window.move.assert_called_with(0, 6)

    def test_password_stays_masked_while_editing_and_scrolling(self):
        self.keys('abdefgh', curses.KEY_HOME, curses.KEY_RIGHT, curses.KEY_RIGHT, 'c\n')
        ui = getstr.UserInput(Mock(), 'passphrase')
        with patch.object(g, 'x', 9):
            self.assertEqual(ui.getpasswdstr(8), 'abcdefgh')
        for draw in self.window.addstr.call_args_list:
            if len(draw.args) == 1:
                self.assertRegex(draw.args[0], r'^\*{1,5}$')
        self.window.addstr.assert_any_call('*****')

    def test_masked_input_preserves_unicode_and_literal_quotes(self):
        self.window.get_wch.side_effect = ['ä', '雪', curses.KEY_LEFT, '"', ' ', '\n']
        self.assertEqual(getstr.getstr(None, 2, 1, '*', prompt='passphrase: '), 'ä" 雪')
        self.window.addstr.assert_any_call('****')
        self.assertNotIn('雪', str(self.window.addstr.call_args_list))

    def test_short_dialog_field_keeps_its_length_limit(self):
        self.keys('r', curses.KEY_HOME, 'x', curses.KEY_DC, 'w', curses.KEY_END, 'y\n')
        ui = getstr.UserInput(Mock(), 'address type')
        self.assertEqual(ui.getstr(1), 'w')

    @patch('console.footer.draw_window')
    def test_console_submits_full_edited_command_from_history(self, draw_footer):
        command = 'getblock ' + 'a' * 64 + ' false'
        state = {'y': 24, 'console': {'cbuffer': [command]}}
        out = Queue()
        self.keys(curses.KEY_UP, curses.KEY_HOME, curses.KEY_RIGHT, 'X', curses.KEY_END, ' 1\n')
        console.draw_input_box(state, out)
        self.assertEqual(out.get_nowait(), {'consolecommand': 'gX' + command[1:] + ' 1'})
        self.assertEqual(state['console']['cbuffer'], [command])

    def test_console_editing_hint_fits_with_margins(self):
        for width in (79, 80, 81, 82, 130):
            with self.subTest(width=width), patch.object(g, 'x', width):
                self.window.reset_mock()
                self.window.getmaxyx.return_value = (1, width)
                console.draw_header(editing=True)
                self.window.addstr.assert_called_once()
                y, x, text, _ = self.window.addstr.call_args.args
                self.assertEqual(y, 0)
                self.assertGreaterEqual(x, 1)
                self.assertEqual(x + len(text), width - 1)
                for key in ('Tab', 'Ins', 'Ctrl+Left/Right', 'Up/Down', 'Esc'):
                    self.assertIn(key, text)

    def test_escape_cancels_without_submitting(self):
        self.keys('getblock', 27, -1)
        out = Queue()
        with patch.object(g, 'x', 79):
            console.draw_input_box({'y': 24, 'console': {'cbuffer': []}}, out)
        self.assertTrue(out.empty())
        self.assertIn('Ctrl+Left/Right', self.window.addstr.call_args_list[0].args[2])
        self.assertIn('enter command', self.window.addstr.call_args.args[2])
        self.assertEqual(self.window.keypad.call_args_list, [call(True), call(False)])
        self.assertEqual(curses.curs_set.call_args_list, [call(1), call(0)])


if __name__ == '__main__':
    unittest.main()
