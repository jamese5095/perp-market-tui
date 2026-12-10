import unittest

from perpmarket.news import Article, NewsResult, combine_news, group_stories


class NewsDeduplication(unittest.TestCase):
    def test_reworded_headlines_merge_and_keep_originals(self):
        a = Article(
            "数据：比特币上周交易平台净流入达3.75万枚，创近两年新高",
            "律动", "https://example.com/story", 8000,
        )
        b = Article(
            "分析师：比特币上周交易所净流入达3.75万枚，创近两年新高",
            "PANews", "https://example.org/story", 7900,
        )
        stories = group_stories([("BTC", a), ("BTC", b)])
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0].reports, (a, b))

    def test_revision_changed_amount_and_different_query_links_stay_separate(self):
        template = "比特币上周交易所净流入达{}万枚，创近两年新高"
        stories = group_stories([
            ("BTC", Article(template.format("3.75"), "律动", "https://example.com/?id=1", 8000)),
            ("BTC", Article(template.format("3.58"), "PANews", "https://example.com/?id=2", 7900)),
            ("BTC", Article("修正：" + template.format("3.75"), "PANews", "https://example.org/3", 8100)),
        ])
        self.assertEqual(len(stories), 3)

    def test_all_watchlist_keeps_asset_tags_after_merging_shared_report(self):
        report = Article(
            "比特币与黄金双双上涨", "PANews",
            "https://example.com/?id=1&utm_source=rss", 8000,
        )
        other = Article(
            report.title, report.source, "https://example.com/?id=1", 8000,
        )
        result = combine_news({
            "BTC": NewsResult(group_stories([("BTC", report)]), []),
            "XAU": NewsResult(group_stories([("XAU", other)]), []),
        })
        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].assets, ("BTC", "XAU"))
        self.assertEqual(len(result.items[0].reports), 1)


class WatchlistNews(unittest.IsolatedAsyncioTestCase):
    async def test_uni_uses_shared_media_and_matches_ticker_next_to_chinese(self):
        import asyncio
        import sqlite3
        import time
        from unittest.mock import patch

        from perpmarket.data import WATCHLIST
        from perpmarket.news import NewsService

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        now = time.time()
        with patch("perpmarket.news.read_blockbeats_key", return_value="test"), patch(
            "perpmarket.news.rss",
            return_value=[Article("UNI代币新提案", "PANews", "https://example.com/uni", now)],
        ) as pan, patch(
            "perpmarket.news.blockbeats",
            return_value=[Article("Uniswap发布治理提案", "律动", "https://example.org/uni", now)],
        ) as block, patch(
            "perpmarket.news.equation_news",
            return_value=[Article("UNI通过治理投票", "方程式", "https://example.net/uni", now)],
        ) as eqn:
            service = NewsService(db)
            results = await asyncio.gather(*(service.load(None, c) for c in WATCHLIST))
        uni = dict(zip(WATCHLIST, results))["UNI"]
        self.assertEqual({story.source for story in uni.items}, {"PANews", "律动", "方程式"})
        self.assertTrue(all(not result.items for coin, result in zip(WATCHLIST, results) if coin != "UNI"))
        self.assertEqual((pan.await_count, block.await_count, eqn.await_count), (1, 1, 2))
