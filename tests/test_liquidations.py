import sqlite3
import unittest

from perpmarket.depth_history import summarize_depth
from perpmarket.liquidations import LiquidationFeed, parse_order
from perpmarket.market_view import watch_signal


def order(side, *, ms=990000, status="FILLED", market=1):
    return {"e": "forceOrder", "st": market, "o": {
        "s": "BTCUSDT", "S": side, "X": status, "T": ms,
        "z": "2", "ap": "45000",
    }}


class MarketEventsTests(unittest.TestCase):
    def test_only_observed_usdt_fills_count_and_coverage_does_not_fill_gaps(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        stream = LiquidationFeed(db)
        stream.confirm_span("a", 700, 800)
        stream.confirm_span("b", 790, 850)
        stream.confirm_span("c", 900, 1000)
        stream.observe(order("SELL"), 1000)
        stream.observe(order("SELL"), 1000)
        stream.observe(order("BUY"), 1000)
        stream.observe(order("BUY", ms=992000, status="PARTIALLY_FILLED"), 1000)
        stream.observe(order("BUY", ms=993000, market=2), 1000)
        stream.refresh(1000)
        value = stream.windows["BTC", "5m"]
        self.assertEqual((value.long_usdt, value.short_usdt, value.count), (90000, 90000, 2))
        self.assertEqual(value.covered, 250)
        self.assertEqual(watch_signal(None, None, None, value), (5, "清算集中"))
        self.assertIsNone(parse_order(order("BUY", market=2)))
        db.execute("delete from binance_forced_coverage")
        stream.refresh_after = 0
        stream.refresh(1000)
        self.assertEqual(watch_signal(None, None, None, stream.windows["BTC", "5m"]), (0, ""))

    def test_depth_ignores_capped_and_stale_books(self):
        now = 1000
        books = [(ts, 1, 100, 100, False, False) for ts in range(940, 990, 5)]
        books += [(ts, 1, 55, 65, False, False) for ts in (990, 995, 1000)]
        values = summarize_depth(books, now)
        self.assertAlmostEqual(values["total_change"], -40)
        self.assertTrue(values["sustained_contraction"])
        self.assertIn("imbalance_1m", values)
        self.assertNotIn("imbalance_5m", values)
        self.assertEqual(summarize_depth(books, now + 30), {})
        self.assertEqual(summarize_depth([(t, s, b, a, True, False) for t,s,b,a,_,_ in books], now), {})
        self.assertEqual(watch_signal(None, None, None, depth_contraction=True), (4, "深度收缩"))
