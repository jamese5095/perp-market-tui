import unittest
from unittest.mock import patch

from perpmarket.structure import DAY
from perpmarket.trend import DOWN, LEFT, PERIODS, RIGHT, UP, load_trend, solid_stroke


class TrendDataTest(unittest.IsolatedAsyncioTestCase):
    def test_solid_line_connects_turns_and_breaks_at_unsampled_gap(self):
        line = (0, 1, 2, None, 1, 1, 0)
        cells = solid_stroke(line, (0, 2, 4, 6), int)
        self.assertEqual(cells[0, 0], RIGHT)
        self.assertEqual(cells[1, 0], LEFT | DOWN)
        self.assertEqual(cells[1, 1], UP | DOWN)
        self.assertEqual(cells[1, 2], UP)
        self.assertEqual(cells[2, 1], RIGHT)
        self.assertEqual(cells[3, 0], DOWN)

    async def test_closed_bucket_alignment_and_gap_reset(self):
        interval, step, count = PERIODS["7d"]
        end = 100 * DAY
        params_seen = {}

        def bar(t, buy):
            return [t, "10", "11", "9", "10", "4", t + step - 1, "40", 3, buy]

        async def response(session, url, **params):
            if "openInterestHist" in url:
                params_seen.update(params)
                return [{"timestamp": end - step, "sumOpenInterest": "123"}]
            if params["interval"] == "1d":
                return [[end - DAY, "10", "12", "8"]]
            return [bar(end - 3 * step, "3"), bar(end - step, "3"), bar(end, "3")]

        with patch("perpmarket.trend.get", new=response):
            trend = await load_trend(None, "BTC", "7d", end)

        self.assertEqual(params_seen["period"], interval)
        self.assertEqual(len(trend.times), count)
        self.assertEqual(trend.times[-1], end)
        self.assertEqual(trend.series["oi"][-3:], (None, 123.0, None))
        self.assertEqual(trend.series["perp"][-3:], (2.0, None, 2.0))
        self.assertEqual(trend.series["spot"][-3:], (2.0, None, 2.0))
        self.assertEqual(trend.series["vwap"][-3:], (10.0, None, 10.0))
        self.assertEqual(trend.series["ma20"][-1], None)
        self.assertEqual(trend.guides, ((12.0, "前高"), (8.0, "前低")))
