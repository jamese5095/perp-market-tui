import json
import unittest

from perpmarket.market_analysis import MODEL, analyze, make_evidence, parse_response
from perpmarket.hyperliquid import VENUE
from perpmarket.comparison import Comparison
from perpmarket.structure import DAY, STEP, Bar, History


def sample_note(ref):
    return {
        "judgment": "短线还在回落",
        "paragraphs": ["成交较少，先看刚才低点。"],
        "watch": ["观察低点附近的卖量"],
        "limitations": "",
        "comparison": "",
        "evidence": [ref],
    }


def response(ref):
    return {
        "choices": [{
            "finish_reason": "stop",
            "message": {"content": json.dumps(sample_note(ref))},
        }],
    }


class DeepSeekAnalysis(unittest.IsolatedAsyncioTestCase):
    async def test_manual_request_contract(self):
        evidence = {"HL_mark_USD": {"value": 50000}}
        expected = sample_note("HL_mark_USD")

        class Reply:
            status = 200
            content_type = "application/json"

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def json(self, **kwargs):
                return response("HL_mark_USD")

        class Session:
            def post(self, url, **kwargs):
                self.url, self.kwargs = url, kwargs
                return Reply()

        session = Session()
        self.assertEqual(await analyze(session, "test", "BTC", 1000, evidence, {"as_of_unix": 900}), expected)
        payload = session.kwargs["json"]
        self.assertEqual(payload["model"], MODEL)
        self.assertEqual(MODEL, "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(session.url, "https://api.deepseek.com/chat/completions")
        self.assertFalse(payload["stream"])
        self.assertFalse(session.kwargs["allow_redirects"])
        self.assertNotIn("tools", payload)
        evidence["BTC_volatility"] = {"dvol_pct":65.2}
        await analyze(session, "test", "BTC", 1000, evidence)
        messages = session.kwargs["json"]["messages"]
        self.assertIn("25Δ", messages[0]["content"])
        self.assertEqual(json.loads(messages[1]["content"])["evidence"]["BTC_volatility"]["dvol_pct"], 65.2)
        self.assertEqual(json.loads(payload["messages"][1]["content"])["previous_analysis"], {"as_of_unix": 900})

    def test_rejects_blank_or_truncated_reply(self):
        evidence = {"HL_mark_USD": 10}
        failure = response("HL_mark_USD")
        failure["choices"][0]["finish_reason"] = "length"
        with self.assertRaisesRegex(ValueError, "生成未完成"):
            parse_response(failure, evidence)
        failure["choices"][0].update(finish_reason="stop", message={"content": "   "})
        with self.assertRaisesRegex(ValueError, "返回空白分析"):
            parse_response(failure, evidence)

    def test_optional_fields_and_unmatched_refs_do_not_hide_note(self):
        result = response("unused")
        result["choices"][0]["message"]["content"] = json.dumps({
            "judgment": "短线回落",
            "paragraphs": "价格下跌，成交量也在减少。",
            "evidence": ["unknown", "news_1"],
        })
        note = parse_response(result, {"news_1": {}})
        self.assertEqual(note["paragraphs"], ["价格下跌，成交量也在减少。"])
        self.assertEqual(note["evidence"], ["news_1"])
        self.assertEqual(note["comparison"], "")
        self.assertEqual(note["watch"], [])

    def test_snapshot_omits_stale_values_and_keeps_depth_lower_bound(self):
        snapshot = {"venues": {VENUE: {
            "status": "在线", "price_unix": 970, "mark": 50000,
            "funding_pct": 0.001, "oi_unix": 995, "oi": 25,
        }}}
        evidence = make_evidence(
            snapshot, 1000, None, (999, 50001, 1, 10, 20, True, False), None, None,
        )
        self.assertNotIn("HL_mark_USD", evidence)
        self.assertEqual(evidence["HL_OI_native_qty"]["value"], 25)
        self.assertIn("HL_L2_bid_depth_0p5pct_USD_lower_bound", evidence)
        self.assertEqual(parse_response(response("invented_liquidations"), evidence)["evidence"], [])


    def test_multiperiod_slice_aligns_windows_and_marks_gaps(self):
        cutoff = 5 * DAY + 2 * STEP
        history = History("BTC", cutoff)
        for index, t in enumerate(range(cutoff - 310 * STEP, cutoff, STEP)):
            history.perp[t] = Bar(t, 100 + index, 101 + index, 99 + index,
                                  101 + index, 10, 7 if t != cutoff - 2 * STEP else None)
            history.oi[t] = 1000 + index
            history.spot[t] = Bar(t, 100, 102, 99, 101, 10, 6)
        history.oi[cutoff] = 1310
        prev_day = 4 * DAY
        history.days[prev_day] = Bar(prev_day, 80, 153, 65, 140, 10, None)
        history.funding = [0.00001, 0.00002]
        comparison = Comparison(
            cutoff, ratios={"账户": (cutoff, 1.4)},
            previous_ratios={"账户": (cutoff - STEP, 1.2)},
        )
        now = cutoff // 1000 + 20
        snapshot = {"venues": {VENUE: {
            "status": "在线", "price_unix": now, "mark": 411, "funding_pct": 0.0015,
        }}}
        evidence = make_evidence(snapshot, now, history, None, comparison, None)
        for window in ("5m", "15m", "1h", "4h", "24h"):
            self.assertIn("HL_trade_change_pct_" + window, evidence)
            self.assertIn("HL_OI_qty_change_pct_" + window, evidence)
            self.assertIn("BN_spot_net_taker_qty_" + window, evidence)
        self.assertEqual(evidence["HL_volume_vs_previous_equal_window_x_4h"]["value"], 1)
        self.assertNotIn("HL_volume_vs_previous_equal_window_x_24h", evidence)
        self.assertIn("HL_perp_net_taker_qty_5m", evidence)
        self.assertNotIn("HL_perp_net_taker_qty_15m", evidence)
        self.assertEqual(evidence["HL_previous_UTC_day_high_USD"]["value"], 153)
        self.assertEqual(evidence["HL_current_funding_percentile_vs_settled_30d"]["value"], 50)
        self.assertEqual(evidence["BN_perp_account_long_short_ratio_change_5m"]["value"], 0.2)
        for label, period, count in (("5m", 300, 12), ("1h", 3600, 24)):
            series = evidence["market_series_" + label]
            self.assertEqual(len(series["rows"]), count)
            self.assertEqual(series["rows"][-1][0] - series["rows"][-2][0], period)
            self.assertEqual(series["rows"][-1][0], cutoff // 1000)
        self.assertIsNone(evidence["market_series_1h"]["rows"][-1][6])
        self.assertIn("清算量和清算分布未采集", evidence["data_quality"]["missing_or_unsupported"])
        json.dumps(evidence, allow_nan=False)
