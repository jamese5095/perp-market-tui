"""Independent public USD-M market statistics for matching Binance contracts."""

import asyncio
from dataclasses import dataclass, field

from .structure import Bar, STEP, change, get, net_volume

FUTURES = "https://fapi.binance.com"
FUTURES_SYMBOLS = {coin: coin + "USDT" for coin in ("BTC", "HYPE", "UNI", "ETH", "SOL")}
RATIO_PATHS = {
    "账户": "globalLongShortAccountRatio",
    "大户账户": "topLongShortAccountRatio",
    "大户持仓": "topLongShortPositionRatio",
}


@dataclass
class Comparison:
    end: int
    perp: dict = field(default_factory=dict)
    oi: dict = field(default_factory=dict)
    ratios: dict = field(default_factory=dict)
    blocked: bool = False
    unavailable: bool = False
    previous_ratios: dict = field(default_factory=dict)

    def oi_change(self, bins):
        end = max(self.oi, default=0)
        if not self.end - 2 * STEP <= end <= self.end:
            return None
        return change(self.oi.get(end - bins * STEP), self.oi.get(end))

    def net_volume(self, end, bins):
        return net_volume(self.perp, end, bins)


async def load_comparison(session, coin, end):
    symbol = FUTURES_SYMBOLS[coin]
    result = Comparison(end)
    paths = {"oi": "openInterestHist", **RATIO_PATHS}
    requests = {
        "perp": get(
            session, FUTURES + "/fapi/v1/klines", symbol=symbol,
            interval="5m", limit=310, endTime=end - 1,
        ),
        **{
            name: get(
                session, FUTURES + "/futures/data/" + path, symbol=symbol,
                period="5m", limit=310 if name == "oi" else 3, endTime=end,
            )
            for name, path in paths.items()
        },
    }
    responses = await asyncio.gather(*requests.values(), return_exceptions=True)
    result.blocked = any(getattr(rows, "status", None) == 451 for rows in responses)
    for name, rows in zip(requests, responses):
        if not isinstance(rows, list):
            result.unavailable = True
            continue
        try:
            if name == "perp":
                result.perp = {int(r[0]): Bar.parse(r) for r in rows if int(r[6]) < end}
            elif name == "oi":
                result.oi = {
                    int(r["timestamp"]): float(r["sumOpenInterest"])
                    for r in rows if int(r["timestamp"]) <= end
                }
            else:
                values = {
                    int(r["timestamp"]): float(r["longShortRatio"])
                    for r in rows if end - 2 * STEP <= int(r["timestamp"]) <= end
                }
                if values:
                    latest = max(values)
                    result.ratios[name] = (latest, values[latest])
                    if latest - STEP in values:
                        result.previous_ratios[name] = (latest - STEP, values[latest - STEP])
        except (ValueError, TypeError, IndexError, KeyError):
            result.unavailable = True
    return result
