import time

import MetaTrader5 as mt5

import config
from mt5_helpers import connect_to_mt5, get_ohlc_data
from strategy_liquidity_fvg import LiquidityFVGStrategy


if __name__ == "__main__":
    if not connect_to_mt5(silent=True):
        raise SystemExit

    strategy = LiquidityFVGStrategy()
    last_status = {}

    try:
        while True:
            for symbol in config.SYMBOLS:
                # Use closed candles only
                bias_df = get_ohlc_data(symbol, mt5.TIMEFRAME_H1, 200).iloc[:-1]
                setup_df = get_ohlc_data(symbol, mt5.TIMEFRAME_M15, 200).iloc[:-1]

                signal = strategy.analyze(symbol, bias_df, setup_df)

                status = (
                    signal.direction,
                    signal.bias,
                    signal.reason,
                    signal.sweep_price,
                    signal.fvg_low,
                    signal.fvg_high,
                    signal.fvg_ce,
                    signal.entry_price,
                    signal.sl,
                    signal.tp,
                )

                if last_status.get(symbol) != status:
                    print(
                        f"{symbol} | Direction: {signal.direction} | "
                        f"Bias: {signal.bias} | "
                        f"Sweep: {signal.sweep_price} | "
                        f"FVG: {signal.fvg_low} - {signal.fvg_high} | "
                        f"CE: {signal.fvg_ce} | "
                        f"Entry: {signal.entry_price} | "
                        f"SL: {signal.sl} | "
                        f"TP: {signal.tp} | "
                        f"Reason: {signal.reason}"
                    )

                    last_status[symbol] = status

            time.sleep(60)

    except KeyboardInterrupt:
        print("Liquidity FVG monitor stopped.")

    finally:
        mt5.shutdown()
        print("MT5 shutdown.")
