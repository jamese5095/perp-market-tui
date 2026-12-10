import os
import tempfile
import unittest
from unittest.mock import patch

from perpmarket.data import database, save, snapshot
from perpmarket.feed import Feed


class MarketWindows(unittest.TestCase):
    def test_disconnect_and_replay(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"MARKET_DB": directory + "/db"}
        ):
            db = database()
            self.addCleanup(db.close)
            states = {v: Feed() for v in ("Binance", "Hyperliquid")}
            for s in states.values():
                s.reset()
                s.started = 99
                s.trade(1, 100, 1, True)
                s.mark = s.oi = 100
                s.price_ts = s.oi_ts = 100
            save(db, "BTC", states, 100)
            for s in states.values():
                s.trade(2, 159, 3, True)
                s.trade(2, 159, 3, True)
                s.trade(3, 160, 1, False)
                s.mark = 105
                s.price_ts = 160
            save(db, "BTC", states, 160)
            view = snapshot(db, "BTC", "1m", 160, ("Binance",))
            for v in view["venues"].values():
                self.assertTrue(v["complete"])
                self.assertEqual(v["net_volume"], 2)
                self.assertEqual(v["buy_share_pct"], 75)
                self.assertAlmostEqual(v["price_change_pct"], 5)
                self.assertIsNone(v["oi_change_pct"])
            states["Binance"].reset()
            states["Binance"].started = 161
            states["Binance"].trade(4, 161, 1, True)
            save(db, "BTC", states, 161)
            after = snapshot(db, "BTC", "1m", 161, ("Binance",))["venues"]
            self.assertFalse(after["Binance"]["complete"])
            self.assertIsNone(after["Binance"]["buy_share_pct"])
            self.assertEqual(set(after), {"Binance"})
            self.assertEqual(view, snapshot(db, "BTC", "1m", 160, ("Binance",)))
            self.assertFalse(
                snapshot(db, "BTC", "1m", 170, ("Binance",))["venues"]["Binance"][
                    "complete"
                ]
            )
