# mt5_helpers.py - Shared MT5 connection and OHLC data helpers.
# Single source of truth - all scripts import from here instead of duplicating.

import time
import pandas as pd
import MetaTrader5 as mt5
import config
from logger_setup import get_logger

log = get_logger()


def connect_to_mt5(retries: int = 1, delay: int = 5, silent: bool = False) -> bool:
    """
    Connect to the MT5 terminal.

    Parameters
    ----------
    retries : int
        Number of connection attempts (default 1 for utility scripts,
        main.py passes config.MT5_RECONNECT_ATTEMPTS).
    delay : int
        Seconds to wait between retries.
    silent : bool
        If True, use print() instead of the logger (for lightweight scripts).
    """
    _log = (lambda msg: print(msg)) if silent else log.info
    _warn = (lambda msg: print(msg)) if silent else log.warning

    for attempt in range(1, retries + 1):
        if mt5.initialize(
            path=config.MT5_PATH,
            login=config.LOGIN,
            password=config.PASSWORD,
            server=config.SERVER,
        ):
            _log("MT5 connected successfully.")
            return True
        _warn(
            f"MT5 connect attempt {attempt}/{retries} failed: "
            f"{mt5.last_error()}. Retrying in {delay}s..."
        )
        if attempt < retries:
            time.sleep(delay)
    return False


def get_ohlc_data(symbol: str, timeframe, number_of_candles: int = 100) -> pd.DataFrame:
    """Fetch OHLC candle data from MT5 and return as a DataFrame."""
    rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, number_of_candles)
    if rates is None or len(rates) == 0:
        return pd.DataFrame()
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    return df
