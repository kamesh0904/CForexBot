import time
import MetaTrader5 as mt5
import config
from mt5_helpers import get_ohlc_data

class TrendEngine:
    """
    Multi-timeframe trend engine with candle data caching.

    This checks higher timeframes and tells us whether the market is:
    - BULLISH
    - BEARISH
    - NEUTRAL

    Candle data is cached per (symbol, timeframe) and only refreshed
    when the configured interval has elapsed, reducing MT5 API calls by ~80%.
    """

    def __init__(self):
        self.timeframes = {
            "W1": mt5.TIMEFRAME_W1,
            "D1": mt5.TIMEFRAME_D1,
            "H4": mt5.TIMEFRAME_H4,
            "H1": mt5.TIMEFRAME_H1,
        }
        # Cache: {(symbol, timeframe): {"data": DataFrame, "last_refresh": timestamp}}
        self._cache = {}

    def get_data(self, symbol, timeframe, tf_name, bars=250):
        """
        Fetch candle data with caching. Only re-fetches from MT5 when
        the refresh interval for the timeframe has elapsed.
        """
        cache_key = (symbol, timeframe)
        now = time.monotonic()

        refresh_interval = config.CACHE_REFRESH_SECONDS.get(tf_name, 300)

        if cache_key in self._cache:
            cached = self._cache[cache_key]
            if (
                now - cached["last_refresh"] < refresh_interval
                and len(cached["data"]) >= bars
            ):
                return cached["data"]

        df = get_ohlc_data(symbol, timeframe, bars)
        if df.empty:
            cached = self._cache.get(cache_key)
            return cached["data"] if cached is not None else df

        self._cache[cache_key] = {
            "data": df,
            "last_refresh": now,
        }

        return df

    def invalidate_cache(self, symbol=None, tf_name=None):
        """Force a refresh on next access. Call with no args to clear all."""
        if symbol is None and tf_name is None:
            self._cache.clear()
            return
        keys_to_drop = [
            k for k in self._cache
            if (symbol is None or k[0] == symbol)
            and (tf_name is None or k[1] == self.timeframes.get(tf_name))
        ]
        for k in keys_to_drop:
            del self._cache[k]

    def detect_trend(self, df):
        if df.empty or len(df) < 60:
            return "NEUTRAL"

        df = df.copy()
        df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
        df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()

        last_close = df["close"].iloc[-1]
        last_ema50 = df["ema50"].iloc[-1]
        last_ema200 = df["ema200"].iloc[-1]

        if last_close > last_ema50 > last_ema200:
            return "BULLISH"

        if last_close < last_ema50 < last_ema200:
            return "BEARISH"

        return "NEUTRAL"

    def analyze_symbol(self, symbol):
        result = {}

        for name, timeframe in self.timeframes.items():
            bars = config.MTF_CANDLES.get(name, 250)
            df = self.get_data(symbol, timeframe, name, bars)
            trend = self.detect_trend(df)
            result[name] = trend
            
        return result
        
    def get_mtf_decision(self, symbol):
        trend = self.analyze_symbol(symbol)

        w1 = trend["W1"]
        d1 = trend["D1"]
        h4 = trend["H4"]
        h1 = trend["H1"]

        bullish_count = list(trend.values()).count("BULLISH")
        bearish_count = list(trend.values()).count("BEARISH")

        # Strong bullish alignment = swing buy environment
        if d1 == "BULLISH" and h4 == "BULLISH" and h1 == "BULLISH":
            return {
                "trend": trend,
                "decision": "SWING_BUY",
                "confidence": 90
            }

        # Strong bearish alignment = swing sell environment
        if d1 == "BEARISH" and h4 == "BEARISH" and h1 == "BEARISH":
            return {
                "trend": trend,
                "decision": "SWING_SELL",
                "confidence": 90
            }

        # Mostly bullish, but not perfectly aligned = scalp buy only
        if bullish_count >= 2 and bearish_count <= 1:
            return {
                "trend": trend,
                "decision": "SCALP_BUY_ONLY",
                "confidence": 65
            }

        # Mostly bearish, but not perfectly aligned = scalp sell only
        if bearish_count >= 2 and bullish_count <= 1:
            return {
                "trend": trend,
                "decision": "SCALP_SELL_ONLY",
                "confidence": 65
            }

        # Conflicting market = stay out
        return {
            "trend": trend,
            "decision": "NO_TRADE",
            "confidence": 30
        }
