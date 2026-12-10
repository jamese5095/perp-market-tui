import argparse
import asyncio
import json
from contextlib import closing
from datetime import datetime

from rich.console import Console

from .data import COINS, WINDOWS, database, snapshot
from .feed import collect
from .hyperliquid import VENUE, alias
from .ui import Terminal, panel


def main():
    parser = argparse.ArgumentParser(description="本地只读永续行情终端")
    parser.add_argument(
        "action",
        nargs="?",
        choices=["watch", "snapshot", "history", "collect"],
        default="watch",
    )
    parser.add_argument("coin", nargs="?", choices=COINS, type=alias, default="BTC")
    parser.add_argument(
        "--venue", choices=[VENUE, "Binance"], default=VENUE, help="历史与快照的数据源"
    )
    parser.add_argument("--window", choices=WINDOWS, default="5m")
    parser.add_argument("--json", action="store_true", help="结构化输出")
    parser.add_argument("--limit", type=int, default=10, help="历史分钟数 (1–1440)")
    parser.add_argument("--seconds", type=int, help="采集时长；默认持续运行")
    args = parser.parse_args()
    if args.seconds is not None and args.seconds <= 0 or not 1 <= args.limit <= 1440:
        parser.error("--seconds 必须大于零，--limit 须在 1–1440")
    if args.venue != VENUE and args.action in ("watch", "collect"):
        parser.error("--venue Binance 适用于 snapshot 和 history")
    with closing(database()) as db:
        if args.action == "watch":
            Terminal(db, args.coin, args.window).run()
            return
        if args.action == "collect":
            try:
                asyncio.run(collect(db, args.coin, args.seconds))
            except KeyboardInterrupt:
                pass
            except RuntimeError as exc:
                parser.exit(1, str(exc) + "\n")
            return
        if args.action == "snapshot":
            records = [snapshot(db, args.coin, args.window, venues=(args.venue,))]
        else:
            last = db.execute(
                "select max(ts) from sample where coin=? and venue=? and status='在线'",
                (args.coin, args.venue),
            ).fetchone()[0]
            records = []
            if last is not None:
                # Sample backwards from the last observation, including uncovered minutes.
                records = [
                    snapshot(
                        db, args.coin, args.window, last - i * 60, venues=(args.venue,)
                    )
                    for i in reversed(range(args.limit))
                ]
        if args.json:
            print(
                json.dumps(
                    records if args.action == "history" else records[0],
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            console = Console()
            if not records:
                console.print("暂无历史。运行 market 开始采集。")
            for record in records:
                console.print(
                    datetime.fromtimestamp(record["as_of_unix"]).isoformat(
                        timespec="seconds"
                    )
                )
                console.print(panel(record))


if __name__ == "__main__":
    main()
