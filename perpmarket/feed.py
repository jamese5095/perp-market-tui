import asyncio
import fcntl
import json
import time
import uuid
from collections import deque
from dataclasses import dataclass, field

import aiohttp

from .data import save
from .hyperliquid import VENUE, WS, FIVE_MIN_MS, client, contract


@dataclass
class Feed:
    segment: str = ""
    status: str = "连接中"
    started: float = 0
    buys: float = 0
    sells: float = 0
    mark: float | None = None
    oracle: float | None = None
    oi: float | None = None
    rate: float | None = None
    day_pct: float | None = None
    day_quote_volume: float | None = None
    day_ts: float | None = None
    hours: int | None = None
    price_ts: float | None = None
    oi_ts: float | None = None
    trade_ts: float | None = None
    seen: set = field(default_factory=set)
    queue: deque = field(default_factory=deque)
    pending: dict = field(default_factory=dict)

    def reset(self):
        self.segment = uuid.uuid4().hex
        self.started = time.time()
        self.buys = self.sells = 0
        self.status = "等待行情"

    def trade(self, key, ts, volume, buy):
        if key in self.seen or ts < self.started - 1:
            return False
        if len(self.queue) >= 16384:
            self.seen.remove(self.queue.popleft())
        self.queue.append(key)
        self.seen.add(key)
        self.trade_ts = ts
        self.status = "在线"
        if buy:
            self.buys += volume
        else:
            self.sells += volume
        return True


async def stream(session, coin, state):
    symbol = contract(coin)
    delay = 1
    while True:
        try:
            async with session.ws_connect(WS) as ws:
                state.reset()
                for channel in ("trades", "activeAssetCtx"):
                    await ws.send_json(
                        {
                            "method": "subscribe",
                            "subscription": {"type": channel, "coin": symbol},
                        }
                    )
                last_message = time.monotonic()
                ping_at = last_message + 20
                while True:
                    now = time.monotonic()
                    if now >= ping_at:
                        await ws.send_json({"method": "ping"})
                        ping_at = now + 20
                    try:
                        msg = await ws.receive(timeout=max(0.1, ping_at - now))
                    except TimeoutError:
                        if time.monotonic() - last_message > 45:
                            raise ConnectionError("行情连接超时")
                        continue
                    last_message = time.monotonic()
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        raise ConnectionError("连接关闭")
                    packet = json.loads(msg.data)
                    channel = packet.get("channel")
                    data = packet.get("data")
                    if channel == "activeAssetCtx" and data["coin"] == symbol:
                        ctx = data["ctx"]
                        state.mark = float(ctx["markPx"])
                        state.oracle = float(ctx["oraclePx"])
                        state.oi = float(ctx["openInterest"])
                        state.rate = float(ctx["funding"])
                        state.hours = 1
                        previous = float(ctx["prevDayPx"])
                        state.day_pct = (
                            100 * (state.mark / previous - 1) if previous else None
                        )
                        state.day_quote_volume = float(ctx["dayNtlVlm"])
                        state.price_ts = state.oi_ts = state.day_ts = time.time()
                        state.status = "在线"
                        delay = 1
                    elif channel == "trades":
                        for trade in data:
                            if trade["coin"] != symbol or trade["side"] not in (
                                "A",
                                "B",
                            ):
                                continue
                            stamp = int(trade["time"])
                            volume = float(trade["sz"])
                            buy = trade["side"] == "B"
                            if state.trade(
                                (stamp, trade["tid"]), stamp / 1000, volume, buy
                            ):
                                bucket = stamp // FIVE_MIN_MS * FIVE_MIN_MS
                                stats = state.pending.setdefault(bucket, [0.0, 0.0, 0])
                                stats[0] += volume if buy else 0
                                stats[1] += volume
                                stats[2] += 1
                    if time.time() - max(state.started, state.price_ts or 0) > 75:
                        raise ConnectionError("行情上下文超时")
        except (
            aiohttp.ClientError,
            TimeoutError,
            ConnectionError,
            ValueError,
            KeyError,
            TypeError,
            OSError,
        ) as exc:
            state.status = "重连中 · " + type(exc).__name__
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)


def checkpoint(db, coin, state, ts):
    save(db, coin, {VENUE: state}, ts)
    if state.pending:
        with db:
            db.executemany(
                """insert into hyperliquid_flow values(?,?,?,?,?)
                on conflict(coin,ts) do update set buys=buys+excluded.buys,
                volume=volume+excluded.volume, trade_count=trade_count+excluded.trade_count""",
                [(coin, t, *values) for t, values in state.pending.items()],
            )
        state.pending.clear()


async def collect(db, coin, duration=None):
    filename = db.execute("pragma database_list").fetchone()[2]
    with open(filename + "." + coin + ".lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(coin + " 已有采集进程")
        state = Feed()
        async with client() as session:
            task = asyncio.create_task(stream(session, coin, state))
            until = time.monotonic() + duration if duration else float("inf")
            next_cleanup = 0
            try:
                while time.monotonic() < until:
                    if task.done():
                        task.result()
                    now = int(time.time())
                    checkpoint(db, coin, state, now)
                    if now >= next_cleanup:
                        with db:
                            db.execute(
                                "delete from sample where venue=? and ts<?",
                                (VENUE, now - 48 * 3600),
                            )
                            db.execute(
                                "delete from hyperliquid_flow where ts<?",
                                ((now - 48 * 3600) * 1000,),
                            )
                        next_cleanup = now + 3600
                    await asyncio.sleep(max(0.05, now + 1 - time.time()))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                state.status = "采集已停止"
                checkpoint(db, coin, state, int(time.time()))
