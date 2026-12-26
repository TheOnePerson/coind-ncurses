from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import config
import diagnostics
import global_mod as g
import rpc


class AlertConfigTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.node_config = Path(directory.name, 'my.bch.conf')
        self.alerts = self.node_config.with_suffix('.alerts.conf')

    def test_missing_optional_file_and_template_keep_the_defaults(self):
        self.assertEqual(config.read_alerts(self.node_config), config.DEFAULT_ALERTS)
        template = Path(__file__).resolve().parents[1] / 'alerts.conf.example'
        self.assertEqual(config.read_alerts(self.node_config, template), config.DEFAULT_ALERTS)
        with self.assertRaises(FileNotFoundError):
            config.read_alerts(self.node_config, self.alerts)

    def test_file_beside_config_and_explicit_replacement(self):
        self.alerts.write_text('# settings\n no_peers_minutes = 12  # minutes\n', encoding='utf-8-sig')
        self.assertEqual(config.read_alerts(self.node_config), config.AlertThresholds(no_peers_minutes=12))
        custom = self.alerts.with_name('another file.conf')
        custom.write_text('free_space_critical_percent=7.5\n')
        self.assertEqual(config.read_alerts(self.node_config, custom),
                         config.AlertThresholds(free_space_critical_percent=7.5))
        self.assertEqual(config.read_alerts(self.node_config.with_name('bitcoin.conf')), config.DEFAULT_ALERTS)

    @patch.object(g, 'blocks_per_day', 576)
    def test_status_shows_actual_source_and_effective_limits_without_rereading(self):
        def display(limits):
            state = dict(debug_options={'alerts': limits})
            return '\n'.join(text for text, _ in diagnostics.status_rows(state))

        defaults = display(config.read_alerts(self.node_config))
        self.assertIn('Built-in defaults (no file loaded)', defaults)
        self.assertIn('Drop >= 50% over 576 blocks', defaults)
        self.alerts.write_text('no_peers_minutes=8\n')
        automatic = config.read_alerts(self.node_config)
        self.alerts.unlink()
        text = display(automatic)
        self.assertIn(str(self.alerts.absolute()), text)
        self.assertIn('No peers      >= 8 min', text)
        self.assertIn('No new block  > 60 min', text)

        custom = self.alerts.with_name('manual config.conf')
        custom.write_text('expiry_warning_days=45\nexpiry_critical_days=1\n'
                          'free_space_warning_percent=19.25\nfree_space_critical_percent=7.5\n'
                          'no_block_minutes=90\nibd_minutes=40\n'
                          'difficulty_drop_percent=33.5\ndifficulty_lookback_blocks=72\n')
        text = display(config.read_alerts(self.node_config, custom))
        self.assertIn(str(custom.absolute()), text)
        self.assertIn('Yellow <= 45 days   Red <= 1 day', text)
        self.assertIn('Yellow <= 19.25% free   Red <= 7.5% free', text)
        self.assertIn('>= 40 min of uptime', text)
        self.assertIn('No new block  > 90 min', text)
        self.assertIn('No peers      >= 5 min', text)
        self.assertIn('Drop >= 33.5% over 72 blocks', text)

    def test_invalid_settings_are_reported_with_the_file_name(self):
        for text in ('source_path=1', 'no_peers_minutes', 'no_peer_minutes=5', 'ibd_minutes=0', 'ibd_minutes=2.5',
                     'difficulty_lookback_blocks=-3', 'difficulty_drop_percent=NaN',
                     'difficulty_drop_percent=101', 'free_space_warning_percent=inf',
                     'expiry_critical_days=43', 'free_space_warning_percent=4',
                     'no_block_minutes=40\nno_block_minutes=50'):
            with self.subTest(text=text):
                self.alerts.write_text(text)
                with self.assertRaisesRegex(ValueError, 'my.bch.alerts.conf'):
                    config.read_alerts(self.node_config)

    def test_configured_times_and_storage_apply_to_both_views(self):
        self.alerts.write_text('expiry_warning_days=70\nexpiry_critical_days=30\n'
                               'ibd_minutes=2\nno_block_minutes=20\nno_peers_minutes=12\n'
                               'free_space_warning_percent=15.5\nfree_space_critical_percent=8.5\n')
        expiry = 1810382400
        now = expiry - 70 * 86400
        chain = dict(blocks=1000, headers=1000, initialblockdownload=False, time=now - 1201,
                     upgrade_status=dict(software_expiration_time=expiry))
        state = dict(debug_options=dict(local=True, alerts=config.read_alerts(self.node_config)),
                     online=True, peers=0, no_peers_since=0, host_samples=dict(blocks_free=(1, 15.5)),
                     chain_status=dict(getblockchaininfo=chain, uptime=120))
        with patch('time.time', return_value=now), patch('time.monotonic', return_value=719):
            alerts = list(diagnostics.alert_rows(state))
            self.assertEqual([color for _, color in alerts], [5, 5, 5])
            self.assertIn('70 days', alerts[0][0])
            self.assertIn('storage low', alerts[1][0])
            self.assertIn('No new block', alerts[2][0])
            self.assertEqual(alerts, list(diagnostics.alert_rows(state, detailed=True)))
        chain['initialblockdownload'] = True
        state['host_samples']['blocks_free'] = (1, 8.5)
        with patch('time.time', return_value=expiry - 30 * 86400), patch('time.monotonic', return_value=720):
            alerts = list(diagnostics.alert_rows(state))
            self.assertEqual([color for _, color in alerts], [3, 3, 5, 5])
            self.assertIn('No peers', alerts[2][0])
            self.assertIn('IBD', alerts[3][0])
            self.assertEqual(alerts, list(diagnostics.alert_rows(state, detailed=True)))

    @patch.object(g, 'blocks_per_day', 144)
    def test_difficulty_threshold_and_block_range_use_the_same_reference(self):
        self.alerts.write_text('difficulty_drop_percent=29\ndifficulty_lookback_blocks=72\n')
        limits = config.read_alerts(self.node_config)
        node = Mock()
        node.getblockchaininfo.return_value = dict(chain='main', blocks=300, bestblockhash='tip',
                                                   difficulty=71)
        node.getblockheader.return_value = dict(difficulty=100)
        initial = rpc.chain_status(node, {})
        node.getblockhash.assert_called_once_with(156)
        status = rpc.chain_status(node, initial, limits.difficulty_lookback_blocks)
        node.getblockhash.assert_called_with(228)
        state = dict(debug_options={'alerts': limits}, chain_status=status)
        self.assertEqual(list(diagnostics.alert_rows(state)), [('Difficulty down 29.0% vs 72 blocks ago', 5)])
        self.assertEqual(g.blocks_per_day, 144)
