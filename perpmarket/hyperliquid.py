"""Public Hyperliquid REST calls shared by collection, charts, and history."""

import ssl
import time

import aiohttp
import certifi

VENUE = "Hyperliquid"
FIVE_MIN_MS = 300_000
INFO = "https://api.hyperliquid.xyz/info"
WS = "wss://api.hyperliquid.xyz/ws"
CONTRACTS = {"XAU": "xyz:GOLD", "CL": "xyz:CL", "CRCL": "xyz:CRCL", "NVDA": "xyz:NVDA"}


def contract(coin):
    return CONTRACTS.get(coin, coin)


def alias(symbol):
    code = symbol.strip().upper()
    return next(
        (name for name, actual in CONTRACTS.items() if actual.upper() == code), code
    )


def client():
    return aiohttp.ClientSession(
        trust_env=True,
        connector=aiohttp.TCPConnector(
            ssl=ssl.create_default_context(cafile=certifi.where())
        ),
        timeout=aiohttp.ClientTimeout(total=14),
        headers={"User-Agent": "Mozilla/5.0 (market terminal)"},
    )


async def info(session, kind, **params):
    async with session.post(INFO, json={"type": kind, **params}) as response:
        response.raise_for_status()
        return await response.json()


async def candles(session, coin, interval, start, end=None):
    rows = await info(
        session,
        "candleSnapshot",
        req={
            "coin": contract(coin),
            "interval": interval,
            "startTime": start,
            "endTime": int(time.time() * 1000) if end is None else end,
        },
    )
    return sorted(
        (
            (
                int(r["t"]),
                float(r["o"]),
                float(r["h"]),
                float(r["l"]),
                float(r["c"]),
                float(r["v"]),
                int(r["T"]),
                int(r["n"]),
            )
            for r in rows
        )
    )


async def funding_history(session, coin, start, end):
    values = []
    while start <= end:
        rows = await info(
            session, "fundingHistory", coin=contract(coin), startTime=start, endTime=end
        )
        values.extend(float(row["fundingRate"]) for row in rows)
        if len(rows) < 500:
            break
        next_start = int(rows[-1]["time"]) + 1
        if next_start <= start:
            raise ValueError("funding history cursor did not advance")
        start = next_start
    return values


async def book_snapshot(session, coin):
    book = await info(session, "l2Book", coin=contract(coin))
    bids, asks = [
        [(float(row["px"]), float(row["sz"])) for row in side]
        for side in book["levels"]
    ]
    if not bids or not asks or not 0 < bids[0][0] < asks[0][0]:
        raise ValueError("two-sided book unavailable")
    bid, ask = bids[0][0], asks[0][0]
    mid = (bid + ask) / 2
    lower, upper = mid * 0.995, mid * 1.005
    bid_depth = sum(px * size for px, size in bids if px >= lower)
    ask_depth = sum(px * size for px, size in asks if px <= upper)
    return (
        book["time"] / 1000, mid, (ask - bid) / mid * 10_000,
        bid_depth, ask_depth, bids[-1][0] >= lower, asks[-1][0] <= upper,
    )
