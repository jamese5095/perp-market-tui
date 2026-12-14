"""BTC option risk pricing. All sample keys are completed interval ends in Unix ms."""
import asyncio
import json
import math
import sqlite3
import time
from collections import defaultdict
from statistics import NormalDist, stdev

from .comparison import futures_candles
from .skew import HOUR, MINUTE, SkewHistory
from .structure import DAY, STEP, get

API = "https://www.deribit.com/api/v2/public/"
TENORS = (7, 30, 90)
CDF = NormalDist().cdf


def interpolate(points, target, *, variance=False):
    left = max((x for x in points if x <= target), default=None)
    right = min((x for x in points if x >= target), default=None)
    if left is None or right is None:
        return None
    if left == right:
        return points[left]
    w = (target-left)/(right-left)
    if variance:
        return math.sqrt(((1-w)*left*points[left]**2 + w*right*points[right]**2)/target)
    return points[left]*(1-w) + points[right]*w


def option_curve(instruments, quotes, now):
    """Interpolate IV in log-moneyness / absolute forward Delta, then total variance."""
    specs = {r["instrument_name"]: r for r in instruments if r.get("is_active")}
    smiles = defaultdict(lambda: defaultdict(dict))
    timestamps = []
    for quote in quotes:
        try:
            spec = specs[quote["instrument_name"]]
            ts = int(quote["creation_timestamp"])
            days = (int(spec["expiration_timestamp"])-now)/DAY
            iv = float(quote["mark_iv"])
            forward = float(quote["underlying_price"])
            strike = float(spec["strike"])
            kind = spec["option_type"]
            if not (-5000 <= now-ts <= 180_000 and days > 1 and 0 < iv < 1000
                    and forward > 0 and strike > 0 and kind in ("call", "put")):
                continue
            x = math.log(strike/forward)
            vol = iv/100*math.sqrt(days/365)
            d1 = -x/vol + vol/2
            delta = CDF(d1 if kind == "call" else -d1)
            if not math.isfinite(x):
                continue
            smiles[days][kind][delta] = iv
            smiles[days][kind+"_atm"][x] = iv
            timestamps.append(ts)
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
    nodes = defaultdict(dict)
    for days, smile in smiles.items():
        atm = [interpolate(smile[k+"_atm"], 0) for k in ("call", "put")]
        if all(atm):
            nodes["atm"][days] = sum(atm)/2
        for kind in ("call", "put"):
            iv = interpolate(smile[kind], .25)
            if iv is not None:
                nodes[kind][days] = iv
    curve = {}
    for n in TENORS:
        atm, call, put = [interpolate(nodes[k], n, variance=True) for k in ("atm", "call", "put")]
        curve[f"{n}d"] = dict(atm_pct=atm, put25_pct=put, call25_pct=call,
                              skew_pp=put-call if put and call else None)
    return curve, min(timestamps, default=None)


def realized(closes, end, days):
    values = [closes.get(t) for t in range(end-days*DAY, end+1, HOUR)]
    if not all(values):
        return None
    returns = [math.log(b/a) for a,b in zip(values, values[1:])]
    return stdev(returns)*math.sqrt(365*24)*100


async def dvol(session, interval, start, end):
    values = {}
    # Deribit returns the latest 1000 rows per page. Re-query the preceding bucket.
    until = end
    while until >= start:
        response = await get(session, API+"get_volatility_index_data", currency="BTC",
                             resolution=interval//1000, start_timestamp=start-interval,
                             end_timestamp=until-1)
        rows = response["result"]["data"]
        if not rows:
            break
        for row in rows:
            ts, iv = int(row[0])+interval, float(row[4])
            if start <= ts <= end and ts % interval == 0 and 0 < iv < 1000:
                values[ts] = iv
        previous = int(rows[0][0])
        if previous >= until or not response["result"].get("continuation"):
            break
        until = previous
    return values


async def chain(session):
    specs, quotes = await asyncio.gather(*(
        get(session, API+path, currency="BTC", kind="option")
        for path in ("get_instruments", "get_book_summary_by_currency")))
    return option_curve(specs["result"], quotes["result"], int(time.time()*1000))


async def rv_history(session, end):
    rows = await futures_candles(session, "BTC", "1h", limit=721, end=end)
    return {t+HOUR: c for t, _, _, _, c, _, close in rows if close < end and c > 0}


class Volatility:
    def __init__(self, db=None):
        self.db = db
        self.skew = SkewHistory()
        self.hourly, self.minutes, self.closes = {}, {}, {}
        self.curve, self.quote_time = {}, None
        self.warning = ""
        if db is not None:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS btc_dvol (
                    interval_ms INTEGER, end_ms INTEGER, iv REAL NOT NULL,
                    PRIMARY KEY(interval_ms,end_ms)) WITHOUT ROWID""")
                db.execute("""CREATE TABLE IF NOT EXISTS btc_vol_snapshots (
                    end_ms INTEGER PRIMARY KEY, payload TEXT NOT NULL)""")
                now = int(time.time()*1000)
                self.skew.load(db, now)
                for interval, series, span in ((HOUR,self.hourly,91*DAY),(MINUTE,self.minutes,2*DAY)):
                    series.update(db.execute("SELECT end_ms,iv FROM btc_dvol WHERE interval_ms=? AND end_ms>=?",
                                             (interval, now-span)))

    async def refresh(self, session):
        now = int(time.time()*1000)
        hour, minute = now//HOUR*HOUR, now//MINUTE*MINUTE
        requests = {"options": chain(session)}
        if hour not in self.closes or len(self.closes) < 721:
            requests["rv"] = rv_history(session, hour)
        for key, interval, series, start, end in (
                ("hour", HOUR, self.hourly, hour-90*DAY, hour),
                ("minute", MINUTE, self.minutes, minute-DAY-STEP, minute)):
            missing = max(start, max(series, default=start-interval)+interval)
            if missing <= end:
                requests[key] = dvol(session, interval, missing, end)
        results = await asyncio.gather(*requests.values(), return_exceptions=True)
        updates = []
        for key, value in zip(requests, results):
            if isinstance(value, Exception):
                continue
            if key == "options":
                if value[1]:
                    self.curve, self.quote_time = value
            elif key == "rv":
                self.closes.update(value)
            else:
                interval, series = (HOUR, self.hourly) if key == "hour" else (MINUTE, self.minutes)
                series.update(value)
                updates.extend((interval,t,v) for t,v in value.items())
        for series, span in ((self.hourly,91*DAY),(self.minutes,2*DAY),(self.closes,31*DAY)):
            for t in tuple(series):
                if t < now-span:
                    del series[t]
        captured = int(time.time()*1000)
        if self.db is not None:
            self.skew.add(self.quote_time, self.curve.get("30d", {}).get("skew_pp"), captured)
            self.skew.prune(captured)
        self.warning = ""
        if self.db is not None:
            try:
                with self.db:
                    self.db.executemany("INSERT OR REPLACE INTO btc_dvol VALUES(?,?,?)", updates)
                    self.db.execute("DELETE FROM btc_dvol WHERE interval_ms=? AND end_ms<?",
                                    (MINUTE, now-7*DAY))
                    data = self.snapshot(int(time.time()*1000))
                    if data["dvol_pct"] is not None or data["curve"]:
                        self.db.execute("INSERT OR REPLACE INTO btc_vol_snapshots VALUES(?,?)",
                                        (minute,json.dumps(data, allow_nan=False)))
            except sqlite3.Error:
                self.warning = "历史写入失败"

    def snapshot(self, now):
        hour = now//HOUR*HOUR
        latest = max(self.minutes, default=0)
        iv = self.minutes.get(latest) if 0 <= now-latest <= 3*MINUTE else None
        curve = self.curve if self.quote_time and -5000 <= now-self.quote_time <= 3*MINUTE else {}
        history = [self.hourly[t] for t in range(hour-90*DAY+HOUR, hour+1, HOUR) if t in self.hourly]
        rv7, rv30 = [realized(self.closes, hour, n) for n in (7,30)]
        def change(days):
            previous = self.hourly.get(hour-days*DAY)
            return self.hourly[hour]-previous if previous and hour in self.hourly else None
        def rounded(n):
            return round(n, 3) if n is not None else None
        current = rounded(curve.get("30d", {}).get("skew_pp"))
        return dict(skew_30d=self.skew.stats(now, current, self.quote_time if curve else None),
                    dvol_pct=iv, dvol_ms=latest if iv else None, hourly_end_ms=hour,
                    change_24h_pp=rounded(change(1)), change_7d_pp=rounded(change(7)),
                    percentile_90d=round(100*sum(x<=iv for x in history)/len(history),1)
                    if iv and len(history)>=2052 else None, hours_90d=len(history),
                    rv_7d_pct=rounded(rv7), rv_30d_pct=rounded(rv30),
                    iv_minus_rv30_pp=rounded(iv-rv30 if iv and rv30 is not None else None),
                    move_pct={f"{n}d":rounded(iv*math.sqrt(n/365) if iv else None) for n in (1,3,7)},
                    options_ms=self.quote_time if curve else None,
                    curve={k:{name:rounded(v) for name,v in row.items()} for k,row in curve.items()},
                    source="Deribit BTC DVOL, estimated forward ATM and 25-delta put minus call; Binance BTCUSDT perp hourly RV")


def issues(data):
    result = []
    if data["dvol_pct"] is None:
        result.append("DVOL 分钟值缺失或过期")
    if data["hours_90d"] < 2160:
        result.append(f"90 日覆盖 {data['hours_90d']}/2160 小时")
    if data["change_24h_pp"] is None or data["change_7d_pp"] is None:
        result.append("整点变化缺失")
    if data["rv_30d_pct"] is None:
        result.append("Binance 小时线不足")
    if not data["curve"] or any(None in row.values() for row in data["curve"].values()):
        result.append("期权链过期或插值覆盖不足")
    skew = data["skew_30d"]
    if skew["percentile_90d"] is None or skew["hours_7d"] < 168:
        result.append(f"Skew 本机覆盖 7日 {skew['hours_7d']}/168、90日 {skew['hours_90d']}/2160 小时")
    if skew["change_24h_pp"] is None or skew["change_7d_pp"] is None:
        result.append("Skew 变化缺少当前值或对应历史快照")
    return result
