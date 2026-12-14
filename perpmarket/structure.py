"""Closed, UTC-aligned five-minute evidence from Hyperliquid and Binance BTC spot."""

import asyncio
import math
import time
from dataclasses import dataclass, field
from datetime import datetime


from rich.table import Table
from .hyperliquid import VENUE, FIVE_MIN_MS, client, candles, funding_history

STEP = FIVE_MIN_MS
DAY = 288 * STEP
SPOT_COINS = frozenset(("BTC", "HYPE", "UNI", "ETH", "SOL"))
SPOT = "https://data-api.binance.vision/api/v3/klines"


async def get(s, url, **params):
    async with s.get(url, params=params) as r:
        r.raise_for_status()
        return await r.json(content_type=None, encoding="utf-8-sig")


def stamp(t):
    return datetime.fromtimestamp(t / 1000).strftime("%m-%d %H:%M")


def fmt(x, unit="%", digits=2):
    return "—" if x is None else f"{x:+,.{digits}f}{unit}"


def change(a, b):
    return (b / a - 1) * 100 if a and b is not None else None


def net_volume(source, end, bins):
    bars = [source.get(t) for t in range(end - bins * STEP, end, STEP)]
    if any(bar is None or bar.delta is None for bar in bars):
        return None
    return sum(bar.delta for bar in bars)


@dataclass(frozen=True)
class Bar:
    t: int
    o: float
    h: float
    l: float
    c: float
    v: float
    buy: float | None

    @property
    def delta(self):
        return None if self.buy is None else 2 * self.buy - self.v

    @classmethod
    def parse(cls, r):
        return cls(int(r[0]), *map(float, r[1:6]), float(r[9]))


@dataclass
class History:
    coin: str
    end: int
    perp: dict = field(default_factory=dict)
    spot: dict = field(default_factory=dict)
    oi: dict = field(default_factory=dict)
    days: dict = field(default_factory=dict)
    funding: list = field(default_factory=list)
    next_funding: int | None = None
    rate: float | None = None
    errors: list = field(default_factory=list)

    def metrics(self, end, bins):
        start = end - bins * STEP

        def window(src):
            bars = [src.get(t) for t in range(start, end, STEP)]
            if not all(bars):
                return None, None, None
            px = change(bars[0].o, bars[-1].c)
            if any(b.buy is None for b in bars):
                return px, None, None
            vol = sum(b.v for b in bars)
            return (
                px,
                100 * sum(b.buy for b in bars) / vol if vol else None,
                sum(b.delta for b in bars),
            )

        px, buy, delta = window(self.perp)
        _, spotbuy, spotdelta = window(self.spot)
        p, s = self.perp.get(end - STEP), self.spot.get(end - STEP)
        return dict(
            px=px,
            oi=change(self.oi.get(start), self.oi.get(end)),
            buy=buy,
            spotbuy=spotbuy,
            delta=delta,
            spotdelta=spotdelta,
            basis=change(s.c, p.c) if p and s else None,
        )

    def volume_qty(self, end, bins):
        bars = [self.perp.get(t) for t in range(end - bins * STEP, end, STEP)]
        return sum(bar.v for bar in bars) if all(bars) else None

    def range_24h(self):
        bars = [self.perp.get(t) for t in range(self.end - DAY, self.end, STEP)]
        if not all(bars):
            return None
        return min(b.l for b in bars), max(b.h for b in bars), bars[-1].c

    def events(self):
        result = []
        for t in sorted(self.perp):
            if not self.end - DAY <= t < self.end:
                continue
            bar = self.perp[t]
            prev = self.perp.get(t - STEP)
            day = self.days.get(t // DAY * DAY - DAY)
            labels = []
            if day and prev:
                if prev.c <= day.h < bar.c:
                    labels.append("收盘突破前日高点")
                if prev.c >= day.l > bar.c:
                    labels.append("收盘跌破前日低点")
            hour = self.perp.get(t - 11 * STEP)
            if hour and prev:
                prior = self.perp.get(t - 12 * STEP)
                if prior and abs(change(prior.o, prev.c)) < 2 <= abs(
                    change(hour.o, bar.c)
                ):
                    labels.append("1h 涨跌首次越过 ±2%")
            oi_now = change(self.oi.get(t - 11 * STEP), self.oi.get(t + STEP))
            oi_prev = change(self.oi.get(t - 12 * STEP), self.oi.get(t))
            if (
                oi_now is not None
                and oi_prev is not None
                and abs(oi_prev) < 3 <= abs(oi_now)
            ):
                labels.append("1h OI 首次越过 ±3%")
            if labels:
                result.append((t, " · ".join(labels)))
        return result[::-1]

    def table(self):
        tab = Table(box=None, padding=(0, 1), header_style="bold #97aabd")
        for k in ("", "5m", "1h", "24h"):
            tab.add_column(k, justify="left" if not k else "right", min_width=8 if k else 0)
        windows = [self.metrics(self.end, n) for n in (1, 12, 288)]
        fields = [
            ("成交价变化", "px"),
            ("OI 数量变化", "oi"),
            ("永续主动买占比", "buy"),
        ]
        if self.spot:
            fields.append(("BN 现货主动买占比", "spotbuy"))
        for label, key in fields:
            values = [m[key] for m in windows]
            if not any(value is not None for value in values):
                continue
            if key in ("buy", "spotbuy"):
                tab.add_row(
                    label,
                    *["—" if value is None else f"{value:.1f}%" for value in values],
                )
            else:
                tab.add_row(label, *[fmt(value) for value in values])
        return tab


async def load(s, coin, db, previous=None):
    end = int(time.time() * 1000) // STEP * STEP
    history = History(coin, end)
    start = end - 310 * STEP
    requests = {
        "perp": candles(s, coin, "5m", start, end - 1),
        "days": candles(s, coin, "1d", end - 4 * DAY, end - 1),
    }
    hour = 3600000
    if previous and previous.funding and previous.end // hour == end // hour:
        history.funding = previous.funding
    else:
        requests["funding"] = funding_history(s, coin, end - 30 * DAY, end - 1)
    if coin in SPOT_COINS:
        requests["Binance 现货"] = get(
            s, SPOT, symbol=coin + "USDT", interval="5m", endTime=end - 1, limit=310
        )
    for key, result in zip(
        requests, await asyncio.gather(*requests.values(), return_exceptions=True)
    ):
        if isinstance(result, Exception):
            history.errors.append(key)
        elif key == "perp":
            flow = {
                r["ts"]: r
                for r in db.execute(
                    "select * from hyperliquid_flow where coin=? and ts>=?",
                    (coin, start),
                )
            }
            for t, o, h, l, c, v, close, n in result:
                if close >= end:
                    continue
                collected = flow.get(t)
                buy = 0.0 if n == 0 and v == 0 else None
                if (
                    collected
                    and collected["trade_count"] == n
                    and math.isclose(collected["volume"], v, rel_tol=1e-9, abs_tol=1e-9)
                ):
                    buy = collected["buys"]
                history.perp[t] = Bar(t, o, h, l, c, v, buy)
        elif key == "days":
            history.days = {
                t: Bar(t, o, h, l, c, v, None)
                for t, o, h, l, c, v, close, _ in result
                if close < end
            }
        elif key == "funding":
            history.funding = result
        else:
            history.spot = {int(r[0]): Bar.parse(r) for r in result if int(r[6]) < end}

    # Each boundary uses the latest locally observed OI at or before that time.
    for t in range(start, end + 1, STEP):
        row = db.execute(
            """select oi,oi_ts from sample where coin=? and venue=? and ts between ? and ?
            and oi_ts between ? and ? order by ts desc limit 1""",
            (coin, VENUE, t / 1000 - 12, t / 1000, t / 1000 - 12, t / 1000),
        ).fetchone()
        if row is not None:
            history.oi[t] = row["oi"]
    row = db.execute(
        "select rate,price_ts from sample where coin=? and venue=? order by ts desc limit 1",
        (coin, VENUE),
    ).fetchone()
    if row and row["price_ts"] and time.time() - row["price_ts"] < 30:
        history.rate = row["rate"]
        history.next_funding = (int(time.time() * 1000) // hour + 1) * hour
    return history


def coverage_text(history):
    times = range(history.end - DAY, history.end, STEP)
    oi = sum(t in history.oi and t + STEP in history.oi for t in times)
    flow = sum(t in history.perp and history.perp[t].buy is not None for t in times)
    return f"近24h 本机覆盖　OI {oi}/288　永续 CVD {flow}/288"


def funding_text(h):
    pct = (
        sum(x <= h.rate for x in h.funding) / len(h.funding) * 100
        if h.rate is not None and h.funding
        else None
    )
    return (
        "费率 "
        + fmt(None if h.rate is None else h.rate * 100, digits=4)
        + "　30日已结算样本分位 "
        + fmt(pct, digits=0)
        + "　下次 "
        + (stamp(h.next_funding) if h.next_funding else "—")
    )
