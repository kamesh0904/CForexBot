import csv
import os
from datetime import datetime


JOURNAL_FILE = "trade_journal.csv"


class TradeJournal:
    def __init__(self, filename=JOURNAL_FILE):
        self.filename = filename
        self.columns = [
            "time",
            "event",
            "symbol",
            "mode",
            "side",
            "lot",
            "entry_price",
            "exit_price",
            "sl",
            "tp",
            "sl_pips",
            "tp_pips",
            "profit",
            "mtf_decision",
            "confidence",
            "w1",
            "d1",
            "h4",
            "h1",
            "lower_trend",
            "rsi",
            "reason",
            "ticket",
        ]
        self._ensure_file_exists()

    def _ensure_file_exists(self):
        if not os.path.exists(self.filename):
            with open(self.filename, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=self.columns)
                writer.writeheader()

    def log_event(self, **kwargs):
        row = {column: "" for column in self.columns}
        row["time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        for key, value in kwargs.items():
            if key in row:
                row[key] = value

        with open(self.filename, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=self.columns)
            writer.writerow(row)