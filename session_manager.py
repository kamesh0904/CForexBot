from datetime import datetime
from zoneinfo import ZoneInfo
import config

class SessionManager:
    """
    Determines whether each major Forex trading session is currently open.
    Automatically handles daylight saving time.
    """

    def __init__(self):
        pass

    def is_london_open(self):
        london = datetime.now(ZoneInfo("Europe/London"))
        return 8 <= london.hour < 17

    def is_newyork_open(self):
        newyork = datetime.now(ZoneInfo("America/New_York"))
        return 8 <= newyork.hour < 17

    def is_tokyo_open(self):
        tokyo = datetime.now(ZoneInfo("Asia/Tokyo"))
        return 8 <= tokyo.hour < 17

    def is_sydney_open(self):
        sydney = datetime.now(ZoneInfo("Australia/Sydney"))
        return 8 <= sydney.hour < 17

    def is_overlap(self):
        return self.is_london_open() and self.is_newyork_open()

    def current_sessions(self):
        sessions = []

        if self.is_sydney_open():
            sessions.append("Sydney")

        if self.is_tokyo_open():
            sessions.append("Tokyo")

        if self.is_london_open():
            sessions.append("London")

        if self.is_newyork_open():
            sessions.append("New York")

        if self.is_overlap():
            sessions.append("London-New York Overlap")

        return sessions

    def is_forex_market_open(self):
        """
        Forex market is usually closed from Friday 5 PM New York time
        until Sunday 5 PM New York time.
        """
        newyork = datetime.now(ZoneInfo("America/New_York"))

        # Monday = 0, Tuesday = 1, ..., Sunday = 6
        weekday = newyork.weekday()
        hour = newyork.hour

        # Saturday = closed
        if weekday == 5:
            return False

        # Sunday before 5 PM New York = closed
        if weekday == 6 and hour < 17:
            return False

        # Friday after 5 PM New York = closed
        if weekday == 4 and hour >= 17:
            return False

        return True 
       
    def is_session_allowed(self):
        """
        Checks if the current active session is allowed by config.py.
        """
        if not config.ENABLE_SESSION_FILTER:
            return True, "Session filter disabled"

        current = self.current_sessions()

        if config.ONLY_OVERLAP:
            if "London-New York Overlap" in current:
                return True, "London-New York overlap allowed"
            return False, "Only overlap allowed, but overlap is not active"

        if "Sydney" in current and config.ALLOW_SYDNEY:
            return True, "Sydney allowed"

        if "Tokyo" in current and config.ALLOW_TOKYO:
            return True, "Tokyo allowed"

        if "London" in current and config.ALLOW_LONDON:
            return True, "London allowed"

        if "New York" in current and config.ALLOW_NEWYORK:
            return True, "New York allowed"

        return False, f"No allowed session active. Current sessions: {', '.join(current) if current else 'None'}"
        