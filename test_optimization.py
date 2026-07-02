import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

import config
import execution
import main
import telegram_bot
import trend_engine
from risk_manager import RiskManager


class StateTests(unittest.TestCase):
    def test_validation_drops_stale_entries_and_derives_mode(self):
        future = (datetime.now() + timedelta(hours=1)).isoformat()
        state = {
            "USDJPY": {"side": "BUY"},
            "EURUSD": {
                "side": "SELL",
                "entry_price": 1.1,
                "mtf_decision": "SWING_SELL",
            },
            main.COOLDOWNS_STATE_KEY: {"GBPUSD": future},
        }

        cleaned = main.validate_bot_state(state)

        self.assertNotIn("USDJPY", cleaned)
        self.assertEqual(cleaned["EURUSD"]["mode"], "SWING")
        self.assertEqual(
            cleaned[main.COOLDOWNS_STATE_KEY]["GBPUSD"],
            future,
        )

    def test_cooldown_round_trip(self):
        state = {}
        cooldowns = {}
        expires_at = datetime.now() + timedelta(hours=1)

        main.set_symbol_cooldown(state, cooldowns, "EURUSD", expires_at)
        restored = main.restore_cooldowns(state)

        self.assertEqual(restored["EURUSD"], expires_at)
        main.clear_symbol_cooldown(state, restored, "EURUSD")
        self.assertNotIn(main.COOLDOWNS_STATE_KEY, state)


class FilterTests(unittest.TestCase):
    def test_correlation_blocks_matching_usd_exposure(self):
        blocked, correlated_symbol = main.is_correlated_exposure(
            "GBPUSD", "BUY", {"EURUSD": "BUY"}
        )
        self.assertTrue(blocked)
        self.assertEqual(correlated_symbol, "EURUSD")

        blocked, _ = main.is_correlated_exposure(
            "GBPUSD", "SELL", {"EURUSD": "BUY"}
        )
        self.assertFalse(blocked)


class CacheTests(unittest.TestCase):
    @patch("trend_engine.get_ohlc_data")
    def test_trend_data_is_cached(self, get_data):
        get_data.return_value = pd.DataFrame(
            {
                "time": pd.date_range("2026-01-01", periods=3, freq="h"),
                "open": [1.0, 1.0, 1.0],
                "high": [1.1, 1.1, 1.1],
                "low": [0.9, 0.9, 0.9],
                "close": [1.0, 1.0, 1.0],
            }
        )
        engine = trend_engine.TrendEngine()

        first = engine.get_data("EURUSD", 123, "H1", bars=3)
        second = engine.get_data("EURUSD", 123, "H1", bars=3)

        self.assertIs(first, second)
        get_data.assert_called_once_with("EURUSD", 123, 3)


class RiskManagerTests(unittest.TestCase):
    def test_expired_drawdown_halt_enters_recovery_without_rehalting(self):
        manager = RiskManager(daily_loss_limit=0.50, max_drawdown=0.05)
        manager.update(100.0, date.today())
        self.assertFalse(manager.check_limits(94.0))

        manager.drawdown_halt_until = datetime.now() - timedelta(seconds=1)
        self.assertTrue(manager.check_limits(94.0))
        self.assertTrue(manager.is_in_recovery())
        self.assertEqual(
            manager.get_lot_multiplier(),
            config.DRAWDOWN_RECOVERY_LOT_MULT,
        )


class ExecutionTests(unittest.TestCase):
    @patch("execution.mt5.order_send")
    @patch("execution.mt5.symbol_info")
    def test_modify_sl_uses_sltp_and_preserves_tp(self, symbol_info, order_send):
        symbol_info.return_value = SimpleNamespace(digits=5)
        order_send.return_value = SimpleNamespace(
            retcode=execution.mt5.TRADE_RETCODE_DONE,
            comment="done",
        )
        position = SimpleNamespace(
            symbol="EURUSD",
            ticket=42,
            tp=1.2,
        )

        self.assertTrue(execution.TradeExecutor().modify_sl(position, 1.1234567))
        request = order_send.call_args.args[0]
        self.assertEqual(request["action"], execution.mt5.TRADE_ACTION_SLTP)
        self.assertEqual(request["position"], 42)
        self.assertEqual(request["sl"], 1.12346)
        self.assertEqual(request["tp"], 1.2)


class TelegramTests(unittest.TestCase):
    def setUp(self):
        telegram_bot._pending_confirms.clear()
        telegram_bot.bot_control["close_all_requested"] = False

    def test_close_all_requires_confirmation(self):
        commander = telegram_bot.TelegramCommander()
        commander.chat_id = "123"
        messages = []
        commander.send_message = messages.append

        commander.handle_command("/closeall", "123")
        self.assertFalse(telegram_bot.bot_control["close_all_requested"])

        commander.handle_command("YES", "123")
        self.assertTrue(telegram_bot.bot_control["close_all_requested"])
        self.assertNotIn("123", telegram_bot._pending_confirms)


if __name__ == "__main__":
    unittest.main()
