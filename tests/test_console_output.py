import curses
import unittest
from unittest.mock import patch

import console
import global_mod as g
import hotkey


class ConsoleOutputTests(unittest.TestCase):
    def setUp(self):
        self.buffer = {'cbuffer': ['help'], 'rbuffer': [''], 'offset': 0}
        self.state = {'mode': 'console', 'console': self.buffer,
                      'testnet': False, 'x': 79, 'y': 11}

    def draw(self, scroll=None):
        height = self.state['y'] - 3
        with patch.multiple(g, x=self.state['x'], y=self.state['y']), \
                patch('curses.newwin') as newwin, patch('curses.color_pair', return_value=0):
            if scroll:
                scroll(self.state, None, None)
            else:
                console.draw_buffer(self.state)
        rows = sorted(call.args for call in newwin.return_value.addstr.call_args_list)
        self.assertEqual([(y, x) for y, x, *_ in rows],
                         [(y, 1) for y in range(height - len(rows), height)])
        self.styles = [style for _, _, _, style in rows]
        return [text for _, _, text, _ in rows]

    def test_long_command_and_unbroken_response_keep_every_character(self):
        command = 'decoderawtransaction ' + 'ab' * 70
        result = '0123456789' * 23 + 'X'
        self.buffer.update(cbuffer=[command], rbuffer=[result])
        rows = self.draw()
        self.assertEqual(''.join(rows[:-3]), '>> ' + command)
        self.assertTrue(all(style & curses.A_BOLD for style in self.styles[:-3]))
        self.assertEqual(rows[-3:], [result[:77], result[77:154], result[154:]])
        self.assertTrue(all(len(row) <= 77 for row in rows))
        self.assertEqual(self.buffer['cbuffer'], [command])
        self.assertEqual(self.buffer['rbuffer'], [result])

    def test_wraps_at_spaces_and_preserves_blank_lines_and_indentation(self):
        first = '  ' + 'a' * 70 + ' '
        self.buffer['rbuffer'] = [first + 'another word\n\n  end']
        self.assertEqual(self.draw(), ['>> help', first, 'another word', '', '  end'])

    def test_nested_long_value_is_not_clipped(self):
        value = '0123abcd' * 32
        self.buffer.update(cbuffer=['getrawtransaction txid true'], rbuffer=[{'hex': value}])
        rows = self.draw()
        self.assertEqual(''.join(rows[1:]), "{'hex': '" + value + "'}")
        self.assertTrue(all(len(row) <= 77 for row in rows))

    def test_scrolling_moves_by_wrapped_rows_and_resize_reflows_history(self):
        parts = [letter * 77 for letter in 'ABCDEFGHIJ']
        self.buffer['rbuffer'] = [''.join(parts)]
        self.assertEqual(self.draw(), parts[2:])
        self.assertEqual(self.draw(hotkey.scroll_up), parts[1:-1])
        self.assertEqual(self.draw(hotkey.scroll_up_page), ['>> help'] + parts[:7])
        self.assertEqual(self.draw(hotkey.scroll_down), parts[:8])
        self.assertEqual(self.draw(hotkey.scroll_down_page), parts[2:])
        self.draw(hotkey.scroll_up_page)
        self.state['x'] = 130
        wider = self.draw()
        self.assertEqual(self.buffer['offset'], 0)
        self.assertEqual(len(wider), 8)
        self.assertEqual(''.join(wider[1:]), ''.join(parts))

    def test_wide_and_combining_characters_wrap_by_terminal_columns(self):
        first = '界' * 38 + 'e\u0301'
        self.buffer['rbuffer'] = [first + 'ü']
        self.assertEqual(self.draw(), ['>> help', first, 'ü'])

    def test_plain_text_expands_tabs_and_escapes_control_characters(self):
        response = 'answer\t' + 'x' * 69 + '\x00end'
        self.buffer.update(cbuffer=['example'], rbuffer=[response])
        rows = self.draw()
        self.assertEqual(''.join(rows[1:]), 'answer  ' + 'x' * 69 + r'\x00end')
        self.assertTrue(all(len(row) <= 77 for row in rows))


if __name__ == '__main__':
    unittest.main()
