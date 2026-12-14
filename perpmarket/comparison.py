"""Independent public USD-M market statistics for matching Binance contracts."""

import asyncio
from dataclasses import dataclass, field

from .structure import Bar, STEP, change, get, net_volume

FUTURES = "https://fapi.binance.com"
FUTURES_SYMBOLS = {coin: coin + "USDT" for coin in ("BTC", "HYPE", "UNI", "NVDA", "CRCL", "XAU", "CL", "ETH", "SOL")}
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
            interval="5m", limit=432, endTime=end - 1,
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


@dataclass
class FuturesSnapshot:
    book: tuple | None = None
    quote: tuple | None = None
    blocked: bool = False
    near_book: tuple | None = None


def parse_depth(payload, band=.005):
    bids, asks = (
        [(float(price), float(qty)) for price, qty in payload[side]]
        for side in ("bids", "asks")
    )
    if not bids or not asks or not 0 < bids[0][0] < asks[0][0]:
        raise ValueError("two-sided book unavailable")
    bid, ask = bids[0][0], asks[0][0]
    mid = (ask + bid) / 2
    lower, upper = mid * (1 - band), mid * (1 + band)
    return (
        int(payload["T"]) / 1000, (ask - bid) / mid * 10_000,
        sum(price * qty for price, qty in bids if price >= lower),
        sum(price * qty for price, qty in asks if price <= upper),
        bids[-1][0] >= lower, asks[-1][0] <= upper,
    )


async def futures_snapshot(session, coin):
    symbol = FUTURES_SYMBOLS[coin]
    depth, premium = await asyncio.gather(
        get(session, FUTURES + "/fapi/v1/depth", symbol=symbol, limit=500),
        get(session, FUTURES + "/fapi/v1/premiumIndex", symbol=symbol),
        return_exceptions=True,
    )
    result = FuturesSnapshot(
        blocked=any(getattr(row, "status", None) == 451 for row in (depth, premium)),
    )
    if isinstance(depth, dict):
        try:
            result.book = parse_depth(depth)
            result.near_book = parse_depth(depth, band=.001)
        except (KeyError, ValueError, TypeError):
            pass
    if isinstance(premium, dict):
        try:
            result.quote = (
                int(premium["time"]) / 1000, float(premium["markPrice"]),
                float(premium["indexPrice"]), float(premium["lastFundingRate"]) * 100,
                int(premium["nextFundingTime"]),
            )
        except (KeyError, ValueError, TypeError):
            pass
    return result


async def futures_candles(session, coin, interval, *, limit=500, end=None):
    params = {"symbol": FUTURES_SYMBOLS[coin], "interval": interval, "limit": limit}
    if end is not None:
        params["endTime"] = end - 1
    rows = await get(session, FUTURES + "/fapi/v1/klines", **params)
    return [
        (int(row[0]), *map(float, row[1:6]), int(row[6]))
        for row in rows
    ]


async def futures_watchlist(session, symbols):
    quotes, tickers = await asyncio.gather(
        get(session, FUTURES + "/fapi/v1/premiumIndex"),
        get(session, FUTURES + "/fapi/v1/ticker/24hr"),
        return_exceptions=True,
    )
    by_contract = {FUTURES_SYMBOLS[symbol]: symbol for symbol in symbols if symbol in FUTURES_SYMBOLS}
    result = {}
    for rows, names in (
        (quotes, ("markPrice", "time")),
        (tickers, ("priceChangePercent", "quoteVolume", "closeTime")),
    ):
        if not isinstance(rows, list):
            continue
        for row in rows:
            if coin := by_contract.get(row.get("symbol")):
                try:
                    values = {key: float(row[key]) for key in names}
                except (KeyError, TypeError, ValueError):
                    continue
                result.setdefault(coin, {}).update(values)
    blocked = any(getattr(response, "status", None) == 451 for response in (quotes, tickers))
    return result, blocked


async def futures_oi_samples(session, coin, end, *, limit=16):
    rows = await get(session, FUTURES + "/futures/data/openInterestHist",
                     symbol=FUTURES_SYMBOLS[coin], period="5m", endTime=end, limit=limit)
    return {int(row["timestamp"]): float(row["sumOpenInterest"]) for row in rows}


async def observed_funding_interval(session, coin):
    rows = await get(session, FUTURES + "/fapi/v1/fundingRate",
                     symbol=FUTURES_SYMBOLS[coin], limit=2)
    times = sorted(int(row["fundingTime"]) for row in rows)
    return round((times[-1] - times[-2]) / 3_600_000) if len(times) == 2 else None
