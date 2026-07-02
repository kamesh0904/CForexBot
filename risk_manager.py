# risk_manager.py - Daily loss limit and max drawdown circuit breakers
#                   with auto-recovery instead of permanent halt.
#
# Tracks day-start equity and peak equity, and tells the main loop when to
# pause new entries. Max drawdown now triggers a timed halt (configurable)
# instead of requiring a manual restart, and resumes with reduced lot size
# for a recovery period.

from datetime import datetime, timedelta
import config
from logger_setup import get_logger

log = get_logger()


class RiskManager:
    def __init__(self, daily_loss_limit: float, max_drawdown: float):
        self.daily_loss_limit = daily_loss_limit
        self.max_drawdown = max_drawdown

        self.day_start_equity = None
        self.current_day = None
        self.peak_equity = None

        self.trading_halted_today = False

        # Auto-recovery state
        self.drawdown_halt_until = None   # datetime when halt expires
        self.recovery_until = None        # datetime when recovery period ends
        self._drawdown_halt_logged = False

    def update(self, equity: float, current_date) -> None:
        """Call once per loop iteration with the latest equity and today's date."""
        if self.current_day != current_date:
            self.current_day = current_date
            self.day_start_equity = equity
            self.trading_halted_today = False
            log.info(f"New trading day. Day-start equity set to ${equity:.2f}")

        if self.peak_equity is None or equity > self.peak_equity:
            self.peak_equity = equity

    def is_drawdown_halted(self) -> bool:
        """Check if the bot is currently in a drawdown halt period."""
        if self.drawdown_halt_until is None:
            return False
        if datetime.now() >= self.drawdown_halt_until:
            # Halt expired - enter recovery period
            if self.recovery_until is None:
                self.recovery_until = datetime.now() + timedelta(days=config.DRAWDOWN_RECOVERY_DAYS)
                self.peak_equity = None
                log.info(
                    f"Drawdown halt expired. Entering recovery mode until "
                    f"{self.recovery_until.strftime('%Y-%m-%d %H:%M')} "
                    f"(lot multiplier: {config.DRAWDOWN_RECOVERY_LOT_MULT}x)."
                )
            self.drawdown_halt_until = None
            self._drawdown_halt_logged = False
            return False
        return True

    def is_in_recovery(self) -> bool:
        """Check if the bot is in the reduced-size recovery period after a drawdown halt."""
        if self.recovery_until is None:
            return False
        if datetime.now() >= self.recovery_until:
            self.recovery_until = None
            log.info("Recovery period ended. Returning to normal lot sizing.")
            return False
        return True

    def get_lot_multiplier(self) -> float:
        """
        Returns the lot size multiplier. Normally 1.0, but reduced during
        the recovery period after a max drawdown halt.
        """
        if self.is_in_recovery():
            return config.DRAWDOWN_RECOVERY_LOT_MULT
        return 1.0

    def check_limits(self, equity: float) -> bool:
        """
        Returns True if new trades are currently allowed.
        Logs (once per breach) when a limit trips.
        """
        # Check timed drawdown halt
        if self.is_drawdown_halted():
            return False

        if self.day_start_equity:
            daily_drawdown = (self.day_start_equity - equity) / self.day_start_equity
            if daily_drawdown >= self.daily_loss_limit and not self.trading_halted_today:
                self.trading_halted_today = True
                log.warning(f"DAILY LOSS LIMIT HIT: -{daily_drawdown*100:.2f}% "
                            f"(limit {self.daily_loss_limit*100:.0f}%). Pausing new entries until tomorrow.")

        if self.peak_equity and not self.is_in_recovery():
            total_drawdown = (self.peak_equity - equity) / self.peak_equity
            if total_drawdown >= self.max_drawdown and not self._drawdown_halt_logged:
                self.drawdown_halt_until = datetime.now() + timedelta(hours=config.DRAWDOWN_HALT_HOURS)
                self._drawdown_halt_logged = True
                log.error(
                    f"MAX DRAWDOWN HIT: -{total_drawdown*100:.2f}% from peak "
                    f"(limit {self.max_drawdown*100:.0f}%). "
                    f"Halting new trades for {config.DRAWDOWN_HALT_HOURS} hours "
                    f"(until {self.drawdown_halt_until.strftime('%Y-%m-%d %H:%M')}). "
                    f"Will resume with {config.DRAWDOWN_RECOVERY_LOT_MULT}x lot size "
                    f"for {config.DRAWDOWN_RECOVERY_DAYS} days."
                )
                return False

        return not (self.trading_halted_today or self.is_drawdown_halted())
