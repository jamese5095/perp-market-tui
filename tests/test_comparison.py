import unittest
from unittest.mock import patch

from perpmarket.comparison import FUTURES_SYMBOLS, futures_snapshot, load_comparison
from perpmarket.hyperliquid import book_snapshot
from perpmarket.structure import Bar, DAY, History, STEP


class MarketComparison(unittest.IsolatedAsyncioTestCase):
    async def test_futures_use_quantity_oi_and_only_closed_trade_bars(self):
        end = 100 * STEP
        kline = [end - STEP, 10, 12, 9, 11, 100, end - 1, 1100, 10, 60]
        with patch("perpmarket.comparison.get") as get:
            get.side_effect = [
                [kline, [end, *kline[1:6], end + STEP - 1, *kline[7:]]],
                [
                    {"timestamp": end - 12 * STEP, "sumOpenInterest": "50",
                     "sumOpenInterestValue": "200"},
                    {"timestamp": end, "sumOpenInterest": "55",
                     "sumOpenInterestValue": "400"},
                ],
                [{"timestamp": end, "longShortRatio": "1.25"}],
                [{"timestamp": end - 3 * STEP, "longShortRatio": "1.4"}],
                [{"timestamp": end, "longShortRatio": "0.8"}],
            ]
            result = await load_comparison(None, "BTC", end)
        self.assertAlmostEqual(result.oi_change(12), 10)
        self.assertEqual(result.net_volume(end, 1), 20)
        self.assertIsNone(result.net_volume(end, 12))
        self.assertNotIn(end, result.perp)
        self.assertNotIn("大户账户", result.ratios)
        self.assertEqual(result.ratios["大户持仓"], (end, 0.8))

    async def test_book_depth_marks_snapshot_coverage_per_side(self):
        book = {
            "time": 100000,
            "levels": [
                [{"px": "99.9", "sz": "2"}, {"px": "99.8", "sz": "1"}],
                [{"px": "100.1", "sz": "4"}, {"px": "101", "sz": "3"}],
            ],
        }
        with patch("perpmarket.hyperliquid.info", return_value=book):
            t, mid, spread, bid, ask, bid_limited, ask_limited = await book_snapshot(None, "BTC")
        self.assertEqual((t, mid), (100, 100))
        self.assertAlmostEqual(spread, 20)
        self.assertAlmostEqual(bid, 299.6)
        self.assertAlmostEqual(ask, 400.4)
        self.assertEqual((bid_limited, ask_limited), (True, False))

    async def test_equity_futures_book_and_funding_use_usdt_contract(self):
        depth = {"T": 100000, "bids": [["99.9", "2"], ["99.8", "1"]],
                 "asks": [["100.1", "4"], ["101", "3"]]}
        premium = {"time": 100000, "markPrice": "100", "indexPrice": "99.9",
                   "lastFundingRate": "0.0001", "nextFundingTime": 400000}
        with patch("perpmarket.comparison.get", side_effect=[depth, premium]) as get:
            result = await futures_snapshot(None, "NVDA")
        self.assertEqual([call.kwargs["symbol"] for call in get.call_args_list], ["NVDAUSDT"] * 2)
        self.assertEqual(FUTURES_SYMBOLS["CL"], "CLUSDT")
        self.assertEqual(result.quote, (100, 100, 99.9, .01, 400000))
        self.assertAlmostEqual(result.book[1], 20)
        self.assertAlmostEqual(result.book[2], 299.6)
        self.assertEqual(result.book[-2:], (True, False))

    def test_range_requires_all_intervals(self):
        history = History("BTC", DAY)
        history.perp = {t: Bar(t, 10, 12, 8, 11, 50, None) for t in range(0, DAY, STEP)}
        self.assertEqual(history.range_24h(), (8, 12, 11))
        del history.perp[STEP]
        self.assertIsNone(history.range_24h())
