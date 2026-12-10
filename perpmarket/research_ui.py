import asyncio
import math
import time
from datetime import datetime
from statistics import stdev
from zoneinfo import ZoneInfo

from html import unescape
from textual import work
from textual.screen import ModalScreen
from textual.containers import VerticalScroll
from textual.widgets import Static, Footer, Input, Button
from .structure import DAY, STEP, SPOT, client, get, stamp, fmt, change, coverage_text
from .hyperliquid import VENUE, candles


class Replay(ModalScreen):
    BINDINGS = [
        ("up", "move(-1)", "较新"),
        ("down", "move(1)", "较早"),
        ("enter", "inspect", "定位 K 线"),
        ("escape", "dismiss", "返回"),
    ]

    def __init__(self, history):
        super().__init__()
        self.h = history
        self.items = history.events()
        self.index = 0

    def compose(self):
        with VerticalScroll():
            yield Static(id="replay", markup=False)
        yield Footer()

    def on_mount(self):
        events = dict(self.items)
        zone = self.app.db.execute(
            "select low,high from watch_zone where coin=?", (self.h.coin,)
        ).fetchone()
        if zone:
            for t, b in self.h.perp.items():
                prev = self.h.perp.get(t - STEP)
                if (
                    prev
                    and t >= self.h.end - DAY
                    and (prev.c < zone[0] <= b.c or prev.c > zone[1] >= b.c)
                ):
                    events[t] = " · ".join(
                        filter(None, (events.get(t), "穿入当前手动区间（历史对照）"))
                    )
        self.items = sorted(events.items(), reverse=True)
        self.draw()

    def action_move(self, d):
        self.index = max(0, min(len(self.items) - 1, self.index + d))
        self.draw()

    def action_inspect(self):
        if self.items:
            from .chart import CandleScreen

            self.app.push_screen(
                CandleScreen(self.h.coin, "5m", self.h, self.items[self.index][0])
            )

    def draw(self):
        h = self.h
        coverage = sum(t in h.perp for t in range(h.end - DAY, h.end, STEP))
        oi = sum(
            t in h.oi and t + STEP in h.oi for t in range(h.end - DAY, h.end, STEP)
        )
        lines = [
            f"{h.coin}　24h 事件回放　截至 {stamp(h.end)}",
            f"Hyperliquid · 5m 已收盘　价格 {coverage}/288　前日以 UTC 为界",
            coverage_text(h),
            "强平：公开成交流无标记",
            "",
        ]
        for i in range(max(0, self.index - 3), min(len(self.items), self.index + 6)):
            t, label = self.items[i]
            lines.append(
                ("▸ " if i == self.index else "  ") + stamp(t + STEP) + "  " + label
            )
        if self.items:
            t, label = self.items[self.index]
            m = h.metrics(t + STEP, 1)
            lines += [
                "",
                f"当根 5m　价格 {fmt(m['px'])}　OI {fmt(m['oi'])}",
                f"主动买卖差（{h.coin}）　永续 {fmt(m['delta'],'')}　现货 {fmt(m['spotdelta'],'')}",
            ]
            if m["oi"] is not None and m["oi"] < 0 and m["delta"] is not None:
                lines += [
                    "候选解释　"
                    + (
                        "空头回补"
                        if m["delta"] > 0
                        else "多头退出" if m["delta"] < 0 else "存量仓位收缩"
                    )
                    + "可能参与，主动成交无法识别开平方向。",
                    "反证观察　若后续 OI 转增、现货同步走强或走弱，需检验新增需求或供给。",
                ]
            else:
                lines += [
                    "待检验　查看前后数根的 OI 和现货主动成交，判断变动是否持续。"
                ]
        else:
            lines += [
                (
                    "完整价格覆盖内未检出事件"
                    if coverage == 288 and oi == 288
                    else "已覆盖时段未检出事件；其余时段未知"
                )
            ]
        self.query_one("#replay", Static).update("\n".join(lines))


async def btc_weekly_bars(session):
    # Use seven complete UTC daily candles and the same Monday boundary as the prior view.
    week = 7 * DAY
    monday_offset = 4 * DAY  # 1970-01-05 00:00 UTC
    now = int(time.time() * 1000)
    end = (now - monday_offset) // week * week + monday_offset
    start = end - 110 * week
    days = {bar[0]: bar for bar in await candles(session, "BTC", "1d", start, end - 1)}
    weeks = []
    for t in range(start, end, week):
        group = [days.get(day) for day in range(t, t + week, DAY)]
        if not all(group):
            weeks.clear()
            continue
        weeks.append(
            [
                t,
                group[0][1],
                max(r[2] for r in group),
                min(r[3] for r in group),
                group[-1][4],
                sum(r[5] for r in group),
                t + week - 1,
            ]
        )
    return weeks


async def btc_context():
    async with client() as s:
        quotes = "https://query1.finance.yahoo.com/v8/finance/chart/"
        requests = [
            btc_weekly_bars(s),
            get(s, "https://www.coinboss.com/api/etf/flows", coin="BTC"),
            get(s, quotes + "IBIT", range="1mo", interval="5m", includePrePost="false"),
        ]
        tickers = {
            "Nasdaq Composite": "^IXIC",
            "美元指数": "DX-Y.NYB",
            "美国十年期收益率": "^TNX",
        }
        requests.extend(
            get(s, quotes + code, range="5d", interval="1d")
            for code in tickers.values()
        )
        requests.append(get(s, "https://www.federalreserve.gov/json/calendar.json"))
        week, flow, ibit, *macro = await asyncio.gather(
            *requests, return_exceptions=True
        )
        lines = ["BTC 背景　·　各数据源独立更新", ""]
        if isinstance(week, list):
            bars = [r for r in week if int(r[6]) < time.time() * 1000]
            reds = 0
            for r in reversed(bars):
                if float(r[4]) >= float(r[1]):
                    break
                reds += 1
            lines += (
                [
                    f"Hyperliquid 永续周线（周一 UTC）　截至 {stamp(bars[-1][6])}　连续 {reds} 根收阴　累计 {fmt(change(float(bars[-reds][1]),float(bars[-1][4])) if reds else 0)}"
                ]
                if bars
                else ["周线未覆盖"]
            )
            returns = [
                math.log(float(b[4]) / float(a[4])) for a, b in zip(bars, bars[1:])
            ]
            vols = [
                stdev(returns[i - 8 : i]) * math.sqrt(52)
                for i in range(8, len(returns) + 1)
            ]
            if vols:
                lines.append(
                    f"8周已实现波动率（年化） {vols[-1]:.1%}　历史 {len(vols)} 个周度样本中分位 {sum(v<=vols[-1] for v in vols)/len(vols):.0%}"
                )
        else:
            lines.append("周线数据不可用")
        if (
            isinstance(flow, dict)
            and flow.get("unit") == "million_usd"
            and (f := flow.get("latest"))
            and isinstance(f.get("flow"), (int, float))
        ):
            lines += [
                "",
                f"美国现货 BTC ETF 净流量　{f['date']}　{fmt(f['flow'],' 百万美元')}　CoinBoss",
            ]
        else:
            lines += ["", "ETF 净流量未覆盖 · CoinBoss"]
        try:
            data = ibit["chart"]["result"][0]
            east = ZoneInfo("America/New_York")
            now = time.time()
            sessions = data["meta"]["tradingPeriods"]
            if isinstance(sessions, dict):
                sessions = sessions["regular"]
            ends = [
                r["end"]
                for day in sessions
                for r in day
                if datetime.fromtimestamp(r["end"], east).weekday() == 4
                and r["end"] <= now
            ]
            end = max(ends)
            last, spot = await asyncio.gather(
                get(
                    s,
                    SPOT,
                    symbol="BTCUSDT",
                    interval="1m",
                    endTime=end * 1000 - 1,
                    limit=1,
                ),
                get(s, SPOT, symbol="BTCUSDT", interval="1m", limit=1),
            )
            if int(last[0][6]) + 1 != end * 1000:
                raise ValueError("gap")
            px = float(last[0][4])
            lines += [
                f"最近周五 IBIT 常规收盘　{stamp(end*1000)}（本地）　对应 BTC 现货 {px:,.2f} USDT",
                f"现货参考差 {fmt(change(px,float(spot[0][4])))}　Binance 现货 / Yahoo 常规交易时段",
            ]
        except (Exception,):
            lines.append("周五常规收盘参考价未覆盖")
        lines += ["", "宏观行情　Yahoo Finance · 最近报价"]
        for label, r in zip(tickers, macro):
            try:
                m = r["chart"]["result"][0]["meta"]
                lines.append(
                    f"{label}　{m['regularMarketPrice']:,.3f}{'%' if label.endswith('收益率') else ''}　{stamp(m['regularMarketTime']*1000)}"
                )
            except (TypeError, KeyError, IndexError):
                lines.append(label + "　未覆盖")
        lines += ["", "美联储 · 近期日程（美国东部时间）"]
        today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
        events = []
        if isinstance(macro[-1], dict):
            for item in macro[-1].get("events", []):
                day = str(item.get("days", "")).split("-")[0].strip()
                if not day.isdigit():
                    continue
                date = f"{item['month']}-{int(day):02}"
                if date >= today:
                    clock = item.get("time", "").replace(".", "").upper()
                    try:
                        scheduled = datetime.strptime(
                            date + " " + clock, "%Y-%m-%d %I:%M %p"
                        ).replace(tzinfo=ZoneInfo("America/New_York"))
                        if scheduled.timestamp() < time.time():
                            continue
                    except ValueError:
                        pass
                    events.append(
                        (date, item.get("time", ""), unescape(item.get("title", "")))
                    )
        lines.extend("　".join(e) for e in sorted(events, key=lambda e: e[0])[:5])
        if not events:
            lines.append("近期日程未覆盖")
        return "\n".join(lines)


class Context(ModalScreen):
    BINDINGS = [("escape", "dismiss", "返回")]

    def compose(self):
        with VerticalScroll():
            yield Static("正在读取 BTC 背景…", id="context", markup=False)
        yield Footer()

    def on_mount(self):
        self.refresh_context()

    @work(exclusive=True)
    async def refresh_context(self):
        self.query_one("#context", Static).update(await btc_context())


async def excursions(coin, direction, entry, start, end):
    """Extremes on complete minute bars inside the supplied holding interval."""
    low = high = entry
    async with client() as s:
        while start < end:
            batch_end = min(end, start + 1000 * 60000)
            bars = await candles(s, coin, "1m", start, batch_end - 1)
            if not bars:
                raise ValueError("区间缺少行情")
            for row in bars:
                if int(row[0]) != start or int(row[6]) + 1 > end:
                    raise ValueError("区间含缺口")
                low = min(low, float(row[3]))
                high = max(high, float(row[2]))
                start += 60000
    sign = 1 if direction == "多" else -1
    moves = [sign * change(entry, v) for v in (low, high)]
    return min(moves), max(moves)


class Journal(ModalScreen):
    BINDINGS = [("escape", "dismiss", "返回")]
    fields = (
        ("thesis", "开仓依据"),
        ("invalid", "失效条件或价位"),
        ("budget", "可承受亏损（金额及单位）"),
        ("exit_reason", "离场原因，持仓中可留空"),
        ("path", "可选：多/空 入场价 开仓时间 平仓时间（本地 YYYY-MM-DDTHH:MM）"),
        ("replace_id", "续写已有复盘时输入该条编号（留空新建）"),
    )

    def __init__(self, coin):
        super().__init__()
        self.coin = coin

    def compose(self):
        with VerticalScroll():
            yield Static(f"{self.coin} · 本地复盘")
            for key, label in self.fields:
                yield Input(placeholder=label, id=key)
            yield Button("保存复盘", id="save")
            yield Static(id="entries", markup=False)
        yield Footer()

    def on_mount(self):
        self.list_entries()

    def list_entries(self):
        entries = self.app.db.execute(
            "select j.*,p.mae,p.mfe,p.direction,p.entry,p.start,p.end,p.venue from journal j left join journal_path p using(id) where coin=? order by id desc limit 12",
            (self.coin,),
        )
        blocks = []
        for r in entries:
            text = f"#{r['id']}　{stamp(r['ts'])}　{r['thesis']}\n失效条件　{r['invalid']}　风险预算　{r['budget']}\n离场　{r['exit_reason'] or '持仓中'}"
            if r["entry"]:
                text += f"\n{r['direction']} · 入场 {r['entry']} · {stamp(r['start'])} 至 {stamp(r['end'])}　{r['venue']} 参考最大不利 {fmt(r['mae'])} / 有利 {fmt(r['mfe'])}"
            blocks.append(text)
        self.query_one("#entries", Static).update("\n\n".join(blocks) or "暂无记录")

    async def on_button_pressed(self):
        values = [self.query_one("#" + k, Input).value.strip() for k, _ in self.fields]
        path, edit = values[4:]
        if edit:
            row = self.app.db.execute(
                "select * from journal where id=? and coin=?", (edit, self.coin)
            ).fetchone()
            if not row:
                self.notify("编号与此合约不匹配")
                return
            for i, (k, _) in enumerate(self.fields[:4]):
                if not values[i]:
                    values[i] = row[k]
        if not all(values[:3]):
            self.notify("请填写依据、失效条件和风险预算")
            return
        route = None
        if path:
            try:
                side, px, opened, closed = path.split()
                px = float(px)
                start, end = [
                    int(datetime.strptime(x, "%Y-%m-%dT%H:%M").timestamp() * 1000)
                    for x in (opened, closed)
                ]
                if (
                    side not in ("多", "空")
                    or not math.isfinite(px)
                    or px <= 0
                    or not start < end <= time.time() * 1000
                ):
                    raise ValueError("检查方向、入场价和起止时间")
                self.query_one("#save", Button).disabled = True
                mae, mfe = await excursions(self.coin, side, px, start, end)
                route = (side, px, start, end, mae, mfe, VENUE)
            except Exception as exc:
                self.notify("路径未保存：" + str(exc))
                return
            finally:
                self.query_one("#save", Button).disabled = False
        with self.app.db:
            if edit:
                self.app.db.execute(
                    "update journal set thesis=?,invalid=?,budget=?,exit_reason=? where id=? and coin=?",
                    (*values[:4], edit, self.coin),
                )
                rowid = int(edit)
            else:
                rowid = self.app.db.execute(
                    "insert into journal(coin,ts,thesis,invalid,budget,exit_reason) values(?,?,?,?,?,?)",
                    (self.coin, int(time.time() * 1000), *values[:4]),
                ).lastrowid
            if route:
                self.app.db.execute(
                    "insert or replace into journal_path values(?,?,?,?,?,?,?,?)",
                    (rowid, *route),
                )
        for k, _ in self.fields:
            self.query_one("#" + k, Input).value = ""
        self.list_entries()
