import MetaTrader5 as mt5

import config
from mt5_helpers import connect_to_mt5, get_ohlc_data
from strategy_liquidity_fvg import LiquidityFVGStrategy


if __name__ == "__main__":
    if not connect_to_mt5(silent=True):
        raise SystemExit

    strategy = LiquidityFVGStrategy()

    for symbol in config.SYMBOLS:
        bias_df = get_ohlc_data(symbol, mt5.TIMEFRAME_H1, 200).iloc[:-1]
        setup_df = get_ohlc_data(symbol, mt5.TIMEFRAME_M15, 200).iloc[:-1]

        signal = strategy.analyze(symbol, bias_df, setup_df)

        print(
            f"{symbol} | Direction: {signal.direction} | "
            f"Bias: {signal.bias} | "
            f"Sweep: {signal.sweep_price} | "
            f"FVG Low: {signal.fvg_low} | "
            f"FVG High: {signal.fvg_high} | "
            f"FVG CE: {signal.fvg_ce} | "
            f"Entry: {signal.entry_price} | "
            f"SL: {signal.sl} | "
            f"TP: {signal.tp} | "
            f"RR: {signal.rr} | "
            f"Reason: {signal.reason}"
        )

    mt5.shutdown()