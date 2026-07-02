# config.py - Centralized configuration. Secrets are loaded from .env (never hardcoded).

import os
import sys
from dotenv import load_dotenv
import MetaTrader5 as mt5

load_dotenv()  # reads .env in the same directory


def _require_env(key: str) -> str:
    value = os.getenv(key)
    if not value:
        sys.exit(
            f"FATAL: required environment variable '{key}' is missing. "
            f"Copy .env.example to .env and fill it in."
        )
    return value

# ---- MT5 credentials ----
LOGIN = int(_require_env("MT5_LOGIN"))
PASSWORD = _require_env("MT5_PASSWORD")
SERVER = _require_env("MT5_SERVER")
MT5_PATH = os.getenv("MT5_PATH", r"C:\Program Files\MetaTrader 5\terminal64.exe")

# ---- Telegram ----
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

# ---- Risk management ----
RISK_PER_TRADE = 0.005
DAILY_LOSS_LIMIT = 0.02
MAX_DRAWDOWN = 0.05
MAX_LOT_SIZE = 0.10
MIN_LOT_SIZE = 0.01
MAX_OPEN_TRADES = 3

# ---- Spread filter ----
MAX_SPREAD_PIPS = {
    "EURUSD": 2.0,
    "GBPUSD": 2.5,
    "USDJPY": 2.5,
    "USDCAD": 3.0,
    "AUDUSD": 2.5,
}
DEFAULT_MAX_SPREAD_PIPS = 3.0

# ---- ATR Settings ----
ATR_SL_MULTIPLIER = 1.5
ATR_TP_MULTIPLIER = 3.0

# ---- Mode-specific TP settings ----
SCALP_TP_R_MULTIPLIER = 1.4   # scalp TP = SL pips * 1.4

# ---- RSI entry thresholds ----
RSI_BUY_THRESHOLD = 55
RSI_SELL_THRESHOLD = 45
RSI_BUY_OVERBOUGHT = 80   # avoid buying above this
RSI_SELL_OVERSOLD = 20     # avoid selling below this

# ---- Trailing stop & breakeven ----
BREAKEVEN_TRIGGER_R = 1.0    # move SL to breakeven after price moves 1× SL distance
BREAKEVEN_BUFFER_PIPS = 1.0  # small buffer above entry when moving to breakeven
TRAILING_ATR_MULTIPLIER = 1.0  # trail SL at 1× ATR behind price after breakeven

# ---- Per-symbol loss cooldown ----
COOLDOWN_HOURS = 3  # hours to wait before re-entering after a loss on the same symbol

# ---- Max trade hold duration ----
MAX_SWING_HOLD_HOURS = 120   # 5 days
MAX_SCALP_HOLD_HOURS = 24    # 1 day

# ---- Drawdown auto-recovery ----
DRAWDOWN_HALT_HOURS = 24         # hours to pause after max drawdown hit
DRAWDOWN_RECOVERY_LOT_MULT = 0.5 # lot size multiplier during recovery period
DRAWDOWN_RECOVERY_DAYS = 3       # days to trade at reduced size after a halt

# ---- Correlation groups ----
# Pairs in the same group are considered correlated - bot won't double-expose
CORRELATED_GROUPS = [
    {"EURUSD", "GBPUSD"},       # EUR/GBP both vs USD
    {"USDCAD", "AUDUSD"},       # commodity currencies vs USD
]

# ---- Symbols ----
SYMBOLS = [
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "USDCAD",
    "AUDUSD",
]

TIMEFRAMES = {
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "H1": mt5.TIMEFRAME_H1,
}

# ---- Candle history settings ----
MTF_CANDLES = {
    "W1": 300,   # about 5-6 years of weekly candles
    "D1": 500,   # bigger daily trend context
    "H4": 500,   # better swing trend context
    "H1": 300,   # enough intraday trend context
}

# ---- Candle cache refresh intervals (seconds) ----
CACHE_REFRESH_SECONDS = {
    "W1": 14400,   # 4 hours
    "D1": 3600,    # 1 hour
    "H4": 900,     # 15 minutes
    "H1": 300,     # 5 minutes
}

LOWER_TREND_CANDLES = 300
ENTRY_CANDLES = 300

# ---- Connection ----
MT5_RECONNECT_ATTEMPTS = 5
MT5_RECONNECT_DELAY_SECONDS = 15
LOOP_SLEEP_SECONDS = 10

# ---- Files ----
STATE_FILE = "bot_state.json"
LOG_FILE = "bot.log"
# ==========================================================
# FOREX SESSION FILTER
# ==========================================================

ENABLE_SESSION_FILTER = True

ALLOW_SYDNEY = False
ALLOW_TOKYO = True
ALLOW_LONDON = True
ALLOW_NEWYORK = True

# Trade only during London-New York overlap
ONLY_OVERLAP = False

# ---- Heartbeat settings ----
HEARTBEAT_OPEN_SECONDS = 600      # 10 minutes when market is open
HEARTBEAT_CLOSED_SECONDS = 3600   # 1 hour when market is closed/weekend

# ---- Bot state required keys (for startup validation) ----
BOT_STATE_REQUIRED_KEYS = ["side", "entry_price", "mtf_decision"]
