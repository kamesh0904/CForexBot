# execution.py - Order placement, position closing, SL modification, and Telegram alerts.

import MetaTrader5 as mt5
import requests
import config
from logger_setup import get_logger

log = get_logger()


class TradeExecutor:
    def __init__(self):
        self.token = config.TELEGRAM_TOKEN
        self.chat_id = config.TELEGRAM_CHAT_ID

    def send_telegram_message(self, message: str):
        if not self.token or not self.chat_id:
            return
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {"chat_id": self.chat_id, "text": message}
        try:
            requests.post(url, json=payload, timeout=10)
        except Exception as e:
            log.warning(f"Telegram send failed: {e}")

    def get_filling_mode(self, symbol):
        symbol_info = mt5.symbol_info(symbol)
        if symbol_info is None:
            return mt5.ORDER_FILLING_FOK
        filling = symbol_info.filling_mode
        if filling & mt5.ORDER_FILLING_FOK:
            return mt5.ORDER_FILLING_FOK
        elif filling & mt5.ORDER_FILLING_IOC:
            return mt5.ORDER_FILLING_IOC
        else:
            return mt5.ORDER_FILLING_RETURN

    def check_and_correct_volume(self, symbol, requested_lot):
        """Clamp + round lot size to the broker's allowed min/max/step (fixes error 10014)."""
        sym_info = mt5.symbol_info(symbol)
        if sym_info is None:
            return requested_lot

        min_volume = sym_info.volume_min
        max_volume = sym_info.volume_max
        volume_step = sym_info.volume_step

        corrected_lot = max(requested_lot, min_volume)
        corrected_lot = min(corrected_lot, max_volume)
        corrected_lot = round(corrected_lot / volume_step) * volume_step
        return round(corrected_lot, 2)

    def open_trade(self, symbol, order_type, lot_size, sl_pips, tp_pips):
        mt5.symbol_select(symbol, True)

        tick = mt5.symbol_info_tick(symbol)
        sym_info = mt5.symbol_info(symbol)

        if tick is None or sym_info is None:
            log.error(f"Cannot fetch tick/symbol info for '{symbol}'. Check it exists in Market Watch.")
            return False

        final_lot = self.check_and_correct_volume(symbol, lot_size)
        log.info(f"Volume check [{symbol}]: requested={lot_size} -> adjusted={final_lot}")

        point = sym_info.point
        if order_type == "BUY":
            type_m = mt5.ORDER_TYPE_BUY
            price = tick.ask
            sl = price - (sl_pips * 10 * point)
            tp = price + (tp_pips * 10 * point)
        else:
            type_m = mt5.ORDER_TYPE_SELL
            price = tick.bid
            sl = price + (sl_pips * 10 * point)
            tp = price - (tp_pips * 10 * point)

        filling_modes_to_try = [
            self.get_filling_mode(symbol),
            mt5.ORDER_FILLING_RETURN,
            mt5.ORDER_FILLING_FOK,
            mt5.ORDER_FILLING_IOC,
        ]

        result = None
        for mode in filling_modes_to_try:
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": symbol,
                "volume": final_lot,
                "type": type_m,
                "price": price,
                "sl": sl,
                "tp": tp,
                "deviation": 20,
                "magic": 123456,
                "comment": "AI Bot Trade",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": mode,
            }
            result = mt5.order_send(request)

            if result is None:
                log.error(f"order_send returned None for {symbol} (mode={mode}). "
                          f"Terminal may be disconnected. last_error={mt5.last_error()}")
                continue

            if result.retcode == mt5.TRADE_RETCODE_DONE:
                success_msg = (f"BOT {order_type} ALERT\nSymbol: {symbol}\nLot: {final_lot}\n"
                               f"Price: {price:.5f}\nSL: {sl:.5f}  TP: {tp:.5f}")
                log.info(f"SUCCESS: {order_type} order placed on {symbol} @ {price:.5f} "
                         f"(SL={sl:.5f}, TP={tp:.5f}, lot={final_lot})")
                self.send_telegram_message(success_msg)
                return True

        last_retcode = result.retcode if result is not None else "N/A (None response)"
        last_comment = result.comment if result is not None else "N/A"
        log.error(f"All filling modes failed for {symbol}. retcode={last_retcode} comment={last_comment}")
        return False

    def close_trade(self, position) -> bool:
        """
        Closes an open position. This was missing entirely in the previous version,
        which meant any auto-close logic in main.py would crash with AttributeError
        the first time it tried to exit a trade.
        """
        symbol = position.symbol
        volume = position.volume

        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            log.error(f"Cannot fetch tick for '{symbol}' while closing position #{position.ticket}.")
            return False

        # Closing a BUY means selling, and vice versa.
        if position.type == mt5.ORDER_TYPE_BUY:
            close_type = mt5.ORDER_TYPE_SELL
            price = tick.bid
        else:
            close_type = mt5.ORDER_TYPE_BUY
            price = tick.ask

        filling_modes_to_try = [
            self.get_filling_mode(symbol),
            mt5.ORDER_FILLING_RETURN,
            mt5.ORDER_FILLING_FOK,
            mt5.ORDER_FILLING_IOC,
        ]

        result = None
        for mode in filling_modes_to_try:
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": symbol,
                "volume": volume,
                "type": close_type,
                "position": position.ticket,
                "price": price,
                "deviation": 20,
                "magic": 123456,
                "comment": "AI Bot Close",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": mode,
            }
            result = mt5.order_send(request)

            if result is None:
                log.error(f"close_trade: order_send returned None for {symbol} "
                          f"(mode={mode}). last_error={mt5.last_error()}")
                continue

            if result.retcode == mt5.TRADE_RETCODE_DONE:
                msg = f"BOT CLOSE ALERT\nSymbol: {symbol}\nLot: {volume}\nPrice: {price:.5f}\nProfit: ${position.profit:.2f}"
                log.info(f"SUCCESS: closed position #{position.ticket} on {symbol} "
                         f"@ {price:.5f} (profit=${position.profit:.2f})")
                self.send_telegram_message(msg)
                return True

        last_retcode = result.retcode if result is not None else "N/A (None response)"
        log.error(f"Failed to close position #{position.ticket} on {symbol}. retcode={last_retcode}")
        return False

    def modify_sl(self, position, new_sl: float) -> bool:
        """
        Modify the stop loss of an open position (used for breakeven and trailing stop).
        Keeps the existing TP unchanged.
        """
        symbol = position.symbol
        symbol_info = mt5.symbol_info(symbol)
        if symbol_info is None:
            log.error(f"modify_sl: cannot fetch symbol info for {symbol}.")
            return False
        new_sl = round(float(new_sl), symbol_info.digits)

        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": symbol,
            "position": position.ticket,
            "sl": new_sl,
            "tp": position.tp,
        }

        result = mt5.order_send(request)

        if result is None:
            log.error(f"modify_sl: order_send returned None for {symbol} "
                      f"position #{position.ticket}. last_error={mt5.last_error()}")
            return False

        if result.retcode == mt5.TRADE_RETCODE_DONE:
            log.info(f"SL modified on {symbol} #{position.ticket}: new SL={new_sl:.5f}")
            return True

        log.warning(f"modify_sl failed for {symbol} #{position.ticket}. "
                    f"retcode={result.retcode} comment={result.comment}")
        return False
