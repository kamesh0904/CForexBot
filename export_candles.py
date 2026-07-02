import sys
import MetaTrader5 as mt5
from mt5_helpers import connect_to_mt5, get_ohlc_data


TIMEFRAMES = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1,
    "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1,
    "W1": mt5.TIMEFRAME_W1,
}


def export_candles(symbol, timeframe_name, bars):
    timeframe_name = timeframe_name.upper()

    if timeframe_name not in TIMEFRAMES:
        print(f"Invalid timeframe: {timeframe_name}")
        print("Use one of:", ", ".join(TIMEFRAMES.keys()))
        return

    timeframe = TIMEFRAMES[timeframe_name]

    df = get_ohlc_data(symbol, timeframe, bars)
    if df.empty:
        print("No candle data found:", mt5.last_error())
        return

    filename = f"{symbol}_{timeframe_name}_{bars}_candles.csv"
    df.to_csv(filename, index=False)

    print(f"Saved CSV: {filename}")
    print(df.tail())


if __name__ == "__main__":
    if len(sys.argv) != 4:
        print("Usage:")
        print("py -3.10 export_candles.py SYMBOL TIMEFRAME BARS")
        print("Example:")
        print("py -3.10 export_candles.py USDCAD M15 500")
        sys.exit()

    symbol = sys.argv[1].upper()
    timeframe_name = sys.argv[2].upper()
    bars = int(sys.argv[3])

    if connect_to_mt5(silent=True):
        export_candles(symbol, timeframe_name, bars)
        mt5.shutdown()
