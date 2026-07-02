from dataclasses import dataclass
from typing import Optional

import pandas as pd


@dataclass
class LiquidityFVGSignal:
    symbol: str
    direction: str          # BUY, SELL, or NO_SETUP
    reason: str
    bias: str               # BULLISH, BEARISH, or NEUTRAL

    sweep_price: Optional[float] = None
    fvg_low: Optional[float] = None
    fvg_high: Optional[float] = None
    fvg_ce: Optional[float] = None

    entry_price: Optional[float] = None
    sl: Optional[float] = None
    tp: Optional[float] = None
    rr: Optional[float] = None


class LiquidityFVGStrategy:
    """
    Signal-only strategy for:
    liquidity sweep + fair value gap + retracement.

    This version detects:
    1. Higher timeframe market structure bias
    2. Recent liquidity sweep
    3. FVG after the sweep
    4. Price retrace into the FVG zone
    5. Rejection candle from the FVG
    6. Entry, SL, TP levels

    It will NOT place trades.
    """

    def __init__(self, rr_target=1.5, sweep_lookback=20, sweep_scan_back=30, sl_buffer_pips=3):
        self.rr_target = rr_target
        self.sweep_lookback = sweep_lookback
        self.sweep_scan_back = sweep_scan_back
        self.sl_buffer_pips = sl_buffer_pips

    def _pip_size(self, symbol: str) -> float:
        if "JPY" in symbol:
            return 0.01
        return 0.0001

    def _find_swing_highs_lows(self, df: pd.DataFrame, pivot_len=2):
        swing_highs = []
        swing_lows = []

        for i in range(pivot_len, len(df) - pivot_len):
            current_high = df["high"].iloc[i]
            current_low = df["low"].iloc[i]

            left_highs = df["high"].iloc[i - pivot_len:i]
            right_highs = df["high"].iloc[i + 1:i + 1 + pivot_len]

            left_lows = df["low"].iloc[i - pivot_len:i]
            right_lows = df["low"].iloc[i + 1:i + 1 + pivot_len]

            if current_high > left_highs.max() and current_high > right_highs.max():
                swing_highs.append((i, current_high))

            if current_low < left_lows.min() and current_low < right_lows.min():
                swing_lows.append((i, current_low))

        return swing_highs, swing_lows

    def detect_market_structure_bias(self, df: pd.DataFrame) -> str:
        if df.empty or len(df) < 20:
            return "NEUTRAL"

        swing_highs, swing_lows = self._find_swing_highs_lows(df)

        if len(swing_highs) < 2 or len(swing_lows) < 2:
            return "NEUTRAL"

        last_high = swing_highs[-1][1]
        prev_high = swing_highs[-2][1]

        last_low = swing_lows[-1][1]
        prev_low = swing_lows[-2][1]

        if last_high > prev_high and last_low > prev_low:
            return "BULLISH"

        if last_high < prev_high and last_low < prev_low:
            return "BEARISH"

        return "NEUTRAL"

    def detect_liquidity_sweep(self, df: pd.DataFrame, bias: str):
        if df.empty or len(df) < self.sweep_lookback + 5:
            return None

        start_index = max(self.sweep_lookback, len(df) - self.sweep_scan_back)
        latest_sweep = None

        for i in range(start_index, len(df)):
            recent = df.iloc[i - self.sweep_lookback:i]
            candle = df.iloc[i]

            if bias == "BULLISH":
                recent_low = recent["low"].min()

                if candle["low"] < recent_low and candle["close"] > recent_low:
                    latest_sweep = {
                        "direction": "BUY",
                        "sweep_price": float(candle["low"]),
                        "liquidity_level": float(recent_low),
                        "sweep_index": i,
                    }

            elif bias == "BEARISH":
                recent_high = recent["high"].max()

                if candle["high"] > recent_high and candle["close"] < recent_high:
                    latest_sweep = {
                        "direction": "SELL",
                        "sweep_price": float(candle["high"]),
                        "liquidity_level": float(recent_high),
                        "sweep_index": i,
                    }

        return latest_sweep

    def detect_fvg_after_sweep(self, df: pd.DataFrame, sweep: dict):
        if df.empty:
            return None

        direction = sweep["direction"]
        sweep_index = sweep["sweep_index"]

        start_index = sweep_index + 3

        if start_index >= len(df):
            return None

        for i in range(start_index, len(df)):
            candle_1 = df.iloc[i - 2]
            candle_3 = df.iloc[i]

            if direction == "BUY":
                if candle_3["low"] > candle_1["high"]:
                    fvg_low = float(candle_1["high"])
                    fvg_high = float(candle_3["low"])
                    fvg_ce = (fvg_low + fvg_high) / 2

                    return {
                        "fvg_low": fvg_low,
                        "fvg_high": fvg_high,
                        "fvg_ce": fvg_ce,
                        "fvg_index": i,
                    }

            elif direction == "SELL":
                if candle_3["high"] < candle_1["low"]:
                    fvg_low = float(candle_3["high"])
                    fvg_high = float(candle_1["low"])
                    fvg_ce = (fvg_low + fvg_high) / 2

                    return {
                        "fvg_low": fvg_low,
                        "fvg_high": fvg_high,
                        "fvg_ce": fvg_ce,
                        "fvg_index": i,
                    }

        return None

    def calculate_atr(self, df: pd.DataFrame, period=14):
        if df.empty or len(df) < period + 1:
            return None

        high_low = df["high"] - df["low"]
        high_close = (df["high"] - df["close"].shift()).abs()
        low_close = (df["low"] - df["close"].shift()).abs()

        true_range = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        atr = true_range.rolling(period).mean().iloc[-1]

        return float(atr)

    def is_fvg_size_valid(self, df: pd.DataFrame, fvg: dict, max_atr_multiplier=2):
        atr = self.calculate_atr(df, 14)

        if atr is None or atr <= 0:
            return False

        fvg_size = abs(fvg["fvg_high"] - fvg["fvg_low"])

        return fvg_size <= atr * max_atr_multiplier

    def is_price_retracing_into_fvg(self, df: pd.DataFrame, fvg: dict) -> bool:
        if df.empty:
            return False

        latest = df.iloc[-1]

        fvg_low = fvg["fvg_low"]
        fvg_high = fvg["fvg_high"]

        return latest["low"] <= fvg_high and latest["high"] >= fvg_low

    def has_rejection_candle(self, df: pd.DataFrame, direction: str, fvg: dict) -> bool:
        if df.empty:
            return False

        latest = df.iloc[-1]

        open_price = latest["open"]
        close_price = latest["close"]
        high_price = latest["high"]
        low_price = latest["low"]

        candle_range = high_price - low_price
        body = abs(close_price - open_price)

        if candle_range <= 0:
            return False

        fvg_low = fvg["fvg_low"]
        fvg_high = fvg["fvg_high"]
        fvg_ce = fvg["fvg_ce"]

        touches_fvg = low_price <= fvg_high and high_price >= fvg_low

        if not touches_fvg:
            return False

        upper_wick = high_price - max(open_price, close_price)
        lower_wick = min(open_price, close_price) - low_price

        if direction == "BUY":
            bullish_candle = close_price > open_price
            reclaimed_ce = close_price >= fvg_ce
            wick_rejection = lower_wick >= body * 0.5

            return bullish_candle and reclaimed_ce and wick_rejection

        if direction == "SELL":
            bearish_candle = close_price < open_price
            rejected_ce = close_price <= fvg_ce
            wick_rejection = upper_wick >= body * 0.5

            return bearish_candle and rejected_ce and wick_rejection

        return False

    def calculate_trade_levels(self, symbol: str, direction: str, sweep: dict, fvg: dict):
        pip_size = self._pip_size(symbol)
        buffer = self.sl_buffer_pips * pip_size

        entry_price = fvg["fvg_ce"]

        if direction == "BUY":
            sl = sweep["sweep_price"] - buffer
            risk = entry_price - sl
            tp = entry_price + (risk * self.rr_target)

        elif direction == "SELL":
            sl = sweep["sweep_price"] + buffer
            risk = sl - entry_price
            tp = entry_price - (risk * self.rr_target)

        else:
            return None

        if risk <= 0:
            return None

        return {
            "entry_price": round(entry_price, 5),
            "sl": round(sl, 5),
            "tp": round(tp, 5),
            "rr": self.rr_target,
        }

    def analyze(self, symbol: str, bias_df: pd.DataFrame, setup_df: pd.DataFrame) -> LiquidityFVGSignal:
        if bias_df.empty or setup_df.empty:
            return LiquidityFVGSignal(
                symbol=symbol,
                direction="NO_SETUP",
                reason="Missing candle data",
                bias="NEUTRAL",
            )

        bias = self.detect_market_structure_bias(bias_df)
        sweep = self.detect_liquidity_sweep(setup_df, bias)

        if sweep is None:
            return LiquidityFVGSignal(
                symbol=symbol,
                direction="NO_SETUP",
                reason=f"No liquidity sweep found. Bias: {bias}",
                bias=bias,
            )

        fvg = self.detect_fvg_after_sweep(setup_df, sweep)

        if fvg is None:
            return LiquidityFVGSignal(
                symbol=symbol,
                direction="NO_SETUP",
                reason=f"Liquidity sweep found, but no FVG after sweep. Bias: {bias}",
                bias=bias,
                sweep_price=sweep["sweep_price"],
            )
        
        if not self.is_fvg_size_valid(setup_df, fvg):
            return LiquidityFVGSignal(
                symbol=symbol,
                direction="NO_SETUP",
                reason=f"FVG too large compared to ATR. Bias: {bias}",
                bias=bias,
                sweep_price=sweep["sweep_price"],
                fvg_low=fvg["fvg_low"],
                fvg_high=fvg["fvg_high"],
                fvg_ce=fvg["fvg_ce"],
            )

        retracing_into_fvg = self.is_price_retracing_into_fvg(setup_df, fvg)

        if not retracing_into_fvg:
            return LiquidityFVGSignal(
                symbol=symbol,
                direction="NO_SETUP",
                reason=f"Liquidity sweep + FVG found, waiting for retrace. Bias: {bias}",
                bias=bias,
                sweep_price=sweep["sweep_price"],
                fvg_low=fvg["fvg_low"],
                fvg_high=fvg["fvg_high"],
                fvg_ce=fvg["fvg_ce"],
            )

        rejection_confirmed = self.has_rejection_candle(setup_df, sweep["direction"], fvg)

        if not rejection_confirmed:
            return LiquidityFVGSignal(
                symbol=symbol,
                direction="NO_SETUP",
                reason=f"Liquidity sweep + FVG + retrace found, waiting for rejection. Bias: {bias}",
                bias=bias,
                sweep_price=sweep["sweep_price"],
                fvg_low=fvg["fvg_low"],
                fvg_high=fvg["fvg_high"],
                fvg_ce=fvg["fvg_ce"],
            )

        levels = self.calculate_trade_levels(symbol, sweep["direction"], sweep, fvg)

        if levels is None:
            return LiquidityFVGSignal(
                symbol=symbol,
                direction="NO_SETUP",
                reason=f"Invalid trade levels. Bias: {bias}",
                bias=bias,
                sweep_price=sweep["sweep_price"],
                fvg_low=fvg["fvg_low"],
                fvg_high=fvg["fvg_high"],
                fvg_ce=fvg["fvg_ce"],
            )

        return LiquidityFVGSignal(
            symbol=symbol,
            direction=sweep["direction"],
            reason=f"Liquidity sweep + FVG + retrace + rejection + levels found. Bias: {bias}",
            bias=bias,
            sweep_price=sweep["sweep_price"],
            fvg_low=fvg["fvg_low"],
            fvg_high=fvg["fvg_high"],
            fvg_ce=fvg["fvg_ce"],
            entry_price=levels["entry_price"],
            sl=levels["sl"],
            tp=levels["tp"],
            rr=levels["rr"],
        )