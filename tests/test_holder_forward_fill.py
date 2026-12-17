"""大戶週比例對到交易日：新值從上一個基準日的下一個交易日起，含本基準日。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from data_sources.tdcc_holders import forward_fill


class ForwardFillTests(unittest.TestCase):
    def test_drop_paints_the_week_ending_on_the_base_date(self) -> None:
        dates = [
            "2026-12-03",
            "2026-12-04",
            "2026-12-07",
            "2026-12-08",
            "2026-12-09",
            "2026-12-10",
            "2026-12-11",
            "2026-12-14",
        ]
        weekly = [
            ("2026-11-27", 85.98),
            ("2026-12-04", 86.23),
            ("2026-12-11", 85.94),
        ]
        rows = {row["date"]: row for row in forward_fill(dates, weekly)}

        self.assertEqual(rows["2026-12-03"]["value"], 86.23)
        self.assertTrue(rows["2026-12-03"]["up"])
        self.assertEqual(rows["2026-12-04"]["value"], 86.23)
        self.assertTrue(rows["2026-12-04"]["up"])
        for day in (
            "2026-12-07",
            "2026-12-08",
            "2026-12-09",
            "2026-12-10",
            "2026-12-11",
        ):
            self.assertEqual(rows[day]["value"], 85.94, day)
            self.assertFalse(rows[day]["up"], day)
        self.assertEqual(rows["2026-12-14"]["value"], 85.94)
        self.assertFalse(rows["2026-12-14"]["up"])

    def test_non_friday_base_date_starts_next_trading_day(self) -> None:
        dates = ["2026-10-08", "2026-10-12", "2026-10-13", "2026-10-16"]
        weekly = [("2026-10-08", 80.0), ("2026-10-16", 81.0)]
        rows = {row["date"]: row for row in forward_fill(dates, weekly)}
        self.assertEqual(rows["2026-10-08"]["value"], 80.0)
        self.assertEqual(rows["2026-10-12"]["value"], 81.0)
        self.assertEqual(rows["2026-10-16"]["value"], 81.0)
        self.assertTrue(rows["2026-10-12"]["up"])


if __name__ == "__main__":
    unittest.main()
