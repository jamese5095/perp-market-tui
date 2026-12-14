import json
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from perpmarket.skew import DAY, HOUR, MINUTE, SkewHistory
from perpmarket.volatility import Volatility, issues
from perpmarket.volatility_ui import skew_panel


class SkewTests(unittest.TestCase):
    def test_signed_changes_and_asof(self):
        now = 100*DAY+15*MINUTE
        history = SkewHistory()
        for t, value in [(now-DAY-5*MINUTE, -2), (now-DAY+1, 25),
                         (now-7*DAY-5*MINUTE-1, 10)]:
            history.add(t, value, now)
        data = history.stats(now, 1, now)
        self.assertEqual(data["change_24h_pp"],3)
        self.assertIsNone(data["change_7d_pp"])
        history.add(now-7*DAY, 4, now)
        self.assertEqual(history.stats(now,1,now)["change_7d_pp"],-3)
        self.assertIsNone(history.stats(now,None,None)["change_24h_pp"])

    def test_percentile_requires_95_percent_and_excludes_current_hour(self):
        now = 100*DAY + 10*MINUTE
        history = SkewHistory()
        for i in range(2051):
            history.add(now-10*MINUTE-i*HOUR-1, i, now)
        history.add(now, 10000, now)
        self.assertIsNone(history.stats(now,1025,now)["percentile_90d"])
        history.add(now-2052*HOUR, 2051, now)
        data = history.stats(now,1025,now)
        self.assertEqual(data["hours_90d"],2052)
        self.assertEqual(data["percentile_90d"],50)
        self.assertEqual(data["hours_7d"],168)

    def test_reload_existing_snapshots_and_gaps(self):
        now = 100*DAY
        with closing(sqlite3.connect(":memory:")) as db, patch("time.time",return_value=now/1000):
            Volatility(db)
            for delta, val in [(5, 3), (2, 0), (130, -4), (3, 9)]:
                stamp = now-delta*MINUTE
                db.execute("insert into btc_vol_snapshots values(?,?)", (stamp,json.dumps(
                    {"options_ms":stamp,"curve":{"30d":{"skew_pp":val}}})))
            feed = Volatility(db)
            self.assertEqual(feed.skew.points(now)[-3:], [-4,None,0])
            feed.curve = {"30d":{"skew_pp":2}}
            feed.quote_time = now
            data = feed.snapshot(now)
            self.assertEqual(data["skew_30d"]["current_pp"],2)
            self.assertTrue(any("Skew" in s for s in issues(data)))
            self.assertIsNone(feed.snapshot(now+4*MINUTE)["skew_30d"]["current_pp"])
            for width in (65, 118, 220):
                panel = skew_panel(feed,data,width)
                self.assertIn("30D Skew",panel[-1].plain)
