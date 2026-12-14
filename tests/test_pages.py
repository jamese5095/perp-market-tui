import os
import tempfile
import unittest
from contextlib import closing
from unittest.mock import AsyncMock, patch

from textual.widgets import Input
from perpmarket.data import database
from perpmarket.pages import EventsPage, ReviewPage, Timeline
from perpmarket.news import NewsResult, Article, group_stories
from perpmarket.ui import Terminal, AssetScreen, WatchlistScreen
from perpmarket.research_ui import Journal
from perpmarket.chart import CandleScreen


class MainPagesTest(unittest.IsolatedAsyncioTestCase):
    async def test_switching_and_overlays(self):
        workers = ("backfill watch_news watch_book watch_comparison watch_futures_live "
                   "watch_binance_quotes watch_binance_ranges watch_range_days watch_liquidations "
                   "watch_volatility watch_calendar").split()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, MARKET_DB=tmp+"/market.db"),
            closing(database()) as db,
            patch.object(Terminal, "start_feed", AsyncMock()),
            patch.multiple(Terminal, **dict.fromkeys(workers,lambda self:None)),
            patch.object(CandleScreen,"fetch",lambda self:None),
            patch.object(AssetScreen,"fetch_trend",lambda *args:None),
            patch("perpmarket.pages.btc_context",return_value="美联储日程"),
        ):
            app = Terminal(db,"BTC","5m")
            app.news_results["BTC"] = NewsResult(group_stories([
                ("BTC",Article("BTC 测试行情","律动","https://example.com/one",100)),
                ("BTC",Article("BTC 机构减持","PANews","https://example.com/two",200))]),[])
            async with app.run_test(size=(145,42)) as pilot:
                await pilot.press("2","tab")
                self.assertTrue(app.screen.query_one("#home").has_class("show-info"))
                await pilot.press("tab","right","right")
                self.assertEqual(app.screen.view,2)
                self.assertIn("AI分析 · 波动与预期", str(app.screen.query_one("#analysis-title").content))
                await pilot.press("3","down")
                self.assertIsInstance(app.screen, EventsPage)
                self.assertEqual(app.screen.selected,1)
                await pilot.press("k")
                self.assertIsInstance(app.screen,CandleScreen)
                await pilot.press("escape")
                self.assertEqual(app.screen.selected,1)
                await pilot.press("b")
                self.assertTrue(app.screen.query_one("#macro").display)
                await pilot.press("n")
                self.assertFalse(app.screen.query_one("#macro").display)
                await pilot.click("#filter-HYPE")
                self.assertEqual(app.coin,"HYPE")
                self.assertFalse(app.screen.query_one(Timeline).entries)
                await pilot.press("4","j")
                self.assertIsInstance(app.screen,Journal)
                field = app.screen.query_one("#thesis", Input)
                field.focus()
                await pilot.press("1","2","3","4")
                self.assertEqual(field.value,"1234")
                await pilot.press("escape")
                self.assertIsInstance(app.screen,ReviewPage)
                await pilot.press("2")
                self.assertEqual(app.screen.view,0)
                await pilot.resize_terminal(180,45)
                await pilot.pause()
                self.assertAlmostEqual(app.screen.query_one("#asset-left").size.width/180,.65,delta=.02)
                await pilot.press("a","2","up","3")
                self.assertEqual(app.screen.coin,"BTC")
                await pilot.press("1")
                self.assertIsInstance(app.screen,WatchlistScreen)
                self.assertEqual(len(app.screen_stack),1)
