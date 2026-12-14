"""Read-only Binance and Deribit market research over local MCP stdio."""
import asyncio
import sqlite3
import time
from contextlib import closing

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .comparison import (FUTURES, FUTURES_SYMBOLS, RATIO_PATHS, futures_candles,
                         futures_snapshot, load_comparison)
from .data import database_path
from .hyperliquid import client
from .skew import SkewHistory
from .volatility import Volatility, issues as volatility_issues
from .liquidations import coverage_seconds
from .market_view import (PERIODS, daily_baseline, matrix, price_ranges,
                          range_distances, selected_structure_history)
from .structure import DAY, SPOT, SPOT_COINS, STEP, Bar, History, get

server = FastMCP("market", instructions=(
    "只读行情。分析时区分事实和推断，说明参与者可能的行为、替代解释、反证和缺口。"
    "核对时间与覆盖范围，OI 不指示多空方向，CVD 变化不等于资金净流入。"))
PUBLIC = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)
_cache = {}
_lock = asyncio.Lock()


def symbol(value):
    coin = value.strip().upper().removesuffix("USDT")
    if coin not in FUTURES_SYMBOLS:
        raise ValueError("Supported: " + ", ".join(FUTURES_SYMBOLS))
    return coin


def report(coin, source, period, data, issues, as_of):
    return dict(symbol=FUTURES_SYMBOLS[coin], source=source, period=period,
                queried_ms=int(time.time()*1000), as_of_ms=as_of,
                status="unavailable" if not data else "partial" if issues else "ok",
                issues=issues, data=data)


async def fetch(session, coin, kind, end):
    if kind == "live":
        return await futures_snapshot(session, coin)
    if kind == "structure":
        return await load_comparison(session, coin, end)
    if kind == "spot":
        rows = await get(session, SPOT, symbol=FUTURES_SYMBOLS[coin],
                         interval="5m", limit=310, endTime=end-1)
        return History(coin, end, spot={int(r[0]): Bar.parse(r) for r in rows if int(r[6]) < end})
    if kind == "funding":
        rows = await get(session, FUTURES+"/fapi/v1/fundingRate",
                         symbol=FUTURES_SYMBOLS[coin], limit=2)
        return sorted((int(r["fundingTime"]), float(r["fundingRate"])*100) for r in rows)
    today = (end-1)//DAY*DAY
    rows = await futures_candles(session, coin, "1d", limit=30, end=today)
    return today, {t: (lo, hi, v) for t, _, hi, lo, _, v, close in rows if close < today}


async def read(coin, *kinds):
    async with _lock:
        end = int(time.time()*1000)//STEP*STEP
        pending = []
        for kind in kinds:
            deadline, boundary, _ = _cache.get((coin, kind), (0, 0, None))
            if deadline <= time.monotonic() or boundary != end:
                pending.append(kind)
        if pending:
            async with client() as session:
                results = await asyncio.gather(*(fetch(session, coin, k, end) for k in pending),
                                               return_exceptions=True)
            for k, value in zip(pending, results):
                ttl = 5 if k == "live" else 30
                _cache[coin, k] = time.monotonic()+ttl, end, value
        data, issues = {}, []
        for k in kinds:
            value = _cache[coin, k][2]
            if isinstance(value, Exception):
                issues.append(f"{k}: {getattr(value, 'status', type(value).__name__)}")
                continue
            if getattr(value, "blocked", False):
                issues.append(k + ": HTTP 451")
            data[k] = value
        return data, issues


def fresh(item, issues, name):
    if item and -5 <= time.time()-item[0] <= 30:
        return item
    issues.append(name + " missing or stale")
    return None


@server.tool(annotations=PUBLIC)
async def get_market_snapshot(asset: str = "BTC") -> dict[str, object]:
    """Live mark/index and traded ranges through the last closed 5m bar. Times are Unix ms."""
    coin = symbol(asset)
    values, issues = await read(coin, "live", "structure", "days")
    live, comp = values.get("live"), values.get("structure")
    quote = fresh(live and live.quote, issues, "quote")
    data = {}
    if quote:
        data.update(mark=quote[1], index=quote[2], quote_ms=round(quote[0]*1000))
    if comp:
        h = History(coin, comp.end, perp=comp.perp)
        ranges = price_ranges(h, values.get("days"), time.time())
        for label, bounds in [("24h", h.range_24h())] + [
                (f"{n}d", ranges.get(n, (None,))[0]) for n in (7, 30)]:
            if bounds:
                data[label] = dict(low=bounds[0], high=bounds[1], close=bounds[2],
                                   close_position_pct=range_distances(bounds)[0], end_ms=h.end)
            else:
                issues.append(label + " incomplete")
    return report(coin, "Binance USD-M", "live / rolling 24h / UTC 7d,30d incl current day",
                  data, issues, data.get("quote_ms") or (comp.end if comp and data else None))


@server.tool(annotations=PUBLIC)
async def get_position_structure(asset: str = "BTC") -> dict[str, object]:
    """Open interest in base units, long/short ratios and funding in percent per interval."""
    coin = symbol(asset)
    values, issues = await read(coin, "structure", "live", "funding")
    live, comp = values.get("live"), values.get("structure")
    quote = fresh(live and live.quote, issues, "funding quote")
    data = {}
    if quote:
        data.update(rate_pct=quote[3], next_funding_ms=quote[4], quote_ms=round(quote[0]*1000))
    rates = values.get("funding", [])
    if len(rates) == 2:
        data.update(settlements=[dict(time_ms=t, pct=p) for t,p in rates],
                    settled_change_pp=rates[1][1]-rates[0][1])
    else:
        issues.append("settlement history incomplete")
    if comp:
        t = max(comp.oi, default=0)
        if t >= comp.end-2*STEP:
            data.update(oi_ms=t, oi_base=comp.oi[t],
                        oi_change_pct={k: comp.oi_change(n) for k,n in PERIODS})
            if t != comp.end or None in data["oi_change_pct"].values():
                issues.append("OI delayed or incomplete")
        else:
            issues.append("OI unavailable")
        for key, name in RATIO_PATHS.items():
            if key in comp.ratios:
                ts, ratio = comp.ratios[key]
                prev = comp.previous_ratios.get(key)
                data[name] = dict(time_ms=ts, ratio=ratio, change_5m=ratio-prev[1] if prev else None)
                if prev and ts == comp.end:
                    continue
            issues.append(name+" delayed or incomplete")
    return report(coin, "Binance USD-M", "5m samples / per funding settlement",
                  data, issues, data.get("oi_ms") or data.get("quote_ms") or (rates[-1][0] if rates else None))


def flow(bars, end, n):
    rows = [bars.get(t) for t in range(end-n*STEP, end, STEP)]
    if any(b is None or b.buy is None for b in rows):
        return None
    buy = sum(b.buy for b in rows)
    sell = sum(b.v-b.buy for b in rows)
    return dict(taker_buy=buy, taker_sell=sell, cvd_change=buy-sell)


async def windows(coin, changes):
    kinds = ["structure"]
    if coin in SPOT_COINS:
        kinds.append("spot")
    if changes:
        kinds.append("days")
    values, issues = await read(coin, *kinds)
    comp, spot = values.get("structure"), values.get("spot")
    h = selected_structure_history(coin, comp, spot, time.time())
    if not h and spot and spot.spot:
        h = spot
    source = "Binance USD-M + spot" if coin in SPOT_COINS else "Binance USD-M only"
    rows = {}
    if h:
        if comp and h.end != comp.end:
            issues.append("aligned to delayed OI sample")
        if changes:
            rows = matrix(h, daily_baseline(values.get("days"), h.end))
            for label, row in rows.items():
                if coin not in SPOT_COINS:
                    row.pop("spot_delta_pct")
                if None in row.values():
                    issues.append(label+" incomplete (null fields)")
        else:
            for label,n in PERIODS:
                row = {"perp": flow(h.perp, h.end, n)}
                if coin in SPOT_COINS:
                    row["spot"] = flow(h.spot, h.end, n)
                if None in row.values():
                    issues.append(label+" incomplete (null fields)")
                rows[label] = row
        if not any(v is not None for row in rows.values() for v in row.values()):
            rows = {}
    else:
        issues.append("no recent bars")
    return report(coin, source, "closed 5m bars, trailing windows", rows, issues, h.end if h else None)


@server.tool(annotations=PUBLIC)
async def get_order_flow(asset: str = "BTC") -> dict[str, object]:
    """Taker volumes and CVD change (buy minus sell), in base units for each window."""
    return await windows(symbol(asset), False)


@server.tool(annotations=PUBLIC)
async def get_market_changes(asset: str = "BTC") -> dict[str, object]:
    """Aligned price and OI changes, taker imbalance (% of volume), volume vs median."""
    return await windows(symbol(asset), True)


@server.tool(annotations=PUBLIC)
async def get_orderbook(asset: str = "BTC") -> dict[str, object]:
    """Spread and bid/ask notional within bands of mid. Lower bounds flag truncated depth."""
    coin = symbol(asset)
    values, issues = await read(coin, "live")
    live = values.get("live")
    data, stamp = {}, None
    if fresh(live and live.book, issues, "depth"):
        for label, book in (("0.1%", live.near_book), ("0.5%", live.book)):
            ts, spread, bid, ask, bl, al = book
            stamp = round(ts*1000)
            data["spread_bp"] = spread
            data[label] = dict(bid_usdt=bid, ask_usdt=ask, bid_lower_bound=bl, ask_lower_bound=al)
            if bl or al:
                issues.append(label+" depth truncated")
    return report(coin, "Binance USD-M depth 500", "instant", data, issues, stamp)


def observed(db, coin, now):
    spans = db.execute("select start,end from binance_forced_coverage "
                       "where end>? and start<? order by start", (now-172800, now)).fetchall()
    result = {}
    for label, bins in PERIODS:
        seconds = bins*300
        pair = {}
        for i, name in enumerate(("current", "previous")):
            end = now-i*seconds
            start = end-seconds
            covered = coverage_seconds(spans, start, end)
            rows = db.execute("select side,sum(notional),count(*) from binance_forced_orders "
                              "where coin=? and ts>? and ts<=? group by side", (coin, start, end)).fetchall()
            amounts = {side: amount for side, amount, _ in rows}
            pair[name] = dict(covered_seconds=round(covered, 2), seconds=seconds,
                              count=sum(row[2] for row in rows) if covered or rows else None,
                              long_usdt=amounts.get("long", 0 if covered else None),
                              short_usdt=amounts.get("short", 0 if covered else None))
        result[label] = pair
    return result, max((min(now, hi) for _, hi in spans), default=None)


@server.tool(annotations=PUBLIC)
async def get_liquidations(asset: str = "BTC") -> dict[str, object]:
    """Observed filled forced orders only. Compare adjacent windows only with comparable coverage."""
    coin = symbol(asset)
    now = time.time()
    issues = ["Sampled snapshots only. Coverage measures local connection time, not event completeness."]
    data, last = {}, None
    try:
        uri = database_path().expanduser().resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            db.execute("BEGIN")
            data, last = observed(db, coin, now)
    except (sqlite3.Error, OSError):
        issues.append("Local TUI history unavailable")
    if last is None or now-last > 30:
        issues.append("No recent confirmed stream connection")
    result = report(coin, "Binance USD-M !forceOrder@arr / TUI SQLite", "rolling adjacent windows",
                    data, issues, int(now*1000))
    result["last_connection_ms"] = int(last*1000) if last else None
    if not any(pair["current"]["count"] is not None for pair in data.values()):
        result["status"] = "unavailable"
    return result


_vol = Volatility()
_vol_lock = asyncio.Lock()
_vol_deadline = 0


@server.tool(annotations=PUBLIC)
async def get_volatility(asset: str = "BTC") -> dict[str, object]:
    """BTC DVOL, rolling RV, expected moves, estimated ATM and 25-delta put minus call skew.
    DVOL changes use hourly closes. Skew changes use local snapshots up to 5 minutes
    before each lookback. Positive skew means puts cost more in IV.
    """
    global _vol_deadline
    coin = symbol(asset)
    if coin != "BTC":
        raise ValueError("Volatility is available for BTC only")
    async with _vol_lock:
        if time.monotonic() >= _vol_deadline:
            async with client() as session:
                await _vol.refresh(session)
            _vol_deadline = time.monotonic()+45
        now = int(time.time()*1000)
        try:
            uri = database_path().expanduser().resolve().as_uri()+"?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
                _vol.skew.load(db, now)
        except (OSError, sqlite3.Error):
            _vol.skew = SkewHistory()
        data = _vol.snapshot(now)
        data["skew_30d"]["hourly_pp_7d"] = _vol.skew.points(data["hourly_end_ms"])
    stamp = data["dvol_ms"] or data["options_ms"]
    if not stamp and data["rv_7d_pct"] is not None:
        stamp = data["hourly_end_ms"]
    return report(coin, data["source"], "DVOL 30d / RV 7d,30d / ATM and skew 7d,30d,90d",
                  data if stamp else {}, volatility_issues(data), stamp)


if __name__ == "__main__":
    server.run(transport="stdio")
