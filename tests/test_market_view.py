import unittest

from perpmarket.market_analysis import make_binance_evidence
from perpmarket.market_view import matrix, range_distances, watch_signal
from perpmarket.structure import Bar, History, STEP


class TestMarketView(unittest.TestCase):
    def test_frozen_aligned_matrix_retains_missing_values(self):
        end = STEP * 1000
        history = History("BTC", end)
        for i in range(1, 145):
            t = end - i * STEP
            qty = 20 if i <= 12 else 10
            history.perp[t] = Bar(t, 100, 102, 99, 101, qty, qty * 0.65)
        history.spot[end - STEP] = Bar(end - STEP, 100, 102, 99, 101, 10, 3)
        history.oi = {end: 105, end - 12 * STEP: 100}
        values = matrix(history)
        self.assertAlmostEqual(values["1h"]["oi_pct"], 5)
        self.assertEqual(values["1h"]["relative_volume"], 2)
        self.assertEqual(values["5m"]["spot_delta_pct"], -40)
        self.assertIsNone(values["1h"]["spot_delta_pct"])
        evidence = make_binance_evidence(end // 1000, history, None, None, {}, None, ())
        history.oi[end] = 200
        self.assertEqual(evidence["BN_closed_1h"]["oi_pct"], 5)
        self.assertIsNone(evidence["BN_closed_1h"]["spot_delta_pct"])

    def test_range_and_signal_describe_observed_data(self):
        location, to_low, to_high = range_distances((95, 115, 100))
        self.assertAlmostEqual(location, 25)
        self.assertAlmostEqual(to_low, -5)
        self.assertAlmostEqual(to_high, 15)
        self.assertEqual(watch_signal(None, (95, 115, 100), 2.1), (2, "成交放大"))
        self.assertEqual(watch_signal(-2.5, (95, 115, 100), 2.1), (3, "快速减仓"))
