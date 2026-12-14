"""Observed fully filled USD-M forced orders and local stream coverage."""

import asyncio
import hashlib
import json
import math
import time
from dataclasses import dataclass
from uuid import uuid4

import aiohttp

from .comparison import FUTURES_SYMBOLS

ENDPOINT = "wss://fstream.binance.com/market/ws/!forceOrder@arr"
PERIODS = (("5m", 300), ("1h", 3600), ("24h", 86400))
SYMBOLS = {contract: coin for coin, contract in FUTURES_SYMBOLS.items()}


@dataclass(frozen=True)
class LiquidationWindow:
    long_usdt: float
    short_usdt: float
    count: int
    covered: float
    seconds: int


def parse_order(payload):
    if not isinstance(payload, dict):
        return None
    try:
        if payload["e"] != "forceOrder" or payload.get("st") not in (None, 1, "1"):
            return None
        order = payload["o"]
        if order.get("st") not in (None, 1, "1") or order["X"] != "FILLED":
            return None
        coin = SYMBOLS[order["s"]]
        side = {"SELL": "long", "BUY": "short"}[order["S"]]
        ts = int(order["T"]) / 1000
        qty, price = float(order["z"]), float(order["ap"])
    except (AttributeError, KeyError, ValueError, TypeError):
        return None
    amount = qty * price
    if qty <= 0 or price <= 0 or not math.isfinite(amount):
        return None
    # No order id is published. Identical snapshots cannot be distinguished.
    fingerprint = hashlib.sha256(repr((coin, side, ts, qty, price)).encode()).hexdigest()
    return fingerprint, coin, ts, side, amount


def coverage_seconds(intervals, start, end):
    total = 0.0
    cursor = start
    for lo, hi in intervals:
        lo, hi = max(cursor, lo), min(end, hi)
        if hi > lo:
            total += hi - lo
            cursor = hi
    return total


class LiquidationFeed:
    def __init__(self, db):
        self.db = db
        self.status = "等待连接"
        self.refresh_after = 0
        self.windows = {}
        with db:
            db.execute("""create table if not exists binance_forced_orders (
                id text primary key, coin text not null, ts real not null,
                side text not null, notional real not null)""")
            db.execute("create index if not exists binance_forced_orders_time on binance_forced_orders(ts)")
            db.execute("""create table if not exists binance_forced_coverage (
                id text primary key, start real not null, end real not null)""")

    def observe(self, payload, now):
        event = parse_order(payload)
        if event and now - 48 * 3600 <= event[2] <= now + 5:
            with self.db:
                self.db.execute("insert or ignore into binance_forced_orders values(?,?,?,?,?)", event)

    def confirm_span(self, segment_id, start, end):
        with self.db:
            self.db.execute(
                """insert into binance_forced_coverage values(?,?,?)
                on conflict(id) do update set end=excluded.end""",
                (segment_id, start, end),
            )

    def refresh(self, now):
        if time.monotonic() < self.refresh_after:
            return
        self.refresh_after = time.monotonic() + 3
        coverage = self.db.execute(
            "select start,end from binance_forced_coverage where end>? and start<? order by start",
            (now - 86400, now),
        ).fetchall()
        start_5m, start_1h, start_24h = (now - span for _, span in PERIODS)
        rows = self.db.execute("""
            select coin, side,
                sum(case when ts>? then notional else 0 end), count(case when ts>? then 1 end),
                sum(case when ts>? then notional else 0 end), count(case when ts>? then 1 end),
                sum(notional), count(*)
            from binance_forced_orders
            where ts>? and ts<=? group by coin,side
        """, (start_5m, start_5m, start_1h, start_1h, start_24h, now))
        sides = {(row[0], row[1]): tuple(row[2:]) for row in rows}
        for index, (label, duration) in enumerate(PERIODS):
            observed = coverage_seconds(coverage, now - duration, now)
            for coin in FUTURES_SYMBOLS:
                long = sides.get((coin, "long"), (0,) * 6)
                short = sides.get((coin, "short"), (0,) * 6)
                amount = index * 2
                self.windows[coin, label] = LiquidationWindow(
                    long[amount], short[amount], long[amount + 1] + short[amount + 1], observed, duration,
                )

    async def run(self, session):
        pause = 2
        purge_after = 0
        while True:
            delay = pause
            try:
                self.status = "连接中"
                async with session.ws_connect(ENDPOINT, autoping=False) as ws:
                    segment_id = uuid4().hex
                    span_start = last_confirmed = None
                    next_ping = 0
                    token = b""
                    while not ws.closed:
                        monotonic = time.monotonic()
                        if monotonic >= purge_after:
                            cutoff = time.time() - 48 * 3600
                            with self.db:
                                self.db.execute("delete from binance_forced_orders where ts<?", (cutoff,))
                                self.db.execute("delete from binance_forced_coverage where end<?", (cutoff,))
                            purge_after = monotonic + 3600
                        if monotonic >= next_ping:
                            if token:
                                raise ConnectionError("Binance liquidation heartbeat timeout")
                            token = uuid4().bytes
                            await ws.ping(token)
                            next_ping = monotonic + 8
                        try:
                            msg = await ws.receive(timeout=max(.1, next_ping - monotonic))
                        except TimeoutError:
                            continue
                        if msg.type is aiohttp.WSMsgType.PING:
                            await ws.pong(msg.data)
                        elif msg.type is aiohttp.WSMsgType.PONG and msg.data == token:
                            token = b""
                            now = time.time()
                            if last_confirmed is None or not 0 <= now - last_confirmed <= 16:
                                segment_id, span_start = uuid4().hex, now
                            else:
                                self.confirm_span(segment_id, span_start, now)
                            last_confirmed = now
                            self.status = "在线"
                            pause = delay = 2
                        elif msg.type is aiohttp.WSMsgType.TEXT:
                            try:
                                self.observe(json.loads(msg.data), time.time())
                            except json.JSONDecodeError:
                                continue
                        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
                self.status = "断开，重连中"
            except aiohttp.WSServerHandshakeError as exc:
                self.status = f"连接失败 HTTP {exc.status}"
                if exc.status in (403, 451):
                    delay = 300
            except (aiohttp.ClientError, OSError, TimeoutError):
                self.status = "断开，重连中"
            await asyncio.sleep(delay)
            pause = min(pause * 2, 60)
