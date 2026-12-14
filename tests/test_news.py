import unittest

from perpmarket.news import Article, NewsResult, combine_news, group_stories


class NewsDeduplication(unittest.TestCase):
    def test_purchase_conversion_merges_but_completion_is_a_new_story(self):
        planned = Article(
            "日本上市公司Remixpoint决议追加购买最多5亿日元比特币，约合310万美元",
            "PANews", "https://example.com/plan", 3_000,
        )
        converted = Article(
            "日本比特币财库公司Remixpoint将追加购入最高约310.5万美元比特币",
            "律动", "https://example.org/plan", 2_000,
        )
        done = Article(
            "日本比特币财库公司Remixpoint已完成追加购入310.5万美元比特币",
            "方程式", "https://example.net/done", 4_000,
        )
        stories = group_stories(("BTC", report) for report in (planned, converted, done))
        self.assertEqual([s.reports for s in stories], [(done,), (planned, converted)])
        self.assertEqual([s.is_update for s in stories], [True, False])
        self.assertEqual(stories[1].source_count, 2)

    def test_etf_flow_rounding_merges_even_with_secondary_stats(self):
        reports = (
            Article("昨日美国比特币现货ETF净流入1.771亿美元，以太坊现货ETF净流入610万美元",
                    "律动", "https://example.com/etf", 3_000),
            Article("比特币现货 ETF 昨日总净流入 1.77 亿美元，持续 3 日净流入",
                    "PANews", "https://example.org/etf", 2_000),
            Article("昨日美国比特币现货ETF净流出1.77亿美元", "方程式", "https://example.net/out", 1_000),
            Article("修正：昨日美国比特币现货ETF净流入1.92亿美元",
                    "方程式", "https://example.net/revision", 4_000),
        )
        stories = group_stories(("BTC", report) for report in reports)
        self.assertEqual([s.reports for s in stories], [(reports[3],), reports[:2], (reports[2],)])
        self.assertTrue(stories[0].is_update)

    def test_separate_same_amount_facts_with_different_quantities_or_actors(self):
        reports = (
            Article("Metaplanet追加买入10枚比特币，此前购入15枚", "PANews", "https://example.com/a", 3_000),
            Article("Metaplanet追加买入15枚比特币，此前购入10枚", "律动", "https://example.org/b", 2_000),
            Article("Metaplane追加买入15枚比特币，此前购入10枚", "方程式", "https://example.net/c", 1_000),
        )
        stories = group_stories(("BTC", report) for report in reports)
        self.assertEqual(len(stories), 3)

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
        self.assertEqual((pan.await_count, block.await_count, eqn.await_count), (2, 1, 2))

    async def test_techflow_is_fetched_only_for_nvda_and_merges_with_shared_media(self):
        import sqlite3
        import time
        from unittest.mock import patch

        from perpmarket.news import PAN, TECHFLOW, NewsService

        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        now = time.time()
        shared_title = "NVIDIA发布季度财报，数据中心营收增长"
        shared = Article(shared_title, "PANews", "https://example.com/nvda", now - 60)
        techflow = Article(shared_title, "深潮", "https://example.net/nvda", now)
        other = Article("BTC现货ETF净流入", "深潮", "https://example.net/btc", now)

        async def fetch_rss(session, source, url):
            return {PAN: [shared], TECHFLOW: [techflow, other]}[url]

        service = NewsService(db)
        with patch("perpmarket.news.read_blockbeats_key", return_value=""), patch(
            "perpmarket.news.equation_news", return_value=[],
        ) as eqn, patch("perpmarket.news.rss", side_effect=fetch_rss) as rss:
            btc = await service.load(None, "BTC")
            rss.assert_awaited_once_with(None, "PANews", PAN)
            nvda = await service.load(None, "NVDA")
            self.assertEqual([s.reports for s in nvda.items], [(techflow, shared)])
            self.assertEqual(btc.items, [])
            self.assertEqual(combine_news({"BTC": btc, "NVDA": nvda}).items, nvda.items)
            self.assertEqual([call.args[1] for call in eqn.await_args_list], ["main", "tradfi"])
            await service.load(None, "NVDA", force=True)
            self.assertEqual(sum(call.args[2] == TECHFLOW for call in rss.await_args_list), 2)


class ManualRefreshTest(unittest.IsolatedAsyncioTestCase):
    async def test_force_skips_cache_and_preserves_stale_items_on_failure(self):
        import sqlite3
        import time
        from unittest.mock import AsyncMock, patch

        from perpmarket.news import NewsHTTPError, NewsService, Source

        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        previous = Article("BTC 先前新闻", "案例", "https://example.com/a", time.time())
        latest = Article("BTC 最新报道", "案例", "https://example.com/b", time.time())
        fetch = AsyncMock(side_effect=[[previous], [latest], NewsHTTPError(429)])
        service = NewsService(db)
        with patch.object(service, "sources", return_value=[Source("案例", 300, fetch)]):
            self.assertEqual((await service.load(None, "BTC")).items[0].url, previous.url)
            self.assertEqual((await service.load(None, "BTC")).items[0].url, previous.url)
            self.assertEqual((await service.load(None, "BTC", force=True)).items[0].url, latest.url)
            failed = await service.load(None, "BTC", force=True)
            self.assertEqual(failed.items[0].url, latest.url)
            self.assertEqual(failed.errors, ["案例 HTTP 429"])
            blocked = await service.load(None, "BTC", force=True)
            self.assertEqual(blocked.errors, failed.errors)
        self.assertEqual(fetch.await_count, 3)
