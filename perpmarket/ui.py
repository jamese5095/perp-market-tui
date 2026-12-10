import asyncio
import sqlite3

from aiohttp import ClientConnectionError, ClientError, ClientPayloadError
import time
from datetime import datetime

from rich.segment import Segment
from rich.style import Style
from rich.table import Table
from rich.console import Group
from textual import events, work
from .structure import (
    load,
    client,
    STEP,
    fmt as metric,
    funding_text,
    coverage_text,
    stamp,
)
from .research_ui import Replay, Context, Journal
from .comparison import FUTURES_SYMBOLS, load_comparison
from .news import NewsService, read_api_key
from .market_analysis import analyze, available_news, make_evidence
from .analysis_ui import AnalysisPanel, AnalysisScreen, note_body
from .news_ui import NewsPanel, NewsScreen
from rich.text import Text
from textual.binding import Binding
from textual.filter import LineFilter
from textual.app import App, ComposeResult
from textual.containers import Container, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Footer, Input, Static

from .data import WATCHLIST, WINDOWS, COINS, snapshot
from .feed import collect
from .hyperliquid import VENUE, alias, book_snapshot
from .chart import CandleScreen


def fmt(value, digits=2, unit="", signed=False):
    if value is None:
        return "—"
    return format(value, ("+" if signed else "") + ",." + str(digits) + "f") + unit


def compact_number(value):
    if value is None:
        return "—"
    for threshold, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= threshold:
            return f"{value / threshold:.2f}{suffix}"
    return fmt(value, 2)


ASSET_NAMES = {"CRCL": "Circle", "XAU": "黄金", "CL": "WTI 原油", "NVDA": "英伟达"}


def signed_percent(value):
    color = (
        "#66d8ac"
        if value and value > 0
        else "#ff9298" if value and value < 0 else "#97aabd"
    )
    return Text(fmt(value, 2, "%", True), style=color)


def live_status(data, now):
    state = data["status"]
    if state == "在线":
        price_time = data.get("price_unix")
        if price_time is not None and now - price_time <= 15:
            return "在线", "#66d8ac"
        return "延迟", "#efbd72"
    if state.startswith("重连"):
        return "重连", "#efbd72"
    if state.startswith("采集已停止"):
        return "离线", "#97aabd"
    return "等待", "#97aabd"


def panel(data, details=False):
    table = Table(box=None, padding=(0, 2), leading=1)
    table.add_column(
        data["coin"] + " 永续 · " + data["window"], style="bold", min_width=20
    )
    for venue in data["venues"]:
        table.add_column(venue, justify="right", min_width=17, header_style="bold cyan")

    def row(label, render):
        table.add_row(label, *(render(v) for v in data["venues"].values()))

    def age(v, field):
        stamp = v.get(field)
        return "—" if stamp is None else f"{max(0,int(data['as_of_unix']-stamp))} 秒前"

    def price(v):
        return fmt(v.get("mark"), 2, " " + v["quote"])

    row("标记价格", price)
    row("价格变化", lambda v: fmt(v.get("price_change_pct"), 2, "%", True))
    table.add_section()
    row("未平仓量 · " + data["coin"], lambda v: fmt(v.get("oi")))
    row("持仓量变化", lambda v: fmt(v.get("oi_change_pct"), 2, "%", True))
    row("主动买入占比", lambda v: fmt(v.get("buy_share_pct"), 1, "%"))
    row("净主动买量 · " + data["coin"], lambda v: fmt(v.get("net_volume"), 3, "", True))
    row(
        "资金费率 / 周期",
        lambda v: fmt(v.get("funding_pct"), 5, "%")
        + " / "
        + (str(v["funding_hours"]) + "h" if v.get("funding_hours") else "—"),
    )
    table.add_section()
    row(
        "采集状态",
        lambda v: Text(
            v["status"], style="green" if v["status"] == "在线" else "yellow"
        ),
    )
    row(
        "窗口覆盖",
        lambda v: (
            "完整"
            if v["complete"]
            else f"{v.get('coverage_seconds',0)}/{WINDOWS[data['window']]} 秒"
        ),
    )
    row("标记价 / OI 更新", lambda v: age(v, "price_unix") + " / " + age(v, "oi_unix"))
    if details:
        row("费率 · 8h 简单折算", lambda v: fmt(v.get("funding_8h_simple_pct"), 5, "%"))
        row("最近成交", lambda v: age(v, "trade_unix"))
        row("主动买量 · " + data["coin"], lambda v: fmt(v.get("buy_volume"), 3))
        row("主动卖量 · " + data["coin"], lambda v: fmt(v.get("sell_volume"), 3))
    return table


def range_bar(bounds, digits=None):
    if bounds is None:
        return Text("—", "#97aabd")
    low, high, close = bounds
    position = round(8 * (close - low) / (high - low)) if high > low else 4
    bar = Text.assemble(
        ("━" * position, "#557085"), ("●", "#79d9df"), ("━" * (8 - position), "#557085")
    )
    if digits is not None:
        return Text.assemble((fmt(low, digits) + " ", "#97aabd"), bar, (" " + fmt(high, digits), "#97aabd"))
    return bar


class Search(ModalScreen):
    BINDINGS = [("escape", "dismiss", "返回")]

    def compose(self):
        yield Input(placeholder="输入标的代码，例如 BTC、XAU、NVDA", max_length=16)

    def on_mount(self):
        self.query_one(Input).focus()

    def on_input_submitted(self, event):
        symbol = alias(event.value)
        if symbol in COINS:
            self.dismiss(symbol)
        else:
            self.notify("支持 " + "、".join(COINS))


class WatchTable(Static):
    row_stride = 1

    def on_click(self, event: events.Click):
        offset = event.get_content_offset(self)
        if event.button != 1 or offset is None or offset.y < 1:
            return
        row = (offset.y - 1) // self.row_stride
        if row < len(self.app.symbols):
            self.app.select_symbol(self.app.symbols[row])


class Dashboard(Container):
    last_size = None

    def on_resize(self, event: events.Resize):
        if event.size != self.last_size:
            self.last_size = event.size
            self.app.call_after_refresh(self.app.refresh_panel)


class TerminalBlackAndWhite(LineFilter):
    plain_style = Style(
        color="#000000", bgcolor="#ffffff", bold=False, dim=False, reverse=False,
    )

    def apply(self, segments, background):
        return [
            segment if segment.control else Segment(
                segment.text, (segment.style or Style.null()) + self.plain_style
            )
            for segment in segments
        ]


class Terminal(App):
    CSS = """
    Screen { background: #101821; color: #dce8ee; }
    #top { height: auto; margin: 0 1; }
    #home-scroll { padding: 0 1; }
    #dashboard { height: auto; }
    #overview, #board, #analysis, #news { height: auto; padding: 0 1; background: #131f2a; }
    #overview { border-top: solid #345168; }
    #board, #analysis, #news { border-top: solid #345168; margin-top: 1; }
    #dashboard.short #board, #dashboard.short #analysis, #dashboard.short #news { margin-top: 0; }
    Search { align: center middle; background: #000000 70%; }
    Search Input { width: 42; }
    """
    BINDINGS = [
        ("up", "move(-1)", "上一行"),
        ("down", "move(1)", "下一行"),
        ("left", "step(-1)", "较短"),
        ("right", "step(1)", "较长"),
        Binding("pagedown", "scroll_home(1)", show=False),
        Binding("pageup", "scroll_home(-1)", show=False),
        ("slash", "search", "合约"),
        ("enter", "chart", "K线"),
        ("d", "details", "明细"),
        ("r", "replay", "回放"),
        ("b", "background", "BTC背景"),
        ("n", "news", "新闻"),
        ("g", "analyze", "DeepSeek 分析"),
        ("f", "analysis_details", "分析全文"),
        ("a", "all_news", "全部自选"),
        ("j", "journal", "复盘"),
        ("p", "toggle_plain", "黑白"),
        ("escape", "quit", "退出"),
    ]

    def __init__(self, db, coin, window):
        super().__init__()
        self.db, self.coin, self.window = db, coin, window
        self.details = False
        theme = self.db.execute(
            "select value from ui_preferences where name = 'visual_style'"
        ).fetchone()
        self.plain_filter = TerminalBlackAndWhite(enabled=theme is not None and theme[0] == "plain")
        self.collectors = {}
        self.symbols = list(WATCHLIST)
        if coin not in self.symbols:
            self.symbols.append(coin)
        self.histories = {}
        self.books = {}
        self.comparisons = {}
        self.comparison_retry = {}
        self.news_results = {}
        self.news_changed = asyncio.Event()
        self.news = NewsService(db)
        self.analysis_results = {}
        self.analysis_status = {}
        self.analysis_pending = set()

    def compose(self) -> ComposeResult:
        yield Static(id="top")
        with VerticalScroll(id="home-scroll", can_focus=False), Dashboard(
            id="dashboard"
        ):
            yield WatchTable(id="overview")
            yield Static(id="board")
            yield AnalysisPanel(id="analysis")
            yield NewsPanel(id="news")
        yield Footer()

    async def start_feed(self, coin):
        if coin not in self.symbols:
            self.symbols.append(coin)
        if coin not in self.collectors:
            self.collectors[coin] = asyncio.create_task(collect(self.db, coin))

    async def on_mount(self):
        selected = self.coin
        for coin in self.symbols:
            await self.start_feed(coin)
        self.coin = selected
        self.refresh_panel()
        self.set_interval(1, self.refresh_panel)
        self.backfill()
        self.watch_news()
        self.watch_book()
        self.watch_comparison()

    @work(group="backfill", exclusive=True)
    async def backfill(self):
        async with client() as session:
            while True:
                boundary = int(time.time() * 1000) // STEP * STEP
                coins = list(dict.fromkeys([self.coin, *self.symbols]))
                for coin in coins:
                    old = self.histories.get(coin)
                    if old and old.end == boundary and not old.errors:
                        continue
                    hist = await load(session, coin, self.db, old)
                    if hist.perp or old is None:
                        self.histories[coin] = hist
                await asyncio.sleep(30)

    @work(group="book", exclusive=True)
    async def watch_book(self):
        coin = self.coin
        async with client() as session:
            while True:
                try:
                    self.books[coin] = await book_snapshot(session, coin)
                except (ClientError, OSError, ValueError, KeyError, TypeError, TimeoutError):
                    pass
                await asyncio.sleep(5)

    @work(group="comparison", exclusive=True)
    async def watch_comparison(self):
        coin = self.coin
        if coin not in FUTURES_SYMBOLS:
            return
        async with client() as session:
            while True:
                end = int(time.time() * 1000) // STEP * STEP
                old = self.comparisons.get(coin)
                wait = self.comparison_retry.get(coin, 0) - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                    continue
                if old is None or old.end != end or old.unavailable or end not in old.oi:
                    result = await load_comparison(session, coin, end)
                    self.comparisons[coin] = result
                    self.comparison_retry[coin] = time.monotonic() + (300 if result.blocked else 45)
                else:
                    await asyncio.sleep(15)

    @work(group="news")
    async def watch_news(self):
        async with client() as session:
            while True:
                self.news_changed.clear()
                screen = self.screen
                if isinstance(screen, NewsScreen) and screen.coin is None:
                    coins = list(self.symbols)
                else:
                    coins = [screen.coin if isinstance(screen, NewsScreen) else self.coin]
                results = await asyncio.gather(*(self.news.load(session, coin) for coin in coins))
                self.news_results.update(zip(coins, results))
                if isinstance(self.screen, NewsScreen):
                    self.screen.update_news()
                else:
                    self.refresh_panel()
                try:
                    await asyncio.wait_for(self.news_changed.wait(), timeout=60)
                except TimeoutError:
                    pass

    def action_news(self):
        self.push_screen(NewsScreen(self.coin))
        self.news_changed.set()

    def action_all_news(self):
        self.push_screen(NewsScreen())
        self.news_changed.set()

    def action_replay(self):
        hist = self.histories.get(self.coin)
        if hist:
            self.push_screen(Replay(hist))
        else:
            self.notify("历史回补中")

    def action_background(self):
        self.push_screen(Context())

    def action_journal(self):
        self.push_screen(Journal(self.coin))

    def refresh_panel(self):
        if isinstance(self.screen, ModalScreen):
            return
        now = int(time.time())
        self.query_one("#dashboard", Dashboard).set_class(
            self.size.height <= 26, "short"
        )
        width = self.size.width
        current = {
            coin: history for coin, history in self.histories.items()
            if 0 <= now - history.end / 1000 < 600
        }
        changes = {coin: history.metrics(history.end, 12) for coin, history in current.items()}
        show_5m = width >= 100
        show_1h = width >= 65
        show_range = width >= 75
        show_oi = width >= 100 and any(m["oi"] is not None for m in changes.values())
        show_funding = width >= 90
        show_status = width >= 115
        roomy = self.size.height >= 45
        overview = self.query_one("#overview", WatchTable)
        overview.row_stride = 2 if roomy else 1
        table = Table(
            expand=True, box=None, padding=(0, 1),
            header_style="bold #97aabd",
        )
        columns = ["标的", "标记价"]
        if show_5m:
            columns.append("5m")
        if show_1h:
            columns.append("1h")
        columns += ["24h", "24h 成交额"]
        if show_oi:
            columns.append("OI 1h")
        if show_funding:
            columns.append("费率 / 1h")
        if show_range:
            columns.append("24h 区间")
        if show_status:
            columns.append("状态")
        for label in columns:
            table.add_column(
                label, justify="left" if label in ("标的", "状态") else "right",
                no_wrap=True,
            )
        online = 0
        for index, symbol in enumerate(self.symbols):
            if index and roomy:
                table.add_row(*[""] * len(columns))
            data = snapshot(self.db, symbol, self.window, now)
            venue = data["venues"][VENUE]
            selected = self.coin == symbol
            status, color = live_status(venue, now)
            task = self.collectors.get(symbol)
            if task and task.done() and not task.cancelled():
                error = task.exception()
                if error and not isinstance(error, RuntimeError):
                    status, color = "异常", "#ff9298"
            online += status == "在线"
            name = Text("▸ " if selected else "  ", "#79d9df")
            if not show_status:
                name.append("● " if status == "在线" else "○ ", color)
            name.append(symbol, "bold")
            hist = current.get(symbol)
            row = [name, fmt(venue.get("mark"), 3 if symbol in ("UNI", "HYPE") else 2)]
            if show_5m:
                row.append(signed_percent(hist.metrics(hist.end, 1)["px"] if hist else None))
            if show_1h:
                row.append(signed_percent(changes.get(symbol, {}).get("px")))
            row.extend((
                signed_percent(venue.get("day_change_pct")),
                compact_number(venue.get("day_quote_volume")),
            ))
            if show_oi:
                row.append(Text(fmt(changes.get(symbol, {}).get("oi"), 2, "%", True), "#c3cdd5"))
            if show_funding:
                rate = venue.get("funding_pct") if status == "在线" else None
                row.append(fmt(rate, 5, "%", True))
            if show_range:
                digits = (3 if symbol in ("UNI", "HYPE") else 2) if width >= 140 else None
                row.append(range_bar(hist.range_24h() if hist else None, digits))
            if show_status:
                row.append(Text(("● " if status == "在线" else "○ ") + status, color))
            table.add_row(*row, style="on #244050" if selected else "")
            if selected:
                self.query_one("#board", Static).update(
                    self.summary(data, venue, now, status, color)
                )

        overview.update(table)
        self.refresh_analysis()
        self.call_after_refresh(self.refresh_home_news)
        top = Table.grid(expand=True, padding=0)
        top.add_column()
        top.add_column(justify="right")
        top.add_row(
            Text(
                (
                    "Hyperliquid · 自选永续 · USD"
                    if self.size.width >= 53
                    else "Hyperliquid · USD"
                ),
                "bold #79d9df",
            ),
            Text(
                f"{online}/{len(self.symbols)} 在线  {datetime.now().strftime('%H:%M:%S')}",
                "#97aabd",
            ),
        )
        self.query_one("#top", Static).update(top)

    def action_analyze(self):
        coin = self.coin
        if coin in self.analysis_pending:
            return
        key = read_api_key("DEEPSEEK_API_KEY")
        if not key:
            self.analysis_status[coin] = "请在私有配置中填写 DEEPSEEK_API_KEY"
            self.refresh_analysis()
            return
        now = int(time.time())
        evidence = make_evidence(
            snapshot(self.db, coin, self.window, now), now, self.histories.get(coin),
            self.books.get(coin), self.comparisons.get(coin), self.news_results.get(coin),
        )
        if not any(field.startswith(("HL_", "BN_")) for field in evidence):
            self.analysis_status[coin] = "暂无可用行情，采集后按 G 重试"
            self.refresh_analysis()
            return
        self.analysis_pending.add(coin)
        self.analysis_status[coin] = "正在分析…"
        self.refresh_analysis()
        stories = available_news(now, self.news_results.get(coin))
        self.request_analysis(coin, key, now, evidence, stories)

    def action_analysis_details(self):
        if entry := self.analysis_results.get(self.coin):
            self.push_screen(AnalysisScreen(self.coin, entry))

    @work(group="analysis")
    async def request_analysis(self, coin, key, now, evidence, stories):
        entry = self.analysis_results.get(coin)
        previous = None
        if entry:
            prior_at, prior_result, prior_evidence, _, _ = entry
            previous = {
                "as_of_unix": prior_at,
                "judgment": prior_result["judgment"],
                "watch": prior_result["watch"],
                "evidence": {k: v for k, v in prior_evidence.items() if k.startswith(("HL_", "BN_"))},
            }
        try:
            async with client() as session:
                result = await analyze(session, key, coin, now, evidence, previous)
            cited = [stories[ref] for ref in result["evidence"] if ref in stories]
            self.analysis_results[coin] = (now, result, evidence, entry[0] if entry else None, cited)
            self.analysis_status.pop(coin, None)
        except ValueError as error:
            message = str(error)
            self.analysis_status[coin] = message if message.startswith("DeepSeek ") else "DeepSeek 响应无法解析"
        except TimeoutError:
            self.analysis_status[coin] = "DeepSeek 请求超时 · 按 G 重试"
        except (ClientConnectionError, ClientPayloadError, OSError):
            self.analysis_status[coin] = "DeepSeek 网络连接中断 · 按 G 重试"
        except (ClientError, IndexError, KeyError, TypeError, AttributeError):
            self.analysis_status[coin] = "DeepSeek 响应格式无法读取 · 按 G 重试"
        finally:
            self.analysis_pending.discard(coin)
        if not isinstance(self.screen, ModalScreen) and self.coin == coin:
            self.refresh_panel()

    def refresh_analysis(self):
        text = Text(f"DeepSeek 分析 · {self.coin}", "bold #79d9df")
        status = self.analysis_status.get(self.coin)
        entry = self.analysis_results.get(self.coin)
        if status:
            text.append("  ·  " + status, "#efbd72")
        elif not entry:
            text.append("  ·  G 手动分析", "#97aabd")
        if entry:
            captured_at, result, _, previous_at, stories = entry
            text.append("  ·  快照 " + datetime.fromtimestamp(captured_at).strftime("%m-%d %H:%M"), "#97aabd")
            if time.time() - captured_at > 900:
                text.append("  ·  已过 15 分钟", "#efbd72")
            text.append("  ·  F 全文", "#79d9df")
            if stories:
                text.append(f"  ·  {len(stories)} 条引用", "#97aabd")
            if self.size.width >= 100 and self.size.height >= 54:
                self.query_one("#analysis", Static).update(Group(text, Text(""), note_body(result, previous_at)))
                return
            text.append("\n" + result["judgment"], "#e6eef4")
        self.query_one("#analysis", Static).update(text)

    def refresh_home_news(self):
        if isinstance(self.screen, ModalScreen):
            return
        news = self.query_one("#news", NewsPanel)
        height = self.size.height
        expanded = self.size.width >= 100 and height >= 45
        cap = 3 if height < 30 else 6
        news.show_news(
            self.coin, self.news_results.get(self.coin),
            limit=8 if expanded else cap, home=True, expanded=expanded,
        )

    def summary(self, data, venue, now, status, color):
        symbol = data["coin"]
        title = Text(symbol, "bold #79d9df")
        if name := ASSET_NAMES.get(symbol):
            title.append("  " + name, "bold")
        title.append("  ·  " + status, color)
        oi_time = venue.get("oi_unix")
        oi = venue.get("oi") if oi_time is not None and now - oi_time <= 30 else None
        rate = venue.get("funding_pct") if status == "在线" else None
        live = Table.grid(expand=False, padding=(0, 3) if self.size.width >= 90 else (0, 1))
        live.add_column(ratio=1)
        live.add_column(ratio=1)
        oi_display = f"{compact_number(oi)} {symbol}" if oi is not None else "—"
        rate_display = fmt(rate, 5, "%", True) + " / 1h" if rate is not None else "—"
        compact = self.size.width >= 65
        mark, oracle = venue.get("mark"), venue.get("oracle")
        premium = (
            (mark / oracle - 1) * 100
            if status == "在线" and mark is not None and oracle
            else None
        )
        if compact:
            live.add_column(ratio=1)
        if compact:
            live.add_row(
                Text.assemble(("OI  ", "#97aabd"), (oi_display, "bold")),
                Text.assemble(("费率  ", "#97aabd"), (rate_display, "bold")),
                Text.assemble(("较预言机  ", "#97aabd"), signed_percent(premium)),
            )
        else:
            live.add_row(Text("未平仓量", "#97aabd"), Text("资金费率", "#97aabd"))
            live.add_row(Text(oi_display, "bold"), Text(rate_display, "bold"))
            live.add_row(Text("较预言机", "#97aabd"), signed_percent(premium))
        parts = [title, live]
        history = self.histories.get(symbol)
        if history:
            history.rate = rate / 100 if rate is not None else None
            history.next_funding = (
                (now // 3600 + 1) * 3600000 if rate is not None else None
            )
            if compact:
                title.append(f"  ·  收盘 {stamp(history.end)[-5:]}", "#97aabd")

            else:
                parts.append(
                    Text(
                        ("\n" if self.size.height > 25 else "")
                        + f"收盘结构 · {stamp(history.end)}",
                        "bold #97aabd",
                    )
                )
            parts.append(history.table())
            if self.details:
                parts.append(Text(coverage_text(history), "#97aabd"))
            if now - history.end / 1000 > 600:
                parts.append(Text("历史结构更新延迟", "#efbd72"))
            if history.errors:
                parts.append(Text("部分历史数据暂时不可用", "#efbd72"))
        else:
            parts.append(Text("正在读取收盘结构…", "#97aabd"))
        bounds = history.range_24h() if history and now - history.end / 1000 < 600 else None
        if bounds and (self.details or (self.size.height > 26 and self.size.width < 140)):
            lo, hi, close = bounds
            parts.append(Text(
                f"HL 24h 成交区间  {fmt(lo, 4)} – {fmt(hi, 4)}  ·  最近收盘 {fmt(close, 4)}",
                "#97aabd",
            ))
        book = self.books.get(symbol)
        if book and -2 <= now - book[0] <= 20:
            _, mid, spread, bid, ask, bid_limited, ask_limited = book
            parts.append(Text(
                f"HL 盘口  {spread:.1f} bp  ·  ±0.5% 买 "
                f"{'≥' if bid_limited else ''}${compact_number(bid)} / 卖 "
                f"{'≥' if ask_limited else ''}${compact_number(ask)}",
                "#97aabd",
            ))
            if self.details and oracle and status == "在线":
                parts.append(Text(
                    f"HL 中间价 {fmt(mid, 4)}  ·  较预言机 {fmt((mid / oracle - 1) * 100, 2, '%', True)}",
                    "#97aabd",
                ))
        if history and now - history.end / 1000 < 600:
            m = history.metrics(history.end, 12)
            bn = self.comparisons.get(symbol)
            flows = [("HL 永续", m["delta"]), ("BN 现货", m["spotdelta"])]
            if bn:
                flows.append(("BN 永续", bn.net_volume(history.end, 12)))
            flow = "  ·  ".join(
                f"{label} {fmt(val, 2, signed=True)}"
                for label, val in flows if val is not None
            )
            if flow and not self.details and self.size.height > 26:
                parts.append(Text(f"1h 净主动量 ({symbol})  {flow}", "#97aabd"))
            if self.details:
                self.append_flow_windows(parts, history, bn, symbol)
        if symbol in FUTURES_SYMBOLS:
            bn = self.comparisons.get(symbol)
            if self.details or (self.size.height >= 30 and bn and (bn.ratios or bn.oi)):
                parts.extend(self.positioning(symbol, now))
        if self.details:
            if history:
                parts.append(Text(funding_text(history), "#97aabd"))
                if symbol == "BTC":
                    parts.append(
                        Text(
                            "永续 / Binance 现货参考价差  "
                            + metric(history.metrics(history.end, 1)["basis"]),
                            "#97aabd",
                        )
                    )
            parts.append(panel(data, True))
        return Group(*parts)

    def append_flow_windows(self, parts, history, bn, symbol):
        rows = {
            "HL 永续": [history.metrics(history.end, bins)["delta"] for bins in (1, 12, 288)],
            "BN 现货": [history.metrics(history.end, bins)["spotdelta"] for bins in (1, 12, 288)],
        }
        if bn:
            rows["BN 永续"] = [bn.net_volume(history.end, bins) for bins in (1, 12, 288)]
        tab = Table(box=None, padding=(0, 1), header_style="bold #97aabd")
        tab.add_column(f"净主动量 ({symbol})")
        for label in ("5m", "1h", "24h"):
            tab.add_column(label, justify="right")
        for label, values in rows.items():
            if any(v is not None for v in values):
                tab.add_row(label, *(fmt(v, 2, signed=True) for v in values))
        if tab.row_count:
            parts.append(tab)

    def positioning(self, symbol, now):
        bn = self.comparisons.get(symbol)
        if bn is None:
            return [Text("BN 永续 · 正在读取", "#97aabd")]
        samples = [
            f"{name} {ratio:.2f} ({stamp(t)[-5:]})"
            for name, (t, ratio) in bn.ratios.items()
            if -5 <= now - t / 1000 < 900
        ]
        if bn.oi and -5 <= now - max(bn.oi) / 1000 < 900:
            oi = bn.oi_change(12)
            if oi is not None:
                samples.append(f"OI 1h {fmt(oi, 2, '%', True)} ({stamp(max(bn.oi))[-5:]})")
        if samples:
            return [Text("BN 永续多空比与持仓  ·  " + "  ·  ".join(samples), "#97aabd")]
        if bn.blocked:
            return [Text("BN 永续 · 当前网络的接口访问受限 (451)", "#efbd72")]
        return [Text("BN 永续 · 暂无近期持仓统计", "#97aabd")]

    def get_line_filters(self):
        filters = super().get_line_filters()
        if self.plain_filter.enabled:
            return [*filters, self.plain_filter]
        return filters

    def action_toggle_plain(self):
        enabled = not self.plain_filter.enabled
        try:
            with self.db:
                self.db.execute(
                    "insert or replace into ui_preferences(name, value) values('visual_style', ?)",
                    ("plain" if enabled else "color",),
                )
        except sqlite3.Error:
            self.notify("视觉风格无法保存", severity="error")
            return
        self.plain_filter.enabled = enabled
        self.refresh()

    def action_scroll_home(self, direction):
        scroll = self.query_one("#home-scroll", VerticalScroll)
        if direction > 0:
            scroll.scroll_page_down(animate=False)
        else:
            scroll.scroll_page_up(animate=False)

    def select_symbol(self, symbol):
        changed = symbol != self.coin
        self.coin = symbol
        if changed:
            self.watch_book()
            self.watch_comparison()
        self.news_changed.set()
        self.refresh_panel()

    def action_move(self, delta):
        self.select_symbol(
            self.symbols[(self.symbols.index(self.coin) + delta) % len(self.symbols)]
        )

    def action_step(self, delta):
        keys = list(WINDOWS)
        self.window = keys[(keys.index(self.window) + delta) % len(keys)]
        self.refresh_panel()

    def action_chart(self):
        self.push_screen(
            CandleScreen(self.coin, self.window, self.histories.get(self.coin))
        )

    def action_details(self):
        self.details = not self.details
        self.refresh_panel()

    def action_search(self):
        async def selected(symbol):
            if symbol and symbol != self.coin:
                await self.start_feed(symbol)
                self.select_symbol(symbol)

        self.push_screen(Search(), selected)

    async def on_unmount(self):
        for task in self.collectors.values():
            task.cancel()
        await asyncio.gather(*self.collectors.values(), return_exceptions=True)
