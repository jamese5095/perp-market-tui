import math
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from perpmarket.volatility import (DAY, HOUR, MINUTE, Volatility, dvol, interpolate,
                                   option_curve, realized)


class VolatilityTests(unittest.IsolatedAsyncioTestCase):
    def test_constant_maturity_and_delta(self):
        now = 100*DAY
        specs, quotes = [], []
        for days in (4, 10, 25, 35, 70, 100):
            for kind in ("call", "put"):
                for strike in range(20, 211, 5):
                    name = f"{days}-{strike}-{kind}"
                    specs.append(dict(instrument_name=name, expiration_timestamp=now+days*DAY,
                                      is_active=True, strike=strike, option_type=kind))
                    quotes.append(dict(instrument_name=name, creation_timestamp=now,
                                       mark_iv=60 if kind=="put" else 50, underlying_price=100))
        curve, stamp = option_curve(specs, quotes, now)
        self.assertEqual(stamp, now)
        for row in curve.values():
            self.assertAlmostEqual(row["skew_pp"],10)
            self.assertAlmostEqual(row["atm_pct"],55)
        self.assertIsNone(option_curve(specs,quotes,now+DAY)[1])
        self.assertIsNone(interpolate({8:50,10:60},7))
        self.assertAlmostEqual(interpolate({5:50,9:60},7,variance=True),
                               math.sqrt((5*50**2+9*60**2)/14))

    def test_rv_requires_contiguous_closes(self):
        closes = {i*HOUR:100 for i in range(169)}
        self.assertEqual(realized(closes,7*DAY,7),0)
        del closes[HOUR]
        self.assertIsNone(realized(closes,7*DAY,7))

    def test_staleness_and_coverage(self):
        v = Volatility()
        now = 100*DAY
        v.minutes[now] = 65
        v.hourly = {now-i*HOUR:60 for i in range(2159)}
        v.hourly[now] = 64
        data = v.snapshot(now)
        self.assertEqual(data["change_24h_pp"],4)
        self.assertEqual(data["percentile_90d"],100)
        self.assertAlmostEqual(data["move_pct"]["1d"],65/math.sqrt(365),places=3)
        self.assertIsNone(v.snapshot(now+4*MINUTE)["dvol_pct"])
        v.hourly.clear()
        self.assertIsNone(v.snapshot(now)["percentile_90d"])

    async def test_pagination_and_end_alignment(self):
        def page(start, n):
            return [[i*HOUR,0,0,0,i+30] for i in range(start,start+n)]
        with patch("perpmarket.volatility.get", side_effect=[
            {"result":{"data":page(2,3),"continuation":HOUR}},
            {"result":{"data":page(0,2),"continuation":None}},
        ]):
            rows = await dvol(None,HOUR,HOUR,4*HOUR)
            self.assertEqual(rows,{(i+1)*HOUR:30+i for i in range(4)})

    async def test_database_reopen_and_source_failure(self):
        with closing(sqlite3.connect(":memory:")) as db, patch("time.time",return_value=100*86400):
            v = Volatility(db)
            with patch("perpmarket.volatility.dvol", return_value={100*DAY:65}), \
                 patch("perpmarket.volatility.chain", side_effect=TimeoutError), \
                 patch("perpmarket.volatility.rv_history", side_effect=TimeoutError):
                await v.refresh(None)
            self.assertEqual(Volatility(db).minutes[100*DAY],65)
            self.assertEqual(db.execute("select count(*) from btc_vol_snapshots").fetchone()[0],1)
            self.assertEqual(v.snapshot(100*DAY)["curve"],{})
