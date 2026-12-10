import unittest
from perpmarket.structure import STEP, DAY, Bar, History


class ClosedWindows(unittest.TestCase):
    def test_spot_gap_does_not_invalidate_perp_window(self):
        h = History("BTC", 2 * STEP)
        h.perp = {t: Bar(t, 100, 103, 99, 102, 10, 7) for t in (0, STEP)}
        h.spot = {0: h.perp[0]}
        h.oi = {0: 100, 2 * STEP: 105}
        result = h.metrics(h.end, 2)
        self.assertAlmostEqual(result["oi"], 5)
        self.assertEqual(result["delta"], 8)
        self.assertEqual(result["buy"], 70)
        self.assertIsNone(result["spotdelta"])
        self.assertIsNone(result["basis"])

    def test_breakout_dates_and_no_repeat(self):
        h = History("BTC", DAY + 2 * STEP)
        h.days = {0: Bar(0, 100, 110, 80, 100, 50, 20)}
        for t, v in [(DAY - STEP, 100), (DAY, 111), (DAY + STEP, 114)]:
            h.perp[t] = Bar(t, 100, max(v, 101), 95, v, 10, 5)
        self.assertEqual(h.events(), [(DAY, "收盘突破前日高点")])


class HyperliquidBackfill(unittest.IsolatedAsyncioTestCase):
    async def test_flow_requires_exchange_totals_and_missing_oi_stays_missing(self):
        import os
        import tempfile
        from unittest.mock import patch

        from perpmarket.data import database
        from perpmarket.structure import load

        end = 10 * STEP
        bars = [
            (end - 2 * STEP, 100, 103, 99, 102, 10, end - STEP - 1, 2),
            (end - STEP, 102, 105, 99, 104, 10, end - 1, 2),
        ]
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, MARKET_DB=directory + "/test.db"
        ), patch("perpmarket.structure.time.time", return_value=end / 1000), patch(
            "perpmarket.structure.candles", side_effect=(bars, [])
        ), patch(
            "perpmarket.structure.funding_history", return_value=[0.0001]
        ):
            db = database()
            self.addCleanup(db.close)
            db.executemany(
                "insert into hyperliquid_flow values(?,?,?,?,?)",
                [("UNI", end - 2 * STEP, 7, 10, 2), ("UNI", end - STEP, 7, 10, 1)],
            )
            view = await load(None, "UNI", db)
            self.assertEqual(view.metrics(end - STEP, 1)["delta"], 4)
            self.assertIsNone(view.metrics(end, 1)["delta"])
            self.assertIsNone(view.metrics(end, 2)["oi"])
            self.assertAlmostEqual(view.metrics(end, 2)["px"], 4)
