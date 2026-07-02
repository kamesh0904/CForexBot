# telegram_bot.py - Lightweight Telegram command handler for remote bot control.
#
# Runs in a background thread. Polls for incoming messages and exposes
# a shared control dict that main.py checks each loop cycle.
#
# Supported commands:
#   /status  - Current positions, equity, PnL
#   /pause   - Pause new entries (existing trades keep running)
#   /resume  - Resume new entries
#   /closeall - Emergency close all positions (requires confirmation)
#   /journal  - Last 5 trades from the trade journal

import csv
import threading
import time
import requests
import MetaTrader5 as mt5
import config
from logger_setup import get_logger

log = get_logger()

# Shared state that main.py reads each cycle
bot_control = {
    "paused": False,
    "close_all_requested": False,
}

# Track pending confirmations
_pending_confirms = {}
CONFIRM_TIMEOUT_SECONDS = 30


class TelegramCommander:
    """Polls Telegram for bot commands in a background thread."""

    def __init__(self):
        self.token = config.TELEGRAM_TOKEN
        self.chat_id = config.TELEGRAM_CHAT_ID
        self.last_update_id = 0
        self.running = False

    def send_message(self, text: str):
        if not self.token or not self.chat_id:
            return
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML"}
        try:
            requests.post(url, json=payload, timeout=10)
        except Exception as e:
            log.warning(f"Telegram send failed: {e}")

    def get_updates(self):
        if not self.token:
            return []
        url = f"https://api.telegram.org/bot{self.token}/getUpdates"
        params = {"offset": self.last_update_id + 1, "timeout": 10}
        try:
            resp = requests.get(url, params=params, timeout=15)
            data = resp.json()
            return data.get("result", [])
        except Exception:
            return []

    def handle_command(self, text: str, chat_id: str):
        """Process a single command and return a response."""
        if str(chat_id) != str(self.chat_id):
            return  # ignore messages from other chats

        text = text.strip().lower()

        if text == "/status":
            self._cmd_status()

        elif text == "/pause":
            bot_control["paused"] = True
            self.send_message("⏸ Bot PAUSED. No new entries will be placed.\nUse /resume to continue.")
            log.info("Telegram: Bot paused via /pause command.")

        elif text == "/resume":
            bot_control["paused"] = False
            self.send_message("▶️ Bot RESUMED. New entries are now allowed.")
            log.info("Telegram: Bot resumed via /resume command.")

        elif text == "/closeall":
            _pending_confirms[chat_id] = time.time()
            self.send_message(
                "⚠️ <b>WARNING:</b> This will close ALL open positions immediately.\n\n"
                "Reply <b>YES</b> to confirm, or anything else to cancel.\n"
                "Confirmation expires in 30 seconds."
            )

        elif chat_id in _pending_confirms:
            if (
                text == "yes"
                and time.time() - _pending_confirms[chat_id] < CONFIRM_TIMEOUT_SECONDS
            ):
                bot_control["close_all_requested"] = True
                del _pending_confirms[chat_id]
                self.send_message("🔴 Close all confirmed. Closing all positions...")
                log.warning("Telegram: Close all positions confirmed via /closeall.")
            else:
                del _pending_confirms[chat_id]
                self.send_message("⏰ Confirmation expired. Use /closeall again.")

        elif text == "/journal":
            self._cmd_journal()

        elif text.startswith("/"):
            self.send_message(
                "📋 Available commands:\n"
                "/status - Positions & equity\n"
                "/pause - Pause new entries\n"
                "/resume - Resume trading\n"
                "/closeall - Close all positions\n"
                "/journal - Last 5 trades"
            )

    def _cmd_status(self):
        try:
            acc = mt5.account_info()
            if acc is None:
                self.send_message("❌ Cannot fetch account info (MT5 disconnected?).")
                return

            lines = [
                "📊 <b>Bot Status</b>",
                f"Balance: ${acc.balance:.2f}",
                f"Equity: ${acc.equity:.2f}",
                f"PnL: ${acc.profit:.2f}",
                f"Paused: {'Yes ⏸' if bot_control['paused'] else 'No ▶️'}",
                "",
                "<b>Open Positions:</b>",
            ]

            has_positions = False
            for symbol in config.SYMBOLS:
                positions = mt5.positions_get(symbol=symbol)
                if positions:
                    for pos in positions:
                        side = "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL"
                        lines.append(
                            f"  • {symbol} {side} {pos.volume} lot | "
                            f"PnL: ${pos.profit:.2f}"
                        )
                        has_positions = True

            if not has_positions:
                lines.append("  No open positions.")

            self.send_message("\n".join(lines))
        except Exception as e:
            self.send_message(f"❌ Error fetching status: {e}")

    def _cmd_journal(self):
        try:
            journal_file = "trade_journal.csv"
            rows = []
            with open(journal_file, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    rows.append(row)

            if not rows:
                self.send_message("📓 No trades in the journal yet.")
                return

            last_5 = rows[-5:]
            lines = ["📓 <b>Last 5 Trades</b>", ""]
            for row in last_5:
                profit_str = f"${row.get('profit', 'N/A')}" if row.get("profit") else ""
                lines.append(
                    f"{row.get('time', '')} | {row.get('event', '')} | "
                    f"{row.get('symbol', '')} {row.get('side', '')} | "
                    f"{row.get('mode', '')} | {profit_str}"
                )
            self.send_message("\n".join(lines))
        except FileNotFoundError:
            self.send_message("📓 Trade journal file not found.")
        except Exception as e:
            self.send_message(f"❌ Error reading journal: {e}")

    def poll_loop(self):
        """Main polling loop - runs in a background thread."""
        self.running = True
        log.info("Telegram command listener started.")
        while self.running:
            try:
                updates = self.get_updates()
                for update in updates:
                    self.last_update_id = update["update_id"]
                    message = update.get("message", {})
                    text = message.get("text", "")
                    chat_id = str(message.get("chat", {}).get("id", ""))
                    if text:
                        self.handle_command(text, chat_id)
            except Exception as e:
                log.warning(f"Telegram poll error: {e}")
            time.sleep(2)

    def stop(self):
        self.running = False


def start_telegram_listener() -> TelegramCommander | None:
    """Start the Telegram command listener in a daemon thread. Returns the commander instance."""
    if not config.TELEGRAM_TOKEN or not config.TELEGRAM_CHAT_ID:
        log.info("Telegram credentials not set - command listener disabled.")
        return None

    commander = TelegramCommander()
    thread = threading.Thread(target=commander.poll_loop, daemon=True, name="TelegramCmdListener")
    thread.start()
    return commander
