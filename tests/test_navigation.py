import os
import tempfile
import time
import unittest
from contextlib import closing
from io import StringIO
from unittest.mock import patch

from rich.console import Console
from textual.containers import VerticalScroll

from perpmarket.chart import CandleScreen
from perpmarket.pages import EventsPage, ReviewPage, Reading
from perpmarket.comparison import Comparison, FuturesSnapshot
from perpmarket.data import database
from perpmarket.news import Article, NewsResult, group_stories
from perpmarket.news_ui import NewsPanel
from perpmarket.structure import STEP, Bar
from perpmarket.trend import PERIODS, Trend, TrendPlot
from perpmarket.ui import AssetScreen, Terminal, WatchlistScreen, WatchTable


class NavigationTest(unittest.IsolatedAsyncioTestCase):
    async def test_watchlist_asset_and_chart_navigation(self):
        async def no_feed(app, coin):
            pass

        async def trend_data(session, coin, period, end):
            _, step, count = PERIODS[period]
            times = tuple(range(end - (count - 1) * step, end + 1, step))
            values = tuple(range(count))
            return Trend(times, {key: values for key in ("close", "ma20", "ma60", "oi", "perp", "spot", "vwap")},
                         spot=True)

        workers = (
            "backfill", "watch_news", "watch_book", "watch_comparison", "watch_futures_live",
            "watch_binance_quotes", "watch_binance_ranges", "watch_range_days", "watch_liquidations", "watch_volatility", "watch_calendar",
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, MARKET_DB=os.path.join(tmp, "db.sqlite3")),
            closing(database()) as db,
            patch.object(Terminal, "start_feed", no_feed),
            patch.multiple(Terminal, **dict.fromkeys(workers, lambda self: None)),
            patch.object(CandleScreen, "fetch", lambda self: None),
            patch("perpmarket.ui.load_trend", new=trend_data),

        ):
            app = Terminal(db, "BTC", "5m")
            now = time.time()
            news = Article("HYPE 测试新闻", "律动", "https://example.com/a", now)
            articles = [news] + [
                Article(f"HYPE 新闻 {i}：" + "长标题测试" * 12, "律动", f"https://example.com/{i}", now - i)
                for i in range(1, 35)
            ]
            app.news_results["HYPE"] = NewsResult(group_stories(("HYPE", article) for article in articles), [])
            app.watchlist_quotes["HYPE"] = dict(
                time=int(now * 1000), closeTime=int(now * 1000),
                markPrice=62.875, priceChangePercent=-1.25, quoteVolume=3_500_000,
            )
            end = int(now * 1000) // STEP * STEP
            bar = Bar(end - STEP, 62, 63, 61, 62.8, 100, 55)
            app.comparisons["HYPE"] = Comparison(end, perp={bar.t: bar}, oi={end: 12_000})
            app.futures_live["HYPE"] = FuturesSnapshot(
                book=(now, 0.4, 750_000, 125_000, False, False),
                quote=(now, 62.8, 62.75, 0.001, end + 12 * STEP),
            )
            async with app.run_test(size=(240, 50)) as pilot:
                self.assertIsInstance(app.screen, WatchlistScreen)
                self.assertFalse(app.screen.query("#board"))
                await pilot.press("down")
                overview = app.screen.query_one(WatchTable).content
                await pilot.press("enter")
                self.assertIsInstance(app.screen, AssetScreen)
                await pilot.pause()
                self.assertEqual(app.screen.query_one("#side-news", NewsPanel).entries[0].headline, news)
                news_panel = app.screen.query_one("#side-news", NewsPanel)
                self.assertEqual(len(news_panel.entries), len(articles))
                self.assertEqual(news_panel.expanded_blocks[0][0].plain, news.title)
                self.assertIn(news.source, news_panel.expanded_blocks[0][-1].plain)
                self.assertEqual(len(news_panel.expanded_blocks[1]), 3)
                with patch.object(app, "open_url") as open_url:
                    await pilot.click(news_panel, offset=(3, 1))
                    open_url.assert_called_once_with(news.url)
                left = app.screen.query_one("#home-scroll", VerticalScroll)
                news_scroll = app.screen.query_one("#side-scroll", VerticalScroll)
                self.assertAlmostEqual(left.size.width / (left.size.width + news_scroll.size.width), .68, delta=.025)
                board = app.screen.query_one("#board")
                rendered = StringIO()
                Console(file=rendered, width=board.content_size.width).print(board.content)
                structure_lines = rendered.getvalue().splitlines()
                self.assertTrue(any("指标" in line and all(p in line for p in ("5m", "15m", "1h", "4h", "24h"))
                                    for line in structure_lines))
                self.assertIn("持仓压力",rendered.getvalue())
                self.assertNotIn("永续盘口",rendered.getvalue())
                await pilot.press("right")
                rendered = StringIO()
                Console(file=rendered, width=board.content_size.width).print(board.content)
                structure_lines = rendered.getvalue().splitlines()
                self.assertTrue(any("永续盘口" in line and "实际清算" in line for line in structure_lines))
                self.assertTrue(any("买盘深度" in line and "750.00K" in line for line in structure_lines),
                                rendered.getvalue())
                heading_region = app.screen.query_one("#side-news-header").region
                await pilot.press("shift+pagedown")
                self.assertGreater(news_scroll.scroll_y, 0)
                self.assertEqual(app.screen.query_one("#side-news-header").region, heading_region)
                scroll_position = news_scroll.scroll_y
                app.analysis_results["HYPE",1] = (now, {
                    "judgment": "当前判断", "comparison": "较上次回落", "paragraphs": ["驱动力正在变化。" * 90, "第二段推演"],
                    "watch": ["第一项验证", "第二项验证"], "limitations": "数据覆盖有限",
                }, {}, now - 60, [])
                app.refresh_panel()
                await pilot.pause()
                rendered = StringIO()
                Console(file=rendered, width=180).print(app.screen.query_one("#analysis").content)
                for phrase in ("当前判断", "较上次回落", "第二段推演", "第二项验证", "数据覆盖有限"):
                    self.assertIn(phrase, rendered.getvalue())
                self.assertEqual(news_scroll.scroll_y, scroll_position)
                self.assertGreater(app.screen.query_one("#side-news-header").region.y, heading_region.y)
                self.assertGreaterEqual(news_scroll.size.height, app.screen.size.height * .4)
                fresh = Article("HYPE 刚刚发布的消息", "律动", "https://example.com/new", now + 1)
                app.news_results["HYPE"] = NewsResult(group_stories(
                    ("HYPE", article) for article in [fresh, *articles]), [])
                app.refresh_panel()
                await pilot.pause()
                self.assertGreater(news_scroll.scroll_y, scroll_position)
                self.assertIn("有新消息", app.screen.query_one("#side-news-title").content.plain)
                with patch.object(app, "action_refresh_news") as refresh:
                    await pilot.click("#refresh-news")
                    refresh.assert_called_once_with()
                await pilot.click("#open-all-news")
                self.assertIsInstance(app.screen, EventsPage)
                await pilot.press("2")
                await pilot.resize_terminal(80, 26)
                await pilot.pause()
                inline_news = app.screen.query_one("#side-news", NewsPanel)
                self.assertEqual(len(inline_news.entries), len(articles) + 1)
                self.assertFalse(inline_news.expanded_blocks)
                outer = app.screen.query_one("#home", VerticalScroll)
                outer.scroll_end(animate=False)
                await pilot.pause()
                self.assertTrue(outer.region.overlaps(inline_news.region))
                await pilot.resize_terminal(240, 50)
                await pilot.pause()
                quote = app.screen.query_one("#asset-quote")
                self.assertLessEqual(quote.region.right, app.screen.query_one("#sidebar").region.x)
                self.assertEqual(quote.region.y - 1, app.screen.query_one("#analysis-header").region.y)
                plot = app.screen.query_one(TrendPlot)
                left.scroll_to_widget(plot, animate=False)
                await pilot.pause()
                await pilot.click("#trend-7d")
                await pilot.pause()
                self.assertEqual(len(plot.data.times), 336)
                await pilot.click("#trend-30d")
                await pilot.pause()
                self.assertEqual(len(plot.data.times), 180)
                self.assertNotIn("MA20", plot.content.plain)
                self.assertNotIn("┄ 现货", plot.content.plain)
                await pilot.click("#trend-ma")
                self.assertIn("现货 CVD", plot.content.plain)
                self.assertIn("MA20", plot.content.plain)
                self.assertIn("现货 CVD", plot.content.plain)
                await pilot.click("#trend-vwap")
                self.assertTrue(plot.vwap)
                left.scroll_to_widget(plot, animate=False)
                await pilot.pause()
                await pilot.hover(plot, offset=(10, 2))
                self.assertIsNotNone(plot.cursor)
                self.assertIn("永续 CVD", plot.content.plain)
                await pilot.click(plot, offset=(10, 2))
                self.assertIsInstance(app.screen, CandleScreen)
                await pilot.press("escape")
                self.assertGreater(quote.size.height, 0)
                detail = {c.header:list(c.cells)[0] for c in quote.content.columns}
                for column in overview.columns[1:]:
                    if column.header != "7日走势":
                        self.assertEqual(detail[column.header],list(column.cells)[2])
                await pilot.click("#open-chart")
                self.assertIsInstance(app.screen, CandleScreen)
                self.assertEqual(app.screen.coin, "HYPE")
                self.assertTrue(app.screen.binance)
                await pilot.press("escape", "d")
                self.assertIsInstance(app.screen, Reading)
                await pilot.press("escape","escape")
                self.assertIsInstance(app.screen, WatchlistScreen)
                self.assertEqual(app.coin, "HYPE")
                await pilot.double_click(WatchTable, offset=(5, 5))
                self.assertIsInstance(app.screen, AssetScreen)
                self.assertEqual(app.coin, "UNI")
                await pilot.resize_terminal(80, 26)
                self.assertTrue(app.screen.query_one("#side-news").display)
                self.assertFalse(app.screen.query_one("#home").has_class("split"))
                await pilot.press("k")
                self.assertIsInstance(app.screen, CandleScreen)
                await pilot.press("escape", "escape", "a")
                self.assertIsInstance(app.screen, EventsPage)
                await pilot.press("escape")
                self.assertIsInstance(app.screen, WatchlistScreen)

                self.assertTrue(app.screen.query(WatchTable))
                app.comparisons["BTC"] = app.comparisons["HYPE"]
                await pilot.press("up", "up", "enter")
                await pilot.click("#view-0")
                app.volatility.minutes[end] = 65.5
                await pilot.pause()
                rendered = StringIO()
                Console(file=rendered, width=140).print(app.screen.query_one("#board").content)
                self.assertIn("波动与预期", rendered.getvalue())
                await pilot.click("#view-2")
                await pilot.pause()
                study = app.screen
                rendered = StringIO()
                Console(file=rendered,width=80).print(study.query_one("#board").content)
                self.assertIn("30D Skew", rendered.getvalue())
                self.assertIn("25Δ",rendered.getvalue())
                self.assertFalse(study.query_one(TrendPlot).display)
                result = dict(judgment="测试分析", comparison="", paragraphs=["行为", "压力", "后续"],
                              watch=["验证"], limitations="", evidence=[])
                with patch("perpmarket.ui.read_api_key", return_value="test"), patch(
                    "perpmarket.ui.analyze", return_value=result
                ) as analyze:
                    await pilot.press("g")
                    await pilot.pause()
                    self.assertIn("BTC_volatility", analyze.call_args.args[4])
                    self.assertIn("偏斜",analyze.call_args.kwargs["instructions"])
                    self.assertIn(("BTC",2), app.analysis_results)
                    await pilot.press("left","right")
                    self.assertEqual(analyze.call_count,1)
                await pilot.press("n")
                self.assertIsInstance(app.screen,EventsPage)
                await pilot.click("#page-4")
                self.assertIsInstance(app.screen,ReviewPage)
                await pilot.press("2")
                self.assertIsInstance(app.screen,AssetScreen)
                self.assertEqual(app.screen.view,2)
                await pilot.press("down")
                self.assertEqual(app.coin,"HYPE")
                self.assertEqual(app.screen.view,0)
                await pilot.press("question_mark")
                self.assertIsInstance(app.screen,Reading)
                await pilot.press("escape","escape")
                self.assertIsInstance(app.screen, WatchlistScreen)
