import unittest
from datetime import date, timedelta

from skills.openreset.scripts.activity import assess


class ActivityTests(unittest.TestCase):
    def test_exactly_six_months_and_ninety_days(self):
        last = date(2026, 9, 30)
        self.assertEqual(assess(date(2026, 3, 30), last, last + timedelta(days=90)),
                         "符合日期条件")

    def test_one_day_short(self):
        last = date(2026, 10, 1)
        self.assertEqual(assess(date(2026, 4, 2), last, last), "维护跨度不足")

    def test_stale(self):
        last = date(2026, 9, 30)
        self.assertEqual(assess(date(2020, 1, 1), last, last + timedelta(days=91)),
                         "近期无有效人工维护")

    def test_overrides(self):
        interval = (date(2026, 1, 1), date(2026, 4, 1), date(2026, 5, 1))
        self.assertEqual(assess(*interval, months=3, days=30), "符合日期条件")
        self.assertEqual(assess(*interval, months=3, days=29), "近期无有效人工维护")

    def test_month_end(self):
        for year, day in [(2024, 29), (2025, 28)]:
            last = date(year, 2, day)
            self.assertEqual(assess(date(year - 1, 8, 31), last, last), "符合日期条件")

    def test_invalid_inputs(self):
        a, b = date(2026, 1, 1), date(2026, 9, 1)
        for args in [(b, a, b), (a, b, a), (a, b, b, 0), (a, b, b, 1, -1)]:
            with self.assertRaises(ValueError):
                assess(*args)
