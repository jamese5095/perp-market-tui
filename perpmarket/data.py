"""Local one-second observations. A new segment invalidates windows across gaps."""

import os
import sqlite3
import time
from pathlib import Path

from .hyperliquid import VENUE, contract

VENUES = (VENUE,)
WINDOWS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}
WATCHLIST = ("BTC", "HYPE", "UNI", "NVDA", "CRCL", "XAU", "CL")
COINS = WATCHLIST + ("ETH", "SOL")


def database_path():
    return Path(
        os.environ.get(
            "MARKET_DB",
            Path.home() / "Library/Application Support/perp-market/history.sqlite3",
        )
    )


def database():
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("pragma journal_mode=wal")
    db.execute("""create table if not exists sample (
       coin text, venue text, ts integer, segment text, mark real, price_ts real,
       oi real, oi_ts real, rate real, hours integer, buys real, sells real,
       trade_ts real, started real, status text, primary key(coin,venue,ts)
    ) without rowid""")
    with db:
        db.execute("begin immediate")
        columns = {row[1] for row in db.execute("pragma table_info(sample)")}
        for column in ("day_pct", "day_ts", "day_quote_volume", "oracle"):
            if column not in columns:
                db.execute(f"alter table sample add column {column} real")
    db.execute(
        "create table if not exists liquidations(coin text,ts integer,side text,qty real,price real,primary key(coin,ts,side,qty,price)) without rowid"
    )
    db.execute(
        "create table if not exists journal(id integer primary key,coin text,ts integer,thesis text,invalid text,budget text,exit_reason text)"
    )
    db.execute(
        "create table if not exists journal_path(id integer primary key, direction text,entry real,start integer,end integer,mae real,mfe real)"
    )
    db.execute(
        "create table if not exists watch_zone(coin text primary key, low real, high real)"
    )
    db.execute("""create table if not exists hyperliquid_flow (
       coin text, ts integer, buys real, volume real, trade_count integer,
       primary key(coin,ts)
    ) without rowid""")
    with db:
        db.execute("begin immediate")
        columns = {row[1] for row in db.execute("pragma table_info(journal_path)")}
        if "venue" not in columns:
            db.execute(
                "alter table journal_path add column venue text default 'Binance'"
            )
    db.execute(
        "create table if not exists ui_preferences(name text primary key, value text not null)"
    )
    return db


def save(db, coin, states, ts):
    with db:
        for venue, s in states.items():
            db.execute(
                """insert or replace into sample (
                    coin, venue, ts, segment, mark, price_ts, oi, oi_ts, rate,
                    hours, buys, sells, trade_ts, started, status, day_pct,
                    day_ts, day_quote_volume, oracle
                ) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    coin,
                    venue,
                    ts,
                    s.segment,
                    s.mark,
                    s.price_ts,
                    s.oi,
                    s.oi_ts,
                    s.rate,
                    s.hours,
                    s.buys,
                    s.sells,
                    s.trade_ts,
                    s.started,
                    s.status,
                    s.day_pct,
                    s.day_ts,
                    s.day_quote_volume,
                    s.oracle,
                ),
            )


def snapshot(db, coin, window, end=None, venues=VENUES):
    end = int(time.time()) if end is None else int(end)
    seconds = WINDOWS[window]
    result = {"coin": coin, "as_of_unix": end, "window": window, "venues": {}}
    for venue in venues:

        def at(t):
            return db.execute(
                "select * from sample where coin=? and venue=? and ts<=? order by ts desc limit 1",
                (coin, venue, t),
            ).fetchone()

        row = at(end)
        item = {
            "status": "尚无记录",
            "quote": "USD" if venue == VENUE else "USDT",
            "contract": contract(coin) if venue == VENUE else coin + "USDT",
            "volume_unit": coin,
            "complete": False,
        }
        result["venues"][venue] = item
        if row is None:
            continue
        base = at(end - seconds)
        current = end - row["ts"] <= 3
        ready = bool(
            current
            and row["status"] == "在线"
            and base
            and base["segment"] == row["segment"]
            and base["status"] == "在线"
            and end - seconds - base["ts"] <= 2
        )

        def fresh(r, field, limit):
            return r[field] is not None and -2 <= r["ts"] - r[field] <= limit

        def change(field, stamp, limit):
            if (
                ready
                and fresh(row, stamp, limit)
                and fresh(base, stamp, limit)
                and base[field]
            ):
                return 100 * (row[field] / base[field] - 1)

        buy = row["buys"] - base["buys"] if ready else None
        sell = row["sells"] - base["sells"] if ready else None
        day_fresh = fresh(row, "day_ts", 120) and end - row["day_ts"] <= 120
        item.update(
            status=row["status"] if current else "采集已停止 / 过期",
            day_change_pct=row["day_pct"] if day_fresh else None,
            day_quote_volume=row["day_quote_volume"] if day_fresh else None,
            observation_unix=row["ts"],
            mark=row["mark"],
            oracle=row["oracle"],
            price_unix=row["price_ts"],
            oi=row["oi"],
            oi_unix=row["oi_ts"],
            trade_unix=row["trade_ts"],
            funding_pct=None if row["rate"] is None else row["rate"] * 100,
            funding_hours=row["hours"],
            funding_8h_simple_pct=(
                row["rate"] * 800 / row["hours"]
                if row["hours"] and row["rate"] is not None
                else None
            ),
            coverage_seconds=(
                min(seconds, max(0, int(row["ts"] - row["started"])))
                if current and row["status"] == "在线"
                else 0
            ),
            complete=ready,
            price_change_pct=change("mark", "price_ts", 12),
            oi_change_pct=change("oi", "oi_ts", 45),
            buy_volume=buy,
            sell_volume=sell,
            net_volume=buy - sell if ready else None,
            buy_share_pct=100 * buy / (buy + sell) if ready and buy + sell else None,
        )
    return result
