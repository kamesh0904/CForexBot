# backtest.py - Strategy backtester using exported candle CSVs.
#
# Replays historical candles through the EMA + RSI + ATR entry/exit logic
# and reports performance metrics.
#
# Usage:
#   py backtest.py                          # run on all available CSVs
#   py backtest.py EURUSD_H1_500_candles.csv  # run on a specific file

import argparse
import json
import os
import glob
import pandas as pd
import numpy as np


class Backtester:
    """
    Replays candle data through the bot's entry/exit logic and tracks results.
    """

    def __init__(
        self,
        ema_period=50,
        rsi_period=14,
        atr_period=14,
        atr_sl_mult=1.5,
        atr_tp_mult=3.0,
        rsi_buy_threshold=55,
        rsi_sell_threshold=45,
        rsi_overbought=80,
        rsi_oversold=20,
        risk_per_trade=0.005,
        starting_balance=10000.0,
        breakeven_trigger_r=1.0,
        trailing_atr_mult=1.0,
    ):
        self.ema_period = ema_period
        self.rsi_period = rsi_period
        self.atr_period = atr_period
        self.atr_sl_mult = atr_sl_mult
        self.atr_tp_mult = atr_tp_mult
        self.rsi_buy_threshold = rsi_buy_threshold
        self.rsi_sell_threshold = rsi_sell_threshold
        self.rsi_overbought = rsi_overbought
        self.rsi_oversold = rsi_oversold
        self.risk_per_trade = risk_per_trade
        self.starting_balance = starting_balance
        self.breakeven_trigger_r = breakeven_trigger_r
        self.trailing_atr_mult = trailing_atr_mult

    def calculate_ema(self, series, period):
        return series.ewm(span=period, adjust=False).mean()

    def calculate_rsi(self, series, period):
        delta = series.diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
        rs = gain / (loss + 1e-10)
        return 100 - (100 / (1 + rs))

    def calculate_atr(self, df, period):
        high_low = df["high"] - df["low"]
        high_close = np.abs(df["high"] - df["close"].shift())
        low_close = np.abs(df["low"] - df["close"].shift())
        ranges = pd.concat([high_low, high_close, low_close], axis=1)
        true_range = ranges.max(axis=1)
        return true_range.rolling(window=period).mean()

    def run(self, csv_path: str) -> dict:
        """Run backtest on a single CSV file. Returns a results dict."""
        df = pd.read_csv(csv_path)
        required_columns = {"open", "high", "low", "close"}
        missing_columns = required_columns - set(df.columns)
        if missing_columns:
            raise ValueError(
                f"{csv_path} is missing required columns: "
                f"{', '.join(sorted(missing_columns))}"
            )

        if "time" in df.columns:
            df["time"] = pd.to_datetime(df["time"])
            df = df.sort_values("time").reset_index(drop=True)

        # Calculate indicators
        df["ema"] = self.calculate_ema(df["close"], self.ema_period)
        df["rsi"] = self.calculate_rsi(df["close"], self.rsi_period)
        df["atr"] = self.calculate_atr(df, self.atr_period)

        # Determine pip value from the data (JPY pairs have different pip size)
        filename = os.path.basename(csv_path).upper()
        pip_size = 0.01 if "JPY" in filename else 0.0001

        balance = self.starting_balance
        peak_balance = balance
        max_drawdown = 0.0

        trades = []
        in_trade = False
        trade = {}

        def record_exit(exit_price, reason, exit_idx):
            nonlocal balance, peak_balance, max_drawdown, trade
            direction = 1 if trade["side"] == "BUY" else -1
            pnl_price = (exit_price - trade["entry_price"]) * direction
            pnl_pips = pnl_price / pip_size
            pnl_cash = pnl_pips * 10 * trade["lot"]

            trade["exit_price"] = float(exit_price)
            trade["exit_reason"] = reason
            trade["exit_idx"] = exit_idx
            trade["pnl_pips"] = float(pnl_pips)
            trade["pnl_cash"] = float(pnl_cash)
            trade["r_multiple"] = (
                pnl_price / trade["initial_risk_price"]
                if trade["initial_risk_price"] > 0 else 0.0
            )
            if "time" in df.columns:
                trade["exit_time"] = str(df.iloc[exit_idx]["time"])
            trades.append(trade)

            balance += pnl_cash
            peak_balance = max(peak_balance, balance)
            drawdown = (
                (peak_balance - balance) / peak_balance
                if peak_balance > 0 else 0.0
            )
            max_drawdown = max(max_drawdown, drawdown)

        # Need enough history for indicators
        start_idx = max(self.ema_period, self.rsi_period, self.atr_period) + 5

        for i in range(start_idx, len(df)):
            row = df.iloc[i]
            price = row["close"]
            ema = row["ema"]
            rsi = row["rsi"]
            atr = row["atr"]

            if pd.isna(ema) or pd.isna(rsi) or pd.isna(atr) or atr <= 0:
                continue

            atr_pips = atr / pip_size if pip_size > 0 else 0
            sl_pips = max(atr_pips * self.atr_sl_mult, 5.0)
            tp_pips = atr_pips * self.atr_tp_mult

            if in_trade:
                exit_price = None
                exit_reason = None

                # Conservatively treat SL as occurring first if both SL and TP
                # are touched inside one candle.
                if trade["side"] == "BUY":
                    if row["low"] <= trade["sl"]:
                        exit_price, exit_reason = trade["sl"], "SL"
                    elif row["high"] >= trade["tp"]:
                        exit_price, exit_reason = trade["tp"], "TP"
                else:
                    if row["high"] >= trade["sl"]:
                        exit_price, exit_reason = trade["sl"], "SL"
                    elif row["low"] <= trade["tp"]:
                        exit_price, exit_reason = trade["tp"], "TP"

                if exit_price is not None:
                    record_exit(exit_price, exit_reason, i)
                    in_trade = False
                    trade = {}
                    continue

                if not trade.get("breakeven_hit", False):
                    favorable_move = (
                        price - trade["entry_price"]
                        if trade["side"] == "BUY"
                        else trade["entry_price"] - price
                    )
                    if (
                        favorable_move
                        >= trade["initial_risk_price"] * self.breakeven_trigger_r
                    ):
                        buffer = pip_size
                        trade["sl"] = (
                            trade["entry_price"] + buffer
                            if trade["side"] == "BUY"
                            else trade["entry_price"] - buffer
                        )
                        trade["breakeven_hit"] = True
                elif atr > 0:
                    new_trail = (
                        price - atr * self.trailing_atr_mult
                        if trade["side"] == "BUY"
                        else price + atr * self.trailing_atr_mult
                    )
                    if (
                        trade["side"] == "BUY" and new_trail > trade["sl"]
                    ) or (
                        trade["side"] == "SELL" and new_trail < trade["sl"]
                    ):
                        trade["sl"] = new_trail

                trend_reversed = (
                    trade["side"] == "BUY" and price < ema
                ) or (
                    trade["side"] == "SELL" and price > ema
                )
                if trend_reversed:
                    record_exit(price, "Trend reversal", i)
                    in_trade = False
                    trade = {}
                    continue
            else:
                # Entry logic
                lot = round(
                    max(0.01, min(
                        (balance * self.risk_per_trade) / (sl_pips * 10),
                        0.10
                    )), 2
                )

                # BUY signal
                if (price > ema
                        and rsi > self.rsi_buy_threshold
                        and rsi < self.rsi_overbought):
                    initial_risk_price = sl_pips * pip_size
                    sl = price - initial_risk_price
                    tp = price + tp_pips * pip_size
                    trade = {
                        "side": "BUY",
                        "entry_price": price,
                        "sl": sl,
                        "tp": tp,
                        "sl_pips": sl_pips,
                        "tp_pips": tp_pips,
                        "lot": lot,
                        "entry_idx": i,
                        "breakeven_hit": False,
                        "initial_risk_price": initial_risk_price,
                    }
                    if "time" in df.columns:
                        trade["entry_time"] = str(row["time"])
                    in_trade = True

                # SELL signal
                elif (price < ema
                      and rsi < self.rsi_sell_threshold
                      and rsi > self.rsi_oversold):
                    initial_risk_price = sl_pips * pip_size
                    sl = price + initial_risk_price
                    tp = price - tp_pips * pip_size
                    trade = {
                        "side": "SELL",
                        "entry_price": price,
                        "sl": sl,
                        "tp": tp,
                        "sl_pips": sl_pips,
                        "tp_pips": tp_pips,
                        "lot": lot,
                        "entry_idx": i,
                        "breakeven_hit": False,
                        "initial_risk_price": initial_risk_price,
                    }
                    if "time" in df.columns:
                        trade["entry_time"] = str(row["time"])
                    in_trade = True

        if in_trade:
            last_idx = len(df) - 1
            record_exit(float(df.iloc[last_idx]["close"]), "End of data", last_idx)

        return self._compute_stats(trades, balance, max_drawdown, csv_path)

    def _compute_stats(self, trades, final_balance, max_drawdown, csv_path) -> dict:
        if not trades:
            return {
                "file": os.path.basename(csv_path),
                "total_trades": 0,
                "message": "No trades generated",
            }

        wins = [t for t in trades if t["pnl_pips"] > 0]
        losses = [t for t in trades if t["pnl_pips"] <= 0]

        total_pnl_pips = sum(t["pnl_pips"] for t in trades)
        avg_win_pips = np.mean([t["pnl_pips"] for t in wins]) if wins else 0
        avg_loss_pips = np.mean([abs(t["pnl_pips"]) for t in losses]) if losses else 0

        gross_profit = sum(t["pnl_pips"] for t in wins) if wins else 0
        gross_loss = abs(sum(t["pnl_pips"] for t in losses)) if losses else 0
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else float("inf")

        avg_rr = avg_win_pips / avg_loss_pips if avg_loss_pips > 0 else float("inf")

        # Longest losing streak
        max_streak = 0
        current_streak = 0
        for t in trades:
            if t["pnl_pips"] <= 0:
                current_streak += 1
                max_streak = max(max_streak, current_streak)
            else:
                current_streak = 0

        # Exit reason breakdown
        exit_reasons = {}
        for t in trades:
            reason = t.get("exit_reason", "Unknown")
            exit_reasons[reason] = exit_reasons.get(reason, 0) + 1

        return {
            "file": os.path.basename(csv_path),
            "total_trades": len(trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": f"{len(wins)/len(trades)*100:.1f}%",
            "total_pnl_pips": round(total_pnl_pips, 1),
            "avg_win_pips": round(avg_win_pips, 1),
            "avg_loss_pips": round(avg_loss_pips, 1),
            "avg_rr": round(avg_rr, 2),
            "profit_factor": round(profit_factor, 2),
            "max_drawdown": f"{max_drawdown*100:.2f}%",
            "longest_losing_streak": max_streak,
            "final_balance": round(final_balance, 2),
            "net_return": f"{(final_balance/self.starting_balance - 1)*100:.2f}%",
            "exit_reasons": exit_reasons,
        }


def print_results(results: dict):
    print("\n" + "=" * 65)
    print(f"  BACKTEST RESULTS: {results['file']}")
    print("=" * 65)

    if results.get("message"):
        print(f"  {results['message']}")
        return

    print(f"  Total Trades:         {results['total_trades']}")
    print(f"  Wins / Losses:        {results['wins']} / {results['losses']}")
    print(f"  Win Rate:             {results['win_rate']}")
    print(f"  Total PnL (pips):     {results['total_pnl_pips']}")
    print(f"  Avg Win (pips):       {results['avg_win_pips']}")
    print(f"  Avg Loss (pips):      {results['avg_loss_pips']}")
    print(f"  Avg R:R:              {results['avg_rr']}")
    print(f"  Profit Factor:        {results['profit_factor']}")
    print(f"  Max Drawdown:         {results['max_drawdown']}")
    print(f"  Longest Losing Streak:{results['longest_losing_streak']}")
    print(f"  Final Balance:        ${results['final_balance']}")
    print(f"  Net Return:           {results['net_return']}")
    print(f"  Exit Reasons:         {results['exit_reasons']}")
    print("=" * 65)


def write_summary_csv(results: list[dict], output_path: str) -> None:
    rows = []
    for result in results:
        row = dict(result)
        if "exit_reasons" in row:
            row["exit_reasons"] = json.dumps(row["exit_reasons"], sort_keys=True)
        rows.append(row)
    pd.DataFrame(rows).to_csv(output_path, index=False)
    print(f"\nSummary CSV saved to: {output_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Backtest the EMA + RSI + ATR strategy on candle CSV files."
    )
    parser.add_argument(
        "csv_files",
        nargs="*",
        help="Candle CSV files. Defaults to every *_candles.csv in this folder.",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Optional path for a CSV summary report.",
    )
    args = parser.parse_args()

    bt = Backtester()

    csv_files = args.csv_files or sorted(glob.glob("*_candles.csv"))

    if not csv_files:
        print("No candle CSV files found. Export some first with export_candles.py")
        raise SystemExit(1)

    print(f"Found {len(csv_files)} CSV file(s) to backtest.\n")

    all_results = []
    for csv_file in csv_files:
        if not os.path.exists(csv_file):
            print(f"File not found: {csv_file}")
            continue
        results = bt.run(csv_file)
        print_results(results)
        all_results.append(results)

    if args.output and all_results:
        write_summary_csv(all_results, args.output)

    # Summary across all files
    if len(all_results) > 1:
        total_trades = sum(r.get("total_trades", 0) for r in all_results)
        total_wins = sum(r.get("wins", 0) for r in all_results)
        total_losses = sum(r.get("losses", 0) for r in all_results)
        total_pnl = sum(r.get("total_pnl_pips", 0) for r in all_results)

        print("\n" + "=" * 65)
        print("  OVERALL SUMMARY")
        print("=" * 65)
        print(f"  Files tested:    {len(all_results)}")
        print(f"  Total Trades:    {total_trades}")
        print(f"  Total Wins:      {total_wins}")
        print(f"  Total Losses:    {total_losses}")
        if total_trades > 0:
            print(f"  Win Rate:        {total_wins/total_trades*100:.1f}%")
        print(f"  Total PnL:       {round(total_pnl, 1)} pips")
        print("=" * 65)
