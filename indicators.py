# indicators.py - EMA / RSI / ATR, plus ATR-based stop/target sizing and spread checks.

import pandas as pd
import numpy as np


class TechnicalAnalysis:

    def calculate_ema(self, df: pd.DataFrame, period: int = 50) -> float:
        if len(df) < period:
            return float(df['close'].iloc[-1])
        return float(df['close'].ewm(span=period, adjust=False).mean().iloc[-1])

    def calculate_rsi(self, df: pd.DataFrame, period: int = 14) -> float:
        if len(df) < period + 1:
            return 50.0
        delta = df['close'].diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
        rs = gain / (loss + 1e-10)
        rsi = 100 - (100 / (1 + rs))
        return float(rsi.iloc[-1])

    def calculate_atr(self, df: pd.DataFrame, period: int = 14) -> float:
        """Average True Range - used both to pick SCALP/SWING regime and to size SL/TP."""
        if len(df) < period + 1:
            return 0.0

        high_low = df['high'] - df['low']
        high_close = np.abs(df['high'] - df['close'].shift())
        low_close = np.abs(df['low'] - df['close'].shift())

        ranges = pd.concat([high_low, high_close, low_close], axis=1)
        true_range = ranges.max(axis=1)
        atr = true_range.rolling(window=period).mean()
        return float(atr.iloc[-1])

    def atr_to_pips(self, atr_value: float, point: float) -> float:
        """Convert a raw ATR price value into pips (assumes 5/3-digit broker quoting)."""
        if point == 0:
            return 0.0
        return atr_value / point / 10

    def calculate_atr_sl_tp(self, atr_pips: float, sl_multiplier: float, tp_multiplier: float,
                             min_sl_pips: float = 5.0) -> tuple[float, float]:
        """
        Scale SL/TP to current volatility instead of using fixed pip counts.
        Returns (sl_pips, tp_pips). Floors SL so it's never absurdly tight in dead markets.
        """
        sl_pips = max(atr_pips * sl_multiplier, min_sl_pips)
        tp_pips = atr_pips * tp_multiplier
        return round(sl_pips, 1), round(tp_pips, 1)

    def is_spread_acceptable(self, tick, point: float, max_spread_pips: float) -> bool:
        """
        Guards against entering trades when the spread has blown out
        (common around news events) - a major source of silent losses.
        """
        if tick is None or point == 0:
            return False
        spread_price = tick.ask - tick.bid
        spread_pips = spread_price / point / 10
        return spread_pips <= max_spread_pips
