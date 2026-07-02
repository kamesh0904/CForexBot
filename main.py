# main.py - Trading loop with reconnect handling, risk circuit breakers,
# spread filtering, ATR-scaled stop/target sizing, trailing stop/breakeven,
# liquidity+FVG confluence, correlation filter, loss cooldown, time-based exit,
# and Telegram command control.

import MetaTrader5 as mt5
import time
import json
import os
import tempfile
from datetime import datetime, timedelta
from session_manager import SessionManager
from trend_engine import TrendEngine
from strategy_liquidity_fvg import LiquidityFVGStrategy
from telegram_bot import bot_control, start_telegram_listener
import config
from indicators import TechnicalAnalysis
from execution import TradeExecutor
from risk_manager import RiskManager
from trade_journal import TradeJournal
from mt5_helpers import connect_to_mt5, get_ohlc_data
from logger_setup import get_logger

log = get_logger()

# ---------------------------------------------------------------- state I/O

REQUIRED_STATE_KEYS = config.BOT_STATE_REQUIRED_KEYS
COOLDOWNS_STATE_KEY = "_cooldowns"


def load_bot_state() -> dict:
    if os.path.exists(config.STATE_FILE):
        try:
            with open(config.STATE_FILE, "r") as f:
                state = json.load(f)
                return state if isinstance(state, dict) else {}
        except Exception as e:
            log.warning(f"Could not read state file, starting fresh: {e}")
            return {}
    return {}


def validate_bot_state(state: dict) -> dict:
    """Drop entries missing required keys so stale/incomplete entries don't cause issues."""
    cleaned = {}
    raw_cooldowns = state.get(COOLDOWNS_STATE_KEY, {})
    if isinstance(raw_cooldowns, dict):
        cleaned[COOLDOWNS_STATE_KEY] = {
            str(symbol): value
            for symbol, value in raw_cooldowns.items()
            if isinstance(value, str)
        }

    for symbol, data in state.items():
        if symbol == COOLDOWNS_STATE_KEY:
            continue
        if not isinstance(data, dict):
            log.warning(f"Dropping stale bot_state entry for {symbol}: value is not an object")
            continue
        missing = [k for k in REQUIRED_STATE_KEYS if k not in data]
        if missing:
            log.warning(
                f"Dropping stale bot_state entry for {symbol}: "
                f"missing keys {missing}"
            )
        else:
            cleaned[symbol] = dict(data)
            if "mode" not in cleaned[symbol]:
                decision = str(cleaned[symbol].get("mtf_decision", ""))
                cleaned[symbol]["mode"] = "SWING" if decision.startswith("SWING") else "SCALP"

    if not cleaned.get(COOLDOWNS_STATE_KEY):
        cleaned.pop(COOLDOWNS_STATE_KEY, None)
    return cleaned


def save_bot_state(state: dict) -> None:
    """
    Atomic write: write to a temp file then rename over the original.
    Prevents a corrupted/half-written state file if the process dies mid-save.
    """
    dir_name = os.path.dirname(os.path.abspath(config.STATE_FILE)) or "."
    try:
        with tempfile.NamedTemporaryFile("w", dir=dir_name, delete=False, suffix=".tmp") as tmp:
            json.dump(state, tmp, indent=4)
            tmp_path = tmp.name
        os.replace(tmp_path, config.STATE_FILE)
    except Exception as e:
        log.error(f"Failed to save bot state: {e}")


def restore_cooldowns(state: dict) -> dict:
    """Load unexpired per-symbol cooldowns and remove malformed/expired values."""
    now = datetime.now()
    restored = {}
    for symbol, value in state.get(COOLDOWNS_STATE_KEY, {}).items():
        try:
            expires_at = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            continue
        if expires_at > now:
            restored[symbol] = expires_at

    if restored:
        state[COOLDOWNS_STATE_KEY] = {
            symbol: expires_at.isoformat()
            for symbol, expires_at in restored.items()
        }
    else:
        state.pop(COOLDOWNS_STATE_KEY, None)
    return restored


def set_symbol_cooldown(state: dict, cooldowns: dict, symbol: str, expires_at: datetime) -> None:
    cooldowns[symbol] = expires_at
    state.setdefault(COOLDOWNS_STATE_KEY, {})[symbol] = expires_at.isoformat()


def clear_symbol_cooldown(state: dict, cooldowns: dict, symbol: str) -> None:
    cooldowns.pop(symbol, None)
    stored = state.get(COOLDOWNS_STATE_KEY)
    if isinstance(stored, dict):
        stored.pop(symbol, None)
        if not stored:
            state.pop(COOLDOWNS_STATE_KEY, None)


# ---------------------------------------------------------------- helpers

def calculate_dynamic_lot(account_balance, sl_pips, lot_multiplier=1.0) -> float:
    risk_amount = account_balance * config.RISK_PER_TRADE
    if sl_pips == 0:
        return config.MIN_LOT_SIZE
    calculated_lot = risk_amount / (sl_pips * 10)
    calculated_lot *= lot_multiplier  # reduce during recovery
    return round(max(config.MIN_LOT_SIZE, min(calculated_lot, config.MAX_LOT_SIZE)), 2)


def get_latest_closed_deal(symbol, position_id=None, since=None, lookback_days=7):
    start_time = since or (datetime.now() - timedelta(days=lookback_days))
    end_time = datetime.now()

    deals = mt5.history_deals_get(start_time, end_time, group=f"*{symbol}*")

    if deals is None:
        return None

    closed_deals = []

    for deal in deals:
        if (
            deal.symbol == symbol
            and deal.entry == mt5.DEAL_ENTRY_OUT
            and (position_id is None or deal.position_id == position_id)
        ):
            closed_deals.append(deal)

    if not closed_deals:
        return None

    return max(closed_deals, key=lambda deal: deal.time)


def deal_net_profit(deal) -> float:
    return float(deal.profit + getattr(deal, "commission", 0) + getattr(deal, "swap", 0))


def infer_market_mode(saved_trade: dict) -> str:
    mode = saved_trade.get("mode")
    if mode in {"SWING", "SCALP"}:
        return mode
    decision = str(saved_trade.get("mtf_decision", ""))
    return "SWING" if decision.startswith("SWING") else "SCALP"


def pip_size_from_symbol_info(symbol_info) -> float:
    if symbol_info is None:
        return 0.0001
    return symbol_info.point * 10 if symbol_info.digits in (3, 5) else symbol_info.point


def evaluate_fvg_confluence(strategy, symbol, expected_side):
    """Soft confluence filter: NO_SETUP is allowed, an opposing setup is blocked."""
    bias_df = get_ohlc_data(symbol, mt5.TIMEFRAME_H1, 200)
    setup_df = get_ohlc_data(symbol, mt5.TIMEFRAME_M15, 200)
    if bias_df.empty or setup_df.empty:
        return True, ("DATA_UNAVAILABLE", "NEUTRAL", "Missing candle data")

    signal = strategy.analyze(symbol, bias_df.iloc[:-1], setup_df.iloc[:-1])
    allowed = signal.direction in {"NO_SETUP", expected_side}
    return allowed, (signal.direction, signal.bias, signal.reason)


def is_correlated_exposure(symbol, side, open_positions_by_symbol):
    """
    Check if opening a new trade on `symbol` in direction `side` would
    create double-exposure with an already-open correlated pair.
    """
    # Determine effective USD direction for the new trade
    # For XXX/USD pairs (EURUSD, GBPUSD, AUDUSD): BUY = short USD, SELL = long USD
    # For USD/XXX pairs (USDCAD, USDJPY): BUY = long USD, SELL = short USD
    def effective_usd_direction(sym, trade_side):
        usd_base = sym.startswith("USD")
        if usd_base:
            return "LONG_USD" if trade_side == "BUY" else "SHORT_USD"
        else:
            return "SHORT_USD" if trade_side == "BUY" else "LONG_USD"

    new_usd_dir = effective_usd_direction(symbol, side)

    for group in config.CORRELATED_GROUPS:
        if symbol not in group:
            continue
        for corr_symbol in group:
            if corr_symbol == symbol:
                continue
            if corr_symbol in open_positions_by_symbol:
                existing_side = open_positions_by_symbol[corr_symbol]
                existing_usd_dir = effective_usd_direction(corr_symbol, existing_side)
                if existing_usd_dir == new_usd_dir:
                    return True, corr_symbol
    return False, None


# ---------------------------------------------------------------- main loop

def main():
    log.info("=== AI HYBRID PERSISTENT FOREX BOT STARTING ===")

    if not connect_to_mt5(
        retries=config.MT5_RECONNECT_ATTEMPTS,
        delay=config.MT5_RECONNECT_DELAY_SECONDS,
    ):
        log.error("Could not connect to MT5 after retries. Exiting.")
        return

    ta = TechnicalAnalysis()
    executor = TradeExecutor()
    risk_mgr = RiskManager(config.DAILY_LOSS_LIMIT, config.MAX_DRAWDOWN)
    session_mgr = SessionManager()
    trend_engine = TrendEngine()
    fvg_strategy = LiquidityFVGStrategy()
    journal = TradeJournal()

    bot_state = validate_bot_state(load_bot_state())
    cooldown_until = restore_cooldowns(bot_state)
    save_bot_state(bot_state)  # persist cleaned state

    consecutive_failures = 0

    last_sessions_text = None
    last_market_open = None
    last_session_allowed = None
    last_session_reason = None
    last_global_entry_block_reason = None
    last_mtf_status = {}
    last_mode_status = {}
    last_fvg_status = {}
    last_pnl_status = {}
    last_cash_status = None
    last_heartbeat_time = 0
    last_max_trade_block_status = None

    # Start Telegram command listener
    telegram_cmd = start_telegram_listener()

    try:
        while True:
            # ---- Check Telegram commands ----
            if bot_control.get("close_all_requested"):
                bot_control["close_all_requested"] = False
                log.warning("CLOSE ALL requested via Telegram. Closing all positions...")
                positions = mt5.positions_get()
                closed_count = 0
                failed_count = 0
                for pos in positions or ():
                    symbol = pos.symbol
                    if executor.close_trade(pos):
                        closed_count += 1
                        if pos.profit < 0:
                            expires_at = datetime.now() + timedelta(hours=config.COOLDOWN_HOURS)
                            set_symbol_cooldown(bot_state, cooldown_until, symbol, expires_at)
                        journal.log_event(
                            event="CLOSE", symbol=symbol,
                            mode=bot_state.get(symbol, {}).get("mode", ""),
                            side="BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL",
                            lot=pos.volume, exit_price=pos.price_current,
                            profit=pos.profit, reason="Telegram /closeall",
                            ticket=pos.ticket,
                        )
                        bot_state.pop(symbol, None)
                    else:
                        failed_count += 1
                save_bot_state(bot_state)
                if telegram_cmd:
                    telegram_cmd.send_message(
                        f"Close all finished: {closed_count} closed, {failed_count} failed."
                    )

            acc_info = mt5.account_info()

            if acc_info is None:
                consecutive_failures += 1
                log.warning(f"account_info() returned None ({consecutive_failures} in a row). "
                            f"Attempting reconnect...")
                mt5.shutdown()
                if not connect_to_mt5(
                    retries=config.MT5_RECONNECT_ATTEMPTS,
                    delay=config.MT5_RECONNECT_DELAY_SECONDS,
                ):
                    log.error("Reconnect failed. Will retry next cycle.")
                time.sleep(config.LOOP_SLEEP_SECONDS)
                continue
            consecutive_failures = 0

            current_sessions = session_mgr.current_sessions()
            sessions_text = ', '.join(current_sessions) if current_sessions else 'No active session'

            market_open = session_mgr.is_forex_market_open()
            session_allowed, session_reason = session_mgr.is_session_allowed()

            if sessions_text != last_sessions_text:
                log.info(f"Current Sessions: {sessions_text}")
                last_sessions_text = sessions_text

            if market_open != last_market_open:
                log.info(f"Forex Market Open: {market_open}")
                last_market_open = market_open

            if session_allowed != last_session_allowed or session_reason != last_session_reason:
                log.info(f"Session Filter: {'Allowed' if session_allowed else 'Blocked'} | Reason: {session_reason}")
                last_session_allowed = session_allowed
                last_session_reason = session_reason

            balance = acc_info.balance
            equity = acc_info.equity
            current_pnl = acc_info.profit
            today = datetime.now().date()

            risk_mgr.update(equity, today)
            trading_allowed = risk_mgr.check_limits(equity)
            lot_multiplier = risk_mgr.get_lot_multiplier()

            cash_should_log = False

            if last_cash_status is None:
                cash_should_log = True
            else:
                last_equity, last_pnl, last_trading_allowed = last_cash_status
                cash_should_log = (
                    abs(equity - last_equity) >= 5
                    or abs(current_pnl - last_pnl) >= 5
                    or trading_allowed != last_trading_allowed
                )

            if cash_should_log:
                recovery_tag = " [RECOVERY MODE]" if risk_mgr.is_in_recovery() else ""
                log.info(
                    f"CASH SUMMARY | Balance: ${balance:.2f} | Equity: ${equity:.2f} | "
                    f"PnL: ${current_pnl:.2f} | Risk allowed: {trading_allowed}{recovery_tag}"
                )

                last_cash_status = (equity, current_pnl, trading_allowed)

            global_entry_block_reason = None

            if not market_open:
                global_entry_block_reason = "Market closed: weekend. New entries blocked for all symbols without open trades."
            elif not session_allowed:
                global_entry_block_reason = f"Session blocked new entries: {session_reason}"
            elif bot_control.get("paused"):
                global_entry_block_reason = "Bot paused via Telegram /pause command."

            if global_entry_block_reason != last_global_entry_block_reason:
                if global_entry_block_reason is not None:
                    log.info(global_entry_block_reason)
                else:
                    log.info("Global entry block cleared. New entries can be checked normally.")

                last_global_entry_block_reason = global_entry_block_reason

            open_trade_count = 0
            open_positions_by_symbol = {}  # {symbol: "BUY"/"SELL"} for correlation check
            for check_symbol in config.SYMBOLS:
                check_positions = mt5.positions_get(symbol=check_symbol)
                if check_positions:
                    open_trade_count += len(check_positions)
                    for pos in check_positions:
                        side = "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL"
                        open_positions_by_symbol[check_symbol] = side

            max_trades_reached = open_trade_count >= config.MAX_OPEN_TRADES

            if max_trades_reached != last_max_trade_block_status:
                if max_trades_reached:
                    log.info(
                        f"Max open trades reached: {open_trade_count}/{config.MAX_OPEN_TRADES}. "
                        f"New entries blocked."
                    )
                else:
                    log.info(
                        f"Max open trades clear: {open_trade_count}/{config.MAX_OPEN_TRADES}. "
                        f"New entries can be checked."
                    )

                last_max_trade_block_status = max_trades_reached

            heartbeat_interval = config.HEARTBEAT_OPEN_SECONDS if market_open else config.HEARTBEAT_CLOSED_SECONDS
            current_time = time.time()
            if current_time - last_heartbeat_time >= heartbeat_interval:
                new_entries_currently_allowed = (
                    trading_allowed
                    and global_entry_block_reason is None
                    and not max_trades_reached
                )

                log.info(
                    f"Bot alive | Market open: {market_open} | "
                    f"Monitoring {open_trade_count} open trades | "
                    f"New entries allowed: {new_entries_currently_allowed}"
                )
                last_heartbeat_time = current_time

            for symbol in config.SYMBOLS:
                positions = mt5.positions_get(symbol=symbol)
                if positions is None:
                    log.warning(f"[{symbol}] positions_get returned None: {mt5.last_error()}")
                    continue
                in_trade = len(positions) > 0

                # Reconcile a tracked trade that closed since the last cycle.
                # This must run even while new entries are globally blocked.
                if not in_trade and symbol in bot_state:
                    saved_trade = bot_state.get(symbol, {})
                    entry_time = None
                    try:
                        entry_time = datetime.fromisoformat(saved_trade.get("entry_time", ""))
                    except (TypeError, ValueError):
                        pass
                    closed_deal = get_latest_closed_deal(
                        symbol,
                        position_id=saved_trade.get("ticket"),
                        since=entry_time,
                    )

                    if closed_deal is not None:
                        close_reason = "Closed outside bot"
                        if closed_deal.reason == getattr(mt5, "DEAL_REASON_SL", None):
                            close_reason = "Stop loss hit"
                        elif closed_deal.reason == getattr(mt5, "DEAL_REASON_TP", None):
                            close_reason = "Take profit hit"

                        net_profit = deal_net_profit(closed_deal)
                        if net_profit < 0:
                            expires_at = datetime.now() + timedelta(hours=config.COOLDOWN_HOURS)
                            set_symbol_cooldown(
                                bot_state, cooldown_until, symbol, expires_at
                            )
                            log.info(
                                f"[{symbol}] Loss detected (${net_profit:.2f}). "
                                f"Cooldown until {expires_at.strftime('%H:%M:%S')}."
                            )

                        journal.log_event(
                            event="CLOSE",
                            symbol=symbol,
                            mode=infer_market_mode(saved_trade),
                            side=saved_trade.get("side", "UNKNOWN"),
                            lot=closed_deal.volume,
                            exit_price=closed_deal.price,
                            sl_pips=saved_trade.get("sl_pips", ""),
                            tp_pips=saved_trade.get("tp_pips", ""),
                            profit=net_profit,
                            reason=close_reason,
                            ticket=closed_deal.position_id,
                        )

                    bot_state.pop(symbol, None)
                    save_bot_state(bot_state)

                if not in_trade and global_entry_block_reason is not None:
                    continue

                if not in_trade and open_trade_count >= config.MAX_OPEN_TRADES:
                    continue

                mtf_result = trend_engine.get_mtf_decision(symbol)
                trend_info = mtf_result["trend"]

                w1 = trend_info["W1"]
                d1 = trend_info["D1"]
                h4 = trend_info["H4"]
                h1 = trend_info["H1"]

                mtf_decision = mtf_result["decision"]
                mtf_confidence = mtf_result["confidence"]

                decision = mtf_decision
                confidence = mtf_confidence

                mtf_status = (w1, d1, h4, h1, decision, confidence)

                if last_mtf_status.get(symbol) != mtf_status:
                    log.info(
                        f"[{symbol}] MTF Trend | "
                        f"W1: {w1} | "
                        f"D1: {d1} | "
                        f"H4: {h4} | "
                        f"H1: {h1} | "
                        f"Decision: {decision} | "
                        f"Confidence: {confidence}%"
                    )
                    last_mtf_status[symbol] = mtf_status

                # 1. No open trade -> assess current market regime fresh
                if not in_trade:
                    if not market_open:
                        continue
                    sym_info = mt5.symbol_info(symbol)
                    if sym_info is None:
                        continue

                    if mtf_decision in ["SWING_BUY", "SWING_SELL"]:
                        market_mode = "SWING"
                        trend_tf = mt5.TIMEFRAME_H4
                        entry_tf = mt5.TIMEFRAME_H1

                    elif mtf_decision in ["SCALP_BUY_ONLY", "SCALP_SELL_ONLY"]:
                        market_mode = "SCALP"
                        trend_tf = mt5.TIMEFRAME_H1
                        entry_tf = mt5.TIMEFRAME_M15

                    else:
                        log.debug(f"[{symbol}] MTF mode blocked: {mtf_decision}")
                        continue

                # 2. Already in a trade -> reuse the saved regime for consistency
                else:
                    if symbol in bot_state:
                        market_mode = infer_market_mode(bot_state[symbol])
                        if market_mode == "SWING":
                            trend_tf = mt5.TIMEFRAME_H4
                            entry_tf = mt5.TIMEFRAME_H1
                        else:
                            trend_tf = mt5.TIMEFRAME_H1
                            entry_tf = mt5.TIMEFRAME_M15
                    else:
                        # Bot restarted while a trade was already open and untracked.
                        market_mode = "SCALP"
                        trend_tf = mt5.TIMEFRAME_H1
                        entry_tf = mt5.TIMEFRAME_M15
                        
                df_trend = get_ohlc_data(symbol, trend_tf, config.LOWER_TREND_CANDLES)
                df_entry = get_ohlc_data(symbol, entry_tf, config.ENTRY_CANDLES)

                if df_trend.empty or df_entry.empty:
                    continue

                trend_ema = ta.calculate_ema(df_trend, 50)
                trend_price = df_trend['close'].iloc[-1]
                big_trend = "BULLISH" if trend_price > trend_ema else "BEARISH"

                entry_ema = ta.calculate_ema(df_entry, 50)
                entry_rsi = ta.calculate_rsi(df_entry, 14)
                entry_price = df_entry['close'].iloc[-1]

                # ATR on the entry timeframe drives SL/TP sizing (replaces fixed pip counts)
                entry_atr = ta.calculate_atr(df_entry, 14)
                sym_info = mt5.symbol_info(symbol)
                entry_atr_pips = ta.atr_to_pips(entry_atr, sym_info.point) if sym_info else 0
                sl_pips, tp_pips = ta.calculate_atr_sl_tp(
                    entry_atr_pips, config.ATR_SL_MULTIPLIER, config.ATR_TP_MULTIPLIER
                )

                if market_mode == "SCALP":
                    tp_pips = round(sl_pips * config.SCALP_TP_R_MULTIPLIER, 1)

                mode_status = (
                    market_mode,
                    big_trend,
                )

                if last_mode_status.get(symbol) != mode_status:
                    log.info(f"[{symbol}] Mode: {market_mode} | Trend: {big_trend} | "
                             f"Price: {entry_price:.5f} | RSI: {entry_rsi:.2f} | "
                             f"ATR-SL: {sl_pips} pips | ATR-TP: {tp_pips} pips")
                    last_mode_status[symbol] = mode_status

                if not in_trade:
                    if not market_open:
                        continue

                    if not session_allowed:
                        continue

                    if bot_control.get("paused"):
                        continue

                    if mtf_decision == "NO_TRADE":
                        log.debug(f"[{symbol}] MTF blocked new entry: NO_TRADE | Confidence: {mtf_confidence}%")
                        continue

                    # ---- Per-symbol cooldown check ----
                    if symbol in cooldown_until:
                        if datetime.now() < cooldown_until[symbol]:
                            log.debug(
                                f"[{symbol}] In cooldown until "
                                f"{cooldown_until[symbol].strftime('%H:%M:%S')}. Skipping."
                            )
                            continue
                        else:
                            clear_symbol_cooldown(bot_state, cooldown_until, symbol)
                            save_bot_state(bot_state)
                            log.info(f"[{symbol}] Cooldown expired. Re-entry allowed.")

                    allow_buy = mtf_decision in ["SWING_BUY", "SCALP_BUY_ONLY"]
                    allow_sell = mtf_decision in ["SWING_SELL", "SCALP_SELL_ONLY"]
                    
                    if not trading_allowed:
                        continue  # risk circuit breaker active - skip new entries

                    tick = mt5.symbol_info_tick(symbol)
                    max_spread = config.MAX_SPREAD_PIPS.get(symbol, config.DEFAULT_MAX_SPREAD_PIPS)
                    if not ta.is_spread_acceptable(tick, sym_info.point, max_spread):
                        log.info(f"[{symbol}] Spread too wide, skipping entry this cycle.")
                        continue

                    bot_lot = calculate_dynamic_lot(balance, sl_pips, lot_multiplier)

                    if allow_buy and big_trend == "BULLISH" and entry_price > entry_ema \
                            and entry_rsi > config.RSI_BUY_THRESHOLD \
                            and entry_rsi < config.RSI_BUY_OVERBOUGHT:

                        fvg_allowed, fvg_status = evaluate_fvg_confluence(
                            fvg_strategy, symbol, "BUY"
                        )
                        if last_fvg_status.get(symbol) != fvg_status:
                            log.info(
                                f"[{symbol}] FVG confluence | Signal: {fvg_status[0]} | "
                                f"Bias: {fvg_status[1]} | {fvg_status[2]}"
                            )
                            last_fvg_status[symbol] = fvg_status
                        if not fvg_allowed:
                            log.info(
                                f"[{symbol}] FVG confluence conflict: MTF says BUY but "
                                f"FVG says {fvg_status[0]}. Skipping entry."
                            )
                            continue

                        # ---- Correlation check ----
                        corr_blocked, corr_symbol = is_correlated_exposure(
                            symbol, "BUY", open_positions_by_symbol
                        )
                        if corr_blocked:
                            log.info(
                                f"[{symbol}] Correlation filter: blocked BUY — "
                                f"same USD exposure as open {corr_symbol} trade."
                            )
                            continue

                        log.info(f">>> [{market_mode}] BUY signal on {symbol} | MTF: {mtf_decision}")
                        if executor.open_trade(symbol, "BUY", bot_lot, sl_pips=sl_pips, tp_pips=tp_pips):
                            opened_positions = mt5.positions_get(symbol=symbol) or ()
                            fresh_position = max(
                                opened_positions,
                                key=lambda pos: getattr(pos, "time_msc", pos.time),
                                default=None,
                            )
                            fill_price = (
                                fresh_position.price_open if fresh_position else entry_price
                            )
                            fill_time = (
                                datetime.fromtimestamp(fresh_position.time)
                                if fresh_position else datetime.now()
                            )
                            bot_state[symbol] = {
                                "mode": market_mode,
                                "side": "BUY",
                                "entry_price": fill_price,
                                "sl_pips": sl_pips,
                                "tp_pips": tp_pips,
                                "mtf_decision": mtf_decision,
                                "confidence": mtf_confidence,
                                "entry_time": fill_time.isoformat(),
                                "ticket": fresh_position.ticket if fresh_position else None,
                                "breakeven_hit": False,
                                "trailing_active": False,
                                "last_trailing_sl": None,
                            }
                            save_bot_state(bot_state)
                            open_trade_count += 1
                            open_positions_by_symbol[symbol] = "BUY"

                            journal.log_event(
                                event="OPEN",
                                symbol=symbol,
                                mode=market_mode,
                                side="BUY",
                                lot=fresh_position.volume if fresh_position else bot_lot,
                                entry_price=fill_price,
                                sl_pips=sl_pips,
                                tp_pips=tp_pips,
                                mtf_decision=mtf_decision,
                                confidence=mtf_confidence,
                                w1=w1,
                                d1=d1,
                                h4=h4,
                                h1=h1,
                                lower_trend=big_trend,
                                rsi=round(entry_rsi, 2),
                                reason="BUY signal",
                            )

                    elif allow_sell and big_trend == "BEARISH" and entry_price < entry_ema \
                            and entry_rsi < config.RSI_SELL_THRESHOLD \
                            and entry_rsi > config.RSI_SELL_OVERSOLD:

                        fvg_allowed, fvg_status = evaluate_fvg_confluence(
                            fvg_strategy, symbol, "SELL"
                        )
                        if last_fvg_status.get(symbol) != fvg_status:
                            log.info(
                                f"[{symbol}] FVG confluence | Signal: {fvg_status[0]} | "
                                f"Bias: {fvg_status[1]} | {fvg_status[2]}"
                            )
                            last_fvg_status[symbol] = fvg_status
                        if not fvg_allowed:
                            log.info(
                                f"[{symbol}] FVG confluence conflict: MTF says SELL but "
                                f"FVG says {fvg_status[0]}. Skipping entry."
                            )
                            continue

                        # ---- Correlation check ----
                        corr_blocked, corr_symbol = is_correlated_exposure(
                            symbol, "SELL", open_positions_by_symbol
                        )
                        if corr_blocked:
                            log.info(
                                f"[{symbol}] Correlation filter: blocked SELL — "
                                f"same USD exposure as open {corr_symbol} trade."
                            )
                            continue

                        log.info(f">>> [{market_mode}] SELL signal on {symbol} | MTF: {mtf_decision}")
                        if executor.open_trade(symbol, "SELL", bot_lot, sl_pips=sl_pips, tp_pips=tp_pips):
                            opened_positions = mt5.positions_get(symbol=symbol) or ()
                            fresh_position = max(
                                opened_positions,
                                key=lambda pos: getattr(pos, "time_msc", pos.time),
                                default=None,
                            )
                            fill_price = (
                                fresh_position.price_open if fresh_position else entry_price
                            )
                            fill_time = (
                                datetime.fromtimestamp(fresh_position.time)
                                if fresh_position else datetime.now()
                            )
                            bot_state[symbol] = {
                                "mode": market_mode,
                                "side": "SELL",
                                "entry_price": fill_price,
                                "sl_pips": sl_pips,
                                "tp_pips": tp_pips,
                                "mtf_decision": mtf_decision,
                                "confidence": mtf_confidence,
                                "entry_time": fill_time.isoformat(),
                                "ticket": fresh_position.ticket if fresh_position else None,
                                "breakeven_hit": False,
                                "trailing_active": False,
                                "last_trailing_sl": None,
                            }
                            save_bot_state(bot_state)
                            open_trade_count += 1
                            open_positions_by_symbol[symbol] = "SELL"

                            journal.log_event(
                                event="OPEN",
                                symbol=symbol,
                                mode=market_mode,
                                side="SELL",
                                lot=fresh_position.volume if fresh_position else bot_lot,
                                entry_price=fill_price,
                                sl_pips=sl_pips,
                                tp_pips=tp_pips,
                                mtf_decision=mtf_decision,
                                confidence=mtf_confidence,
                                w1=w1,
                                d1=d1,
                                h4=h4,
                                h1=h1,
                                lower_trend=big_trend,
                                rsi=round(entry_rsi, 2),
                                reason="SELL signal",
                            )

                    else:
                        log.debug(
                            f"[{symbol}] No entry | "
                            f"MTF: {mtf_decision} | "
                            f"Mode: {market_mode} | "
                            f"Allow Buy: {allow_buy} | "
                            f"Allow Sell: {allow_sell} | "
                            f"Lower Trend: {big_trend} | "
                            f"Price > EMA: {entry_price > entry_ema} | "
                            f"Price < EMA: {entry_price < entry_ema} | "
                            f"RSI: {entry_rsi:.2f}"
                        )                                 
                else:
                    current_position = positions[0]
                    pos_type = current_position.type
                    should_close = False
                    close_reason = "Bot exit rule"

                    if symbol not in bot_state:
                        bot_state[symbol] = {
                            "mode": market_mode,
                            "side": "BUY" if pos_type == mt5.ORDER_TYPE_BUY else "SELL",
                            "entry_price": current_position.price_open,
                            "sl_pips": sl_pips,
                            "tp_pips": tp_pips,
                            "mtf_decision": mtf_decision,
                            "confidence": mtf_confidence,
                            "entry_time": datetime.fromtimestamp(current_position.time).isoformat(),
                            "ticket": current_position.ticket,
                            "breakeven_hit": False,
                            "trailing_active": False,
                            "last_trailing_sl": None,
                        }
                        save_bot_state(bot_state)

                    # ---- Time-based exit check ----
                    saved_entry = bot_state.get(symbol, {})
                    entry_time_str = saved_entry.get("entry_time")
                    try:
                        if entry_time_str:
                            entry_time = datetime.fromisoformat(entry_time_str)
                        else:
                            entry_time = datetime.fromtimestamp(current_position.time)
                        max_hold = (
                            config.MAX_SWING_HOLD_HOURS if market_mode == "SWING"
                            else config.MAX_SCALP_HOLD_HOURS
                        )
                        if datetime.now() - entry_time > timedelta(hours=max_hold):
                            should_close = True
                            close_reason = f"Max hold time exceeded ({max_hold}h)"
                            log.info(
                                f"[{symbol}] {close_reason}. "
                                f"Entry: {entry_time.isoformat()}"
                            )
                    except (ValueError, TypeError, OSError):
                        log.warning(f"[{symbol}] Could not parse trade entry time.")

                    # ---- Trend reversal exit ----
                    if not should_close:
                        if market_mode == "SCALP":
                            if pos_type == mt5.ORDER_TYPE_BUY and entry_price < entry_ema:
                                should_close = True
                                close_reason = "Scalp exit: price below EMA"
                            elif pos_type == mt5.ORDER_TYPE_SELL and entry_price > entry_ema:
                                should_close = True
                                close_reason = "Scalp exit: price above EMA"

                        elif market_mode == "SWING":
                            if pos_type == mt5.ORDER_TYPE_BUY and big_trend == "BEARISH":
                                should_close = True
                                close_reason = "Swing exit: trend reversed to BEARISH"
                            elif pos_type == mt5.ORDER_TYPE_SELL and big_trend == "BULLISH":
                                should_close = True
                                close_reason = "Swing exit: trend reversed to BULLISH"

                    if should_close:
                        position_side = "BUY" if pos_type == mt5.ORDER_TYPE_BUY else "SELL"

                        log.info(f">>> [{market_mode}] Closing trade for {symbol}: {close_reason}")
                        if executor.close_trade(current_position):
                            # Check if this was a loss for cooldown
                            if current_position.profit < 0:
                                expires_at = datetime.now() + timedelta(
                                    hours=config.COOLDOWN_HOURS
                                )
                                set_symbol_cooldown(
                                    bot_state, cooldown_until, symbol, expires_at
                                )
                                log.info(
                                    f"[{symbol}] Loss on close (${current_position.profit:.2f}). "
                                    f"Cooldown until {expires_at.strftime('%H:%M:%S')}."
                                )

                            journal.log_event(
                                event="CLOSE",
                                symbol=symbol,
                                mode=market_mode,
                                side=position_side,
                                lot=current_position.volume,
                                entry_price=current_position.price_open,
                                exit_price=current_position.price_current,
                                sl=current_position.sl,
                                tp=current_position.tp,
                                profit=current_position.profit,
                                mtf_decision=mtf_decision,
                                confidence=mtf_confidence,
                                w1=w1,
                                d1=d1,
                                h4=h4,
                                h1=h1,
                                lower_trend=big_trend,
                                rsi=round(entry_rsi, 2),
                                reason=close_reason,
                                ticket=current_position.ticket,
                            )

                            bot_state.pop(symbol, None)
                            save_bot_state(bot_state)
                    else:
                        # ---- Breakeven & Trailing Stop Logic ----
                        saved = bot_state.get(symbol, {})
                        breakeven_hit = saved.get("breakeven_hit", False)
                        saved_entry_price = saved.get("entry_price", current_position.price_open)
                        saved_sl_pips = saved.get("sl_pips", sl_pips)

                        pip_size = pip_size_from_symbol_info(sym_info)
                        sl_distance_price = saved_sl_pips * pip_size
                        current_price = current_position.price_current

                        if pos_type == mt5.ORDER_TYPE_BUY:
                            price_move = current_price - saved_entry_price
                        else:
                            price_move = saved_entry_price - current_price

                        # Breakeven: move SL to entry when price moves 1× SL distance
                        if not breakeven_hit and sl_distance_price > 0:
                            if price_move >= sl_distance_price * config.BREAKEVEN_TRIGGER_R:
                                buffer = config.BREAKEVEN_BUFFER_PIPS * pip_size
                                if pos_type == mt5.ORDER_TYPE_BUY:
                                    new_sl = saved_entry_price + buffer
                                else:
                                    new_sl = saved_entry_price - buffer

                                # Only modify if new SL is better than current
                                current_sl = current_position.sl
                                sl_is_better = (
                                    (pos_type == mt5.ORDER_TYPE_BUY and new_sl > current_sl)
                                    or (
                                        pos_type == mt5.ORDER_TYPE_SELL
                                        and (current_sl == 0 or new_sl < current_sl)
                                    )
                                )

                                if sl_is_better:
                                    if executor.modify_sl(current_position, new_sl):
                                        bot_state[symbol]["breakeven_hit"] = True
                                        breakeven_hit = True
                                        save_bot_state(bot_state)
                                        log.info(
                                            f"[{symbol}] BREAKEVEN activated. "
                                            f"SL moved to {new_sl:.5f}"
                                        )

                        # Trailing stop: after breakeven, trail SL at 1× ATR behind price
                        elif breakeven_hit and entry_atr > 0:
                            trail_distance = entry_atr * config.TRAILING_ATR_MULTIPLIER

                            if pos_type == mt5.ORDER_TYPE_BUY:
                                new_trail_sl = current_price - trail_distance
                                if new_trail_sl > current_position.sl:
                                    if executor.modify_sl(current_position, new_trail_sl):
                                        bot_state[symbol]["trailing_active"] = True
                                        bot_state[symbol]["last_trailing_sl"] = new_trail_sl
                                        save_bot_state(bot_state)
                                        log.info(
                                            f"[{symbol}] Trailing SL updated to {new_trail_sl:.5f}"
                                        )
                            else:
                                new_trail_sl = current_price + trail_distance
                                if current_position.sl == 0 or new_trail_sl < current_position.sl:
                                    if executor.modify_sl(current_position, new_trail_sl):
                                        bot_state[symbol]["trailing_active"] = True
                                        bot_state[symbol]["last_trailing_sl"] = new_trail_sl
                                        save_bot_state(bot_state)
                                        log.info(
                                            f"[{symbol}] Trailing SL updated to {new_trail_sl:.5f}"
                                        )

                        # ---- PnL logging (change-based) ----
                        pnl_should_log = False
                        last_pnl_entry = last_pnl_status.get(symbol)

                        if last_pnl_entry is None:
                            pnl_should_log = True
                        else:
                            last_ticket, last_logged_profit = last_pnl_entry
                            pnl_should_log = (
                                current_position.ticket != last_ticket
                                or abs(current_position.profit - last_logged_profit) >= 5
                            )

                        if pnl_should_log:
                            be_tag = " [BE]" if breakeven_hit else ""
                            log.info(f"[{symbol}] Trade running. PnL: ${current_position.profit:.2f}{be_tag}")
                            last_pnl_status[symbol] = (current_position.ticket, current_position.profit)
                            
            time.sleep(config.LOOP_SLEEP_SECONDS)

    except KeyboardInterrupt:
        log.info("Bot stopped by user (Ctrl+C).")
    except Exception as e:
        log.exception(f"Unhandled exception in main loop: {e}")
    finally:
        if telegram_cmd:
            telegram_cmd.stop()
        mt5.shutdown()
        log.info("MT5 connection closed. Bot shut down.")

if __name__ == "__main__":
    main()
