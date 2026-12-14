import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from perpmarket import mcp_server as api
except ModuleNotFoundError as error:
    if error.name != "mcp":
        raise
    raise unittest.SkipTest("install .[mcp] for protocol tests") from error

from perpmarket.comparison import Comparison, FuturesSnapshot
from perpmarket.liquidations import LiquidationFeed
from perpmarket.structure import STEP, Bar


class ResearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_tools(self):
        tools = await api.server.list_tools()
        self.assertEqual(len(tools), 7)
        self.assertIn("get_volatility", {t.name for t in tools})
        with self.assertRaises(ValueError):
            await api.get_volatility("ETH")
        self.assertTrue(all(t.annotations.readOnlyHint and t.outputSchema for t in tools))
        self.assertEqual(api.symbol("btcusdt"), "BTC")
        with self.assertRaises(ValueError):
            await api.get_market_snapshot("../../.env")

    async def test_coverage(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"history.db"
            with patch.object(api, "database_path", return_value=path):
                self.assertEqual((await api.get_liquidations())["status"], "unavailable")
                self.assertFalse(path.exists())
                db = sqlite3.connect(path)
                feed = LiquidationFeed(db)
                feed.confirm_span("a", 900, 990)
                feed.confirm_span("b", 950, 1000)
                db.execute("insert into binance_forced_orders values('1','BTC',920,'short',42)")
                db.commit()
                db.close()
                with patch("time.time", return_value=1000):
                    r = await api.get_liquidations()
                self.assertEqual(r["status"], "partial")
                w = r["data"]["5m"]
                self.assertEqual(w["current"]["covered_seconds"], 100)
                self.assertEqual(w["current"]["short_usdt"], 42)
                self.assertIsNone(w["previous"]["long_usdt"])

    async def test_alignment_and_gaps(self):
        end = 3000*STEP
        bars = {t: Bar(t,100,102,99,101,10,7) for t in (end-STEP, end-2*STEP)}
        comp = Comparison(end, perp=bars, oi={end-STEP:110, end-2*STEP:100})
        with patch.object(api, "read", return_value=({"structure":comp}, [])), \
             patch("time.time", return_value=end/1000):
            r = await api.get_order_flow()
            self.assertEqual(r["as_of_ms"], end-STEP)
            self.assertEqual(r["data"]["5m"]["perp"]["cvd_change"], 4)
            self.assertIsNone(r["data"]["1h"]["perp"])
            self.assertIsNone(r["data"]["5m"]["spot"])
            self.assertAlmostEqual((await api.get_market_changes())["data"]["5m"]["oi_pct"], 10)

    async def test_truncated_and_stale(self):
        live = FuturesSnapshot(book=(100,1,2,3,True,False), near_book=(100,1,1,2,False,False))
        with patch.object(api, "read", return_value=({"live":live}, [])):
            with patch("time.time", return_value=101):
                self.assertEqual((await api.get_orderbook())["status"], "partial")
            self.assertEqual((await api.get_orderbook())["status"], "unavailable")
