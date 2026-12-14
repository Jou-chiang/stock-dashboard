from datetime import date, datetime, timedelta
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import market_dates as m


class Market(unittest.TestCase):
    def setUp(self):
        self.close = datetime(2026, 12, 11, 13, 30, tzinfo=m.TZ)
        self.day = self.close.date()
        self.ns = int(self.close.timestamp()) * 10**9
        self.args = dict(snapshot_ns=self.ns + 10**9, trade_ns=self.ns,
                         calendar={self.day: "open"}, official_day=self.day)

    def check(self, **kw):
        return m.verify("TWSE", self.close + timedelta(hours=1), **(self.args | kw))

    def test_timestamp(self):
        for unit, divisor in (("ns", 1), ("us", 1000), ("ms", 10**6), ("s", 10**9)):
            self.assertEqual(m.timestamp(self.ns // divisor, unit), self.close)
        with self.assertRaises(ValueError):
            m.timestamp(self.ns, "ms")

    def test_normal(self):
        result = self.check()
        self.assertEqual(result["freshness"], "confirmed_close")
        self.assertNotEqual(result["snapshot_time"], result["last_trade"])

    def test_holiday_typhoon(self):
        for status in ("holiday", "typhoon"):
            self.args["calendar"][self.day + timedelta(days=1)] = status
            result = m.verify("TPEx", self.close + timedelta(days=1), **self.args)
            self.assertEqual(result["trading_date"], "2026-12-11")
            self.assertEqual(result["freshness"], "confirmed_close")
            with self.assertRaises(ValueError):
                self.check(calendar={self.day: status})

    def test_suspension_delay_missing_trade(self):
        for change in (dict(suspended=True), dict(delayed=True), dict(trade_ns=None), dict(calendar={})):
            self.assertIsNone(self.check(**change)["trading_date"])

    def test_midnight(self):
        result = m.verify("TPEx", self.close + timedelta(hours=11), **self.args)
        self.assertEqual(result["freshness"], "unknown")
        self.assertEqual(result["trading_date"], self.day.isoformat())

    def test_order(self):
        with self.assertRaises(ValueError):
            self.check(snapshot_ns=self.ns-1)

    def test_probe_denied(self):
        with patch.object(m, "urlopen", side_effect=HTTPError("", 403, "", {}, None)):
            self.assertEqual(m.probe("TWSE"), "unknown:HTTP_403")
