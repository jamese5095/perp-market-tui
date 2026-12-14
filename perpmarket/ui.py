import asyncio
from collections import deque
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
    get,
    client,
    DAY,
    STEP,
    SPOT_COINS,
    Bar,
    History,
    change,
    stamp,
)
from .research_ui import Replay, Journal, fed_events
from .comparison import (
    FUTURES_SYMBOLS, futures_candles, futures_oi_samples, futures_snapshot,
    futures_watchlist, load_comparison, observed_funding_interval,
)
from .market_view import daily_baseline, price_ranges, selected_structure_history
from .market_view import PERIODS, matrix, range_distances, relative_volume, watch_signal
from .depth_history import summarize_depth
from .liquidations import LiquidationFeed, PERIODS as LIQUIDATION_PERIODS
from .news import NewsService, read_api_key, combine_news
from .market_analysis import INSTRUCTIONS, analyze, available_news, make_binance_evidence
from .analysis_ui import AnalysisPanel, AnalysisScreen, note_body
from .news_ui import NewsPanel, news_heading
from rich.text import Text
from textual.binding import Binding
from textual.filter import LineFilter
from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Footer, Input, OptionList, Static

from .data import WATCHLIST, WINDOWS, COINS, snapshot
from .feed import collect
from .hyperliquid import VENUE, alias, book_snapshot
from .chart import CandleScreen
from .pages import MainPage, Navigation, Control, EventsPage, ReviewPage, Reading, VIEWS, FOCUS
from .btc_ui import CASES
from .volatility_ui import study as volatility_study
from .volatility import Volatility
from .volatility_ui import summary as volatility_summary
from .trend import PERIODS as TREND_PERIODS, TrendPlot, load_trend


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


SORT_FIELDS = ("自选顺序", "24h 涨跌幅度", "1h 涨跌幅度", "1h OI 变化幅度", "24h 成交额", "异动优先")
ASSET_SPLIT_WIDTH = 170


class WatchSort(ModalScreen):
    BINDINGS = [("escape", "dismiss", "返回")]
    DEFAULT_CSS = """
    WatchSort { align: center middle; background: #000000 65%; }
    WatchSort OptionList { width: 36; height: auto; }
    """

    def compose(self):
        yield OptionList(*SORT_FIELDS)

    def on_option_list_option_selected(self, event):
        self.dismiss(event.option_index)


class WatchTable(Static):
    row_stride = 1

    def on_click(self, event: events.Click):
        offset = event.get_content_offset(self)
        if event.button != 1 or offset is None or offset.y < 1:
            return
        row = (offset.y - 1) // self.row_stride
        if (offset.y - 1) % self.row_stride == 0 and row < len(self.app.watchlist_order):
            self.app.select_symbol(self.app.watchlist_order[row])
            if event.chain == 2:
                self.app.action_open_asset()


class WatchlistScreen(MainPage):
    number = 1
    BINDINGS = [
        ("up", "app.move(-1)", "上一行"),
        ("down", "app.move(1)", "下一行"),
        ("enter", "app.open_asset", "查看标的"),
        ("s", "app.sort_watchlist", "排序"),
        ("escape", "app.quit", "退出"),
    ]

    def compose(self) -> ComposeResult:
        yield Navigation()
        yield Static(id="top")
        with VerticalScroll(id="watch-scroll", can_focus=False):
            yield Static(id="watch-title")
            yield WatchTable(id="overview")
            yield Static(id="market-context")
        yield Footer()

    def on_screen_resume(self):
        self.call_after_refresh(self.app.refresh_panel)

    def on_resize(self):
        self.call_after_refresh(self.app.refresh_panel)


class Dashboard(Container):
    last_size = None

    def on_resize(self, event: events.Resize):
        if event.size != self.last_size:
            self.last_size = event.size
            self.app.call_after_refresh(self.app.refresh_panel)


class AssetScreen(MainPage):
    number = 2
    region_index = 0
    view = 0
    AUTO_FOCUS = ""
    BINDINGS = [
        ("enter", "app.chart", "K线"),
        ("d", "app.details", "数据状态"),
        ("g", "app.analyze", "AI分析"),
        ("f", "app.analysis_details", "分析全文"),
        ("n", "app.news", "新闻"),
        ("u", "app.refresh_news", "刷新新闻"),
        ("r", "app.replay", "回放"),
        ("j", "app.journal", "复盘"),
        Binding("up", "app.move(-1)", "上一标的", priority=True),
        Binding("down", "app.move(1)", "下一标的", priority=True),
        Binding("tab","region", "切换区域",priority=True),
        Binding("left", "app.step(-1)", priority=True, show=False),
        Binding("right", "app.step(1)", priority=True, show=False),
        Binding("pagedown", "app.scroll_home(1)", show=False),
        Binding("pageup", "app.scroll_home(-1)", show=False),
        Binding("shift+pagedown", "app.scroll_news(1)", show=False),
        Binding("shift+pageup", "app.scroll_news(-1)", show=False),
        ("escape", "app.page(1)", "返回自选"),
    ]

    trend_period = "24h"
    trend_vwap = trend_ma = False
    trend_spot = True

    def __init__(self):
        super().__init__()
        self.scroll_positions = {}
        self.last_coin = None
        self.trends = {}
        self.trend_request = None

    def compose(self) -> ComposeResult:
        yield Navigation()
        with VerticalScroll(id="home", can_focus=False):
            with Vertical(id="asset-left"):
                with Horizontal(id="asset-header"):
                    yield Static(id="asset-title")
                    yield Control("D 数据", "status-open")
                    yield Control("K  K线", "open-chart")
                yield Static(id="asset-quote")
                with Horizontal(id="view-tabs"):
                    for i,label in enumerate(VIEWS):
                        yield Control(label, f"view-{i}")
                    yield Static(id="region-hint")
                with VerticalScroll(id="home-scroll", can_focus=False), Dashboard(id="dashboard"):
                    yield Static(id="board")
                    with Horizontal(id="trend-header"):
                        yield Static("价格与持仓趋势", id="trend-title")
                        for period in TREND_PERIODS:
                            yield Control(period.upper(), f"trend-{period}")
                        yield Control("均线", "trend-ma")
                        yield Control("VWAP", "trend-vwap")
                        yield Control("现货", "trend-spot")
                    yield TrendPlot(id="trend-plot")
            with Vertical(id="sidebar"):
                with Horizontal(id="analysis-header"):
                    yield Static("AI分析", id="analysis-title")
                    yield Control("G 分析", "run-analysis")
                    yield Control("F 全文", "open-analysis")
                with VerticalScroll(id="analysis-scroll", can_focus=False):
                    yield AnalysisPanel(id="analysis")
                with Horizontal(id="side-news-header"):
                    yield Static(id="side-news-title")
                    yield Control("A 全部自选", "open-all-news")
                    yield Control("U 刷新", "refresh-news")
                with VerticalScroll(id="side-scroll", can_focus=False):
                    yield NewsPanel(id="side-news")
        yield Footer()

    def action_region(self):
        self.region_index = int(bool(self.region_index)) if self.app.size.width < ASSET_SPLIT_WIDTH else self.region_index
        if 130 <= self.app.size.width < ASSET_SPLIT_WIDTH:
            self.region_index = 1-self.region_index
            self.app.refresh_panel()
            self.query_one("#home").scroll_home(animate=False)
        elif self.app.size.width < ASSET_SPLIT_WIDTH:
            region = self.query_one("#sidebar" if not self.region_index else "#asset-header")
            self.query_one("#home").scroll_to_widget(region, animate=False, top=True)
            self.region_index = 1-self.region_index
        else:
            self.region_index = (self.region_index+1)%3
        self.app.refresh_panel()

    def change_view(self, index):
        if index == self.view and self.last_coin == self.app.coin:
            return
        selector = "#home-scroll" if self.app.size.width >= ASSET_SPLIT_WIDTH else "#home"
        scroll = self.query_one(selector)
        self.scroll_positions[self.last_coin,self.view] = scroll.scroll_y
        if self.last_coin != self.app.coin:
            self.query_one("#side-scroll").scroll_home(animate=False)
            self.query_one(NewsPanel).new_while_scrolling = False
        self.last_coin = self.app.coin
        self.view = index
        self.region_index = 0
        self.app.refresh_panel()
        self.call_after_refresh(scroll.scroll_to, y=self.scroll_positions.get((self.last_coin,index),0), animate=False)
        self.query_one("#analysis-scroll").scroll_home(animate=False)

    def refresh_trend(self, coin, now):
        self.query_one("#trend-header").display = self.view != 2
        plot = self.query_one(TrendPlot)
        plot.display = self.view != 2
        if self.view == 2:
            return
        plot.price_only = self.view == 0
        plot.separate_spot = self.view == 1
        interval, step, _ = TREND_PERIODS[self.trend_period]
        end = int(now * 1000) // step * step
        key = (coin, self.trend_period)
        saved = self.trends.get(key)
        self.query_one("#trend-title", Static).update(
            Text(("资金与仓位" if self.view else "价格趋势")+f" · {interval}", no_wrap=True, overflow="ellipsis"), layout=False)
        self.query_one(TrendPlot).show(
            saved[2] if saved else None, self.trend_vwap, self.trend_ma, self.trend_spot,
        )
        for period in TREND_PERIODS:
            button = self.query_one(f"#trend-{period}", Button)
            active = period == self.trend_period
            button.variant = "primary" if active else "default"
            button.label = ("▸" if active else "") + period.upper()
        spot_button = self.query_one("#trend-spot", Button)
        spot_button.display = self.view == 1 and coin in SPOT_COINS
        for button_id, label, enabled in (
            ("trend-ma", "均线", self.trend_ma),
            ("trend-vwap", "VWAP", self.trend_vwap),
            ("trend-spot", "现货", self.trend_spot),
        ):
            self.query_one(f"#{button_id}", Button).label = ("✓" if enabled else "") + label
        request = (*key, end)
        if self.trend_request != request and (
            saved is None or saved[0] != end or (saved[2].needs_retry and now - saved[1] >= 90)
        ):
            self.trend_request = request
            self.fetch_trend(*request)
        elif self.trend_request is not None and self.trend_request != request:
            self.workers.cancel_group(self, "asset-trend")
            self.trend_request = None

    @work(exclusive=True, group="asset-trend")
    async def fetch_trend(self, coin, period, end):
        async with client() as session:
            trend = await load_trend(session, coin, period, end)
        self.trends[coin, period] = (end, time.time(), trend)
        self.trend_request = None
        if self.app.screen is self:
            self.refresh_trend(self.app.coin, time.time())

    def on_screen_resume(self):
        self.call_after_refresh(self.app.refresh_panel)

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "open-chart":
            self.app.action_chart()
        elif event.button.id.startswith("view-"):
            self.change_view(int(event.button.id[-1]))
        elif event.button.id == "status-open":
            self.app.action_details()
        elif event.button.id == "run-analysis":
            self.app.action_analyze()
        elif event.button.id == "open-analysis":
            self.app.action_analysis_details()
        elif event.button.id == "trend-vwap":
            self.trend_vwap = not self.trend_vwap
            self.refresh_trend(self.app.coin, time.time())
        elif event.button.id == "trend-ma":
            self.trend_ma = not self.trend_ma
            self.refresh_trend(self.app.coin, time.time())
        elif event.button.id == "trend-spot":
            self.trend_spot = not self.trend_spot
            self.refresh_trend(self.app.coin, time.time())
        elif event.button.id in {f"trend-{period}" for period in TREND_PERIODS}:
            self.trend_period = event.button.id.removeprefix("trend-")
            self.refresh_trend(self.app.coin, time.time())
        elif event.button.id == "open-all-news":
            self.app.action_all_news()
        elif event.button.id == "refresh-news":
            self.app.action_refresh_news()


class TerminalBlackAndWhite(LineFilter):
    plain_style = Style(
        color="#000000", bgcolor="#ffffff", dim=False, reverse=False,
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
    Screen { background: #101820; color: #dce5ec; }
    #top, #asset-header { height: auto; margin: 0 1; padding: 0 1; background: #1a2a36; }
    #market-context { height: auto; padding: 1 2; margin-top: 1; border-top: solid #385268; }
    #view-tabs { height: 2; padding: 1 1 0 1; }
    #region-hint { width: 1fr; height: 1; color: #97aabd; text-align: right; }
    #home.ultra #asset-left { width: 68fr; }
    #home.ultra #sidebar { width: 32fr; }
    #home.split #sidebar { border-left: solid #385268; }
    #watch-scroll { height: 1fr;  padding: 0 1; }
    #asset-title { width: 1fr; height: auto; padding: 0 1; }
    #home { height: 1fr; }
    #asset-left, #home-scroll, #sidebar, #analysis-scroll, #side-scroll { height: auto; }
    #asset-left, #sidebar { width: 1fr; }
    #asset-header, #asset-quote { margin: 0; }
    #asset-quote { height: auto; padding: 0 1; background: #15232e; }
    #home-scroll, #sidebar { padding: 0 1; }
    #home.medium #sidebar { display: none; }
    #home.medium.show-info #sidebar { display: block; }
    #home.medium.show-info #asset-left { display: none; }
    #home.split { layout: horizontal; overflow: hidden hidden; }
    #home.split #asset-left { width: 65fr; height: 1fr; }
    #home.split #sidebar { width: 35fr; height: 1fr; }
    #home.split #home-scroll, #home.split #side-scroll { height: 1fr; }
    #home.split #analysis-scroll { max-height: 43%; }
    #home.split #sidebar.pending #analysis-scroll { max-height: 3; }
    #analysis-scroll, #side-scroll { background: #15232e; }
    #home.split #side-scroll, #home.split #analysis-scroll { scrollbar-size-vertical: 1; }
    #analysis-header, #side-news-header, #trend-header {
        height: 2; border-top: solid #385268; padding: 0 1; background: #1a2a36;
    }
    #open-chart, #analysis-header Button, #side-news-header Button, #trend-header Button {
        width: auto; min-width: 0; height: 1; padding: 0 1;
    }
    #analysis-title, #side-news-title, #trend-title { width: 1fr; height: 1; text-style: bold; }
    #open-analysis, #refresh-news { margin-left: 1; }
    #side-news-header, #trend-header { margin-top: 1; }
    #dashboard { height: auto; }
    #watch-title, #overview, #board, #analysis, #side-news, #data-status, #trend-plot {
        height: auto; padding: 0 1; background: #15232e;
    }
    #watch-title, #board { border-top: solid #385268; }
    #board { margin-top: 1; }
    #dashboard.short #board, #dashboard.short #trend-header { margin-top: 0; }
    Search { align: center middle; background: #000000 70%; }
    Search Input { width: 42; }
    """
    SCREENS = {"research": AssetScreen, "events": EventsPage, "review": ReviewPage}

    def __init__(self, db, coin, window):
        super().__init__()
        self.db, self.coin, self.window = db, coin, window
        self.event_scope = "current"
        self.weekly_lines = {}
        self.headlines_key = None
        self.headlines = []
        self.calendar = []
        theme = self.db.execute(
            "select value from ui_preferences where name = 'visual_style'"
        ).fetchone()
        self.plain_filter = TerminalBlackAndWhite(enabled=theme is not None and theme[0] == "plain")
        self.collectors = {}
        self.symbols = list(WATCHLIST)
        if coin not in self.symbols:
            self.symbols.append(coin)
        self.watchlist_order = list(self.symbols)
        self.watchlist_sort = 0
        self.watchlist_oi = {}
        self.funding_intervals = {}
        self.histories = {}
        self.books = {}
        self.comparisons = {}
        self.comparison_retry = {}
        self.watchlist_quotes = {}
        self.watchlist_history = {}
        self.watchlist_blocked = False
        self.range_days = {}
        self.futures_live = {}
        self.futures_live_retry = {}
        self.news_results = {}
        self.news_checked_at = {}
        self.news_changed = asyncio.Event()
        self.news_refresh_pending = False
        self.news_refresh_notice = ""
        self.news = NewsService(db)
        self.liquidations = LiquidationFeed(db)
        self.volatility = Volatility(db)
        self.depth_samples = {}
        self.analysis_results = {}
        self.analysis_status = {}
        self.analysis_pending = set()

    def get_default_screen(self):
        return WatchlistScreen(id="_default")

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
        self.watch_futures_live()
        self.watch_binance_quotes()
        self.watch_binance_ranges()
        self.watch_range_days()
        self.watch_liquidations()
        self.watch_volatility()
        self.watch_calendar()

    @work(group="calendar", exclusive=True)
    async def watch_calendar(self):
        async with client() as session:
            while True:
                try:
                    result = await get(session, "https://www.federalreserve.gov/json/calendar.json")
                    self.calendar = fed_events(result)
                except (ClientError, OSError, ValueError, TypeError, KeyError, TimeoutError):
                    self.calendar = ["日程暂不可用"]
                await asyncio.sleep(1800)

    @work(group="btc_volatility", exclusive=True)
    async def watch_volatility(self):
        async with client() as session:
            while True:
                await self.volatility.refresh(session)
                await asyncio.sleep(60)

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

    @work(group="futures_live", exclusive=True)
    async def watch_futures_live(self):
        coin = self.coin
        async with client() as session:
            while coin in FUTURES_SYMBOLS:
                wait = self.futures_live_retry.get(coin, 0) - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                result = await futures_snapshot(session, coin)
                self.futures_live[coin] = result
                for band, book in (("0.5%", result.book), ("0.1%", result.near_book)):
                    if book:
                        samples = self.depth_samples.setdefault((coin, band), deque(maxlen=72))
                        if not samples or book[0] > samples[-1][0]:
                            samples.append(book)
                if time.monotonic() >= self.funding_intervals.get(coin, (0, None))[0] and result.quote:
                    try:
                        hours = await observed_funding_interval(session, coin)
                    except (ClientError, OSError, ValueError, KeyError, TypeError, TimeoutError):
                        hours = None
                    self.funding_intervals[coin] = (time.monotonic() + (1800 if hours else 300), hours)
                self.futures_live_retry[coin] = time.monotonic() + (300 if result.blocked else 5)

    @work(group="liquidations", exclusive=True)
    async def watch_liquidations(self):
        async with client() as session:
            await self.liquidations.run(session)

    @work(group="binance_quotes", exclusive=True)
    async def watch_binance_quotes(self):
        async with client() as session:
            while True:
                quotes, self.watchlist_blocked = await futures_watchlist(session, self.symbols)
                for coin, quote in quotes.items():
                    self.watchlist_quotes.setdefault(coin, {}).update(quote)
                await asyncio.sleep(60 if self.watchlist_blocked else 10)

    @work(group="binance_ranges", exclusive=True)
    async def watch_binance_ranges(self):
        async with client() as session:
            while True:
                end = int(time.time() * 1000) // STEP * STEP
                symbols = [coin for coin in self.symbols if coin in FUTURES_SYMBOLS]
                requests = {}
                for coin in symbols:
                    if coin not in self.watchlist_history or self.watchlist_history[coin].end != end:
                        requests[coin, "bars"] = futures_candles(session, coin, "5m", limit=288, end=end)
                    hour = end//3600000*3600000
                    if self.weekly_lines.get(coin,(0,))[0] != hour:
                        requests[coin,"week"] = futures_candles(session,coin,"1h",limit=168,end=hour)
                    if end not in self.watchlist_oi.get(coin, {}):
                        requests[coin, "oi"] = futures_oi_samples(session, coin, end)
                results = await asyncio.gather(*requests.values(), return_exceptions=True)
                for (coin, kind), rows in zip(requests, results):
                    if kind == "week" and isinstance(rows,list) and rows:
                        closes = {r[0]:r[4] for r in rows if r[6] < hour}
                        if closes:
                            lo,hi = min(closes.values()), max(closes.values())
                            points = [closes.get(hour-(i*7+1)*3600000) for i in reversed(range(24))]
                            self.weekly_lines[coin] = (hour, "".join(
                                " " if px is None else "▁▂▃▄▅▆▇█"[round(7*(px-lo)/(hi-lo)) if hi>lo else 3]
                                for px in points))
                    elif kind == "oi" and isinstance(rows, dict):
                        self.watchlist_oi[coin] = rows
                    elif kind == "bars" and isinstance(rows, list) and rows:
                        bars = {t: Bar(t, o, h, l, c, v, None) for t, o, h, l, c, v, close in rows if close < end}
                        self.watchlist_history[coin] = History(coin, end, perp=bars)
                await asyncio.sleep(30)

    @work(group="range_days", exclusive=True)
    async def watch_range_days(self):
        coin = self.coin
        if coin not in FUTURES_SYMBOLS:
            return
        async with client() as session:
            while True:
                today = int(time.time() * 1000) // DAY * DAY
                cached = self.range_days.get(coin)
                if cached is None or cached[0] != today:
                    try:
                        rows = await futures_candles(session, coin, "1d", limit=90, end=today)
                    except (ClientError, OSError, ValueError, KeyError, TypeError, TimeoutError):
                        pass
                    else:
                        self.range_days[coin] = (today, {t: (lo, hi, volume) for t, _, hi, lo, _, volume, close in rows if close < today})
                await asyncio.sleep(60)

    def price_ranges(self, symbol, now):
        return price_ranges(self.watchlist_history.get(symbol), self.range_days.get(symbol), now)

    def daily_baseline(self, symbol, end):
        return daily_baseline(self.range_days.get(symbol), end)

    @work(group="news")
    async def watch_news(self):
        async with client() as session:
            while True:
                self.news_changed.clear()
                screen = self.screen
                if isinstance(screen, EventsPage) and screen.coin is None:
                    coins = list(self.symbols)
                else:
                    coins = [screen.coin if isinstance(screen, EventsPage) else self.coin]
                results = await asyncio.gather(*(self.news.load(session, coin) for coin in coins))
                self.news_results.update(zip(coins, results))
                self.news_checked_at.update(dict.fromkeys(coins, time.time()))
                if isinstance(self.screen, EventsPage):
                    self.screen.update_news()
                else:
                    self.refresh_panel()
                try:
                    await asyncio.wait_for(self.news_changed.wait(), timeout=60)
                except TimeoutError:
                    pass

    def action_refresh_news(self):
        if self.news_refresh_pending:
            self.notify("新闻正在刷新")
            return
        screen = self.screen
        coins = tuple(self.symbols) if isinstance(screen, EventsPage) and screen.coin is None else (
            screen.coin if isinstance(screen, EventsPage) else self.coin,
        )
        self.news_refresh_pending = True
        self.news_refresh_notice = "正在刷新"
        self.show_news_refresh()
        self.refresh_news_now(coins)

    def show_news_refresh(self):
        if isinstance(self.screen, EventsPage) and self.screen.query(NewsPanel):
            self.screen.update_news()
        else:
            self.refresh_panel()

    @work(group="manual_news", exclusive=True)
    async def refresh_news_now(self, coins):
        try:
            async with client() as session:
                replies = await asyncio.gather(
                    *(self.news.load(session, coin, force=True) for coin in coins),
                    return_exceptions=True,
                )
            errors = set()
            for coin, result in zip(coins, replies):
                if isinstance(result, Exception):
                    errors.add(f"{coin} 新闻读取失败")
                else:
                    self.news_results[coin] = result
                    self.news_checked_at[coin] = time.time()
                    errors.update(result.errors or result.unavailable)
            stamp_now = datetime.now().strftime("%H:%M:%S")
            if errors:
                self.news_refresh_notice = f"{stamp_now} 刷新有异常"
                self.notify("新闻刷新 · " + "、".join(sorted(errors)), severity="warning", timeout=8)
            else:
                self.news_refresh_notice = f"{stamp_now} 已刷新"
                self.notify("新闻已刷新")
        finally:
            self.news_refresh_pending = False
            if self.is_running:
                self.show_news_refresh()

    def action_page(self, number):
        if not isinstance(self.screen, MainPage):
            return
        if number == 1:
            if self.screen.number != 1:
                self.pop_screen()
            return
        target = self.get_screen(("research","events","review")[number-2])
        if number == 3:
            expected = self.coin if self.event_scope == "current" else None
            if target.coin != expected:
                target.selection = None
            target.coin = expected
            target.macro = self.event_scope == "macro"
            self.news_changed.set()
        if target is not self.screen:
            if self.screen.number == 1:
                self.push_screen(target)
            else:
                self.switch_screen(target)
        if number == 3:
            target.call_after_refresh(target.update_news)
            if target.macro:
                target.call_after_refresh(target.load_macro)

    def action_news(self):
        self.event_scope = "current"
        self.action_page(3)

    def action_all_news(self):
        self.event_scope = "all"
        self.action_page(3)

    def action_guide(self):
        lines = [Text("MARKET    使用指南", "bold #79d9df"), Text(""),
                 Text("1 自选市场    2 标的研究    3 事件叙事    4 交易复盘"),
                 Text("/ 搜索标的    K 全屏 K 线    P 切换黑白    Esc 关闭弹窗或返回自选"),
                 Text("研究页    ↑↓ 切换标的    ←→ 切换视图    Tab 切换滚动区    PgUp / PgDn 翻页"),
                 Text("G AI分析    F 全文    D 数据状态及明细    A 全部新闻    N 标的新闻    U 只刷新新闻"),
                 Text("B 宏观与日历    J 记录判断    R 历史回放"), Text(""),
                 Text("如何阅读波动率", "bold #79d9df"),
                 Text("RV 记录过去实现的波动。IV 反映期权对未来波动的定价。"),
                 Text("Skew 比较看跌与看涨 IV，正值表示下行保护较贵。期限结构对比不同到期时间。"),
                 Text("CVD 为累计主动买卖量差，OI 为未平仓量，两者都不能单独确认开仓方向。"),
                 Text(""), Text("参与者行为   ·   候选解释", "bold #79d9df")]
        for name, signal, explanation in CASES:
            lines.extend((Text(""), Text(f"{name}    {signal}", "bold"), Text(explanation)))
        self.push_screen(Reading(Group(*lines)))

    def action_replay(self):
        hist = self.histories.get(self.coin)
        if hist:
            self.push_screen(Replay(hist))
        else:
            self.notify("历史回补中")

    def action_background(self):
        self.event_scope = "macro"
        self.action_page(3)

    def action_journal(self):
        self.push_screen(Journal(self.coin))

    def action_sort_watchlist(self):
        def apply(selected):
            if selected is not None:
                self.watchlist_sort = selected
                self.refresh_panel()

        self.push_screen(WatchSort(), apply)

    def depth_movement(self, symbol, now):
        wide = summarize_depth(self.depth_samples.get((symbol, "0.5%"), ()), now)
        near = summarize_depth(self.depth_samples.get((symbol, "0.1%"), ()), now)
        if "total_change" in near and "total_change" not in wide:
            return "0.1%", near
        return ("0.5%", wide) if wide else ("0.1%", near)

    def watchlist_metrics(self, symbol, history, now):
        quote = self.watchlist_quotes.get(symbol, {})
        mark = quote.get("markPrice") if -5 <= now - quote.get("time", 0) / 1000 <= 35 else None
        ticker_fresh = -5 <= now - quote.get("closeTime", 0) / 1000 <= 90
        change_day = quote.get("priceChangePercent") if ticker_fresh else None
        turnover = quote.get("quoteVolume") if ticker_fresh else None
        hour = history.metrics(history.end, 12)["px"] if history else None
        oi = self.watchlist_oi.get(symbol, {})
        end = max(oi, default=0)
        oi_1h = change(oi.get(end - 12 * STEP), oi.get(end)) if 0 <= now - end / 1000 < 900 else None
        bounds = history.range_24h() if history else None
        rvol = relative_volume(history, 12) if history else None
        liquidations = self.liquidations.windows.get((symbol, "5m"))
        _, depth = self.depth_movement(symbol, now)
        signal = watch_signal(oi_1h, bounds, rvol, liquidations, depth.get("sustained_contraction", False))
        return mark, change_day, turnover, hour, oi_1h, bounds, signal

    def refresh_data_status(self, now):
        coin = self.coin
        status = Table.grid(padding=(0, 1), pad_edge=False)
        status.add_column(width=12, style="#95a5b5")
        status.add_column(no_wrap=True, overflow="ellipsis")
        status.add_column(justify="right", style="#95a5b5")

        def age(stamp):
            seconds = max(0, int(now - stamp))
            return f"{seconds}s 前" if seconds < 60 else f"{seconds // 60}m 前"

        quote = self.watchlist_quotes.get(coin, {})
        mark_time = quote.get("time", 0) / 1000
        mark_state = "实时" if -5 <= now - mark_time <= 35 else "过期" if mark_time else "待加载"
        status.add_row("标记价", mark_state, age(mark_time) if mark_time else "")

        history = self.selected_structure_history(coin, now)
        status.add_row("结构矩阵", "已收盘" if history else "暂无近期样本", age(history.end / 1000) if history else "")

        live = self.futures_live.get(coin)
        book = live.book if live else None
        book_state = "过期" if book else "待加载"
        if book and -5 <= now - book[0] <= 20:
            book_state = "±0.5% 档位受限" if book[4] or book[5] else "±0.5% 双边完整"
        elif live and live.blocked:
            book_state = "接口受限"
        status.add_row("盘口", book_state, age(book[0]) if book else "")

        window = self.liquidations.windows.get((coin, "5m"))
        local = f"5m 连接 {int(window.covered)}s" if window else ""
        status.add_row("清算流", self.liquidations.status, local)

        result = self.news_results.get(coin)
        checked = self.news_checked_at.get(coin)
        news_state = "待检查" if result is None else "部分来源不可用" if result.unavailable else "已检查"
        status.add_row("新闻", news_state, age(checked) if checked else "")
        if result and result.errors:
            for index, error in enumerate(result.errors):
                status.add_row("来源错误" if index == 0 else "", error, "")
        return Group(Text(f"{coin}  数据状态", "bold #76d2dc"), status)

    def refresh_panel(self):
        if not self.screen_stack:
            return
        now = time.time()
        screen = self.screen
        if not screen.is_mounted:
            return
        if isinstance(screen, MainPage) and screen.query("#nav-info"):
            screen.query_one(Navigation).refresh_info()
        if isinstance(screen, EventsPage):
            screen.refresh_related()
        elif isinstance(screen, WatchlistScreen) and screen.query("#overview"):
            self.refresh_watchlist(now)
        elif isinstance(screen, AssetScreen) and screen.query("#dashboard"):
            self.refresh_asset(now)

    def current_watchlist_metrics(self, symbol, now):
        history = self.watchlist_history.get(symbol)
        if history and not 0 <= now - history.end / 1000 < 600:
            history = None
        return self.watchlist_metrics(symbol, history, now)

    def refresh_watchlist(self, now):
        self.liquidations.refresh(now)
        data_by_symbol = {coin: self.current_watchlist_metrics(coin, now) for coin in self.symbols}
        self.watchlist_order = list(self.symbols)
        if self.watchlist_sort:
            def rank(coin):
                _, day, turnover, hour, oi, _, signal = data_by_symbol[coin]
                value = (day, hour, oi, turnover, signal[0])[self.watchlist_sort - 1]
                return value is None, -abs(value) if value is not None else 0
            self.watchlist_order.sort(key=rank)
        roomy = self.size.height >= 45
        overview = self.screen.query_one("#overview", WatchTable)
        overview.row_stride = 2 if roomy else 1
        rows = [(symbol, data_by_symbol[symbol]) for symbol in self.watchlist_order]
        overview.update(self.quote_table(rows, watchlist=True, roomy=roomy))
        watch_title = Text("自选行情", "bold #76d2dc")
        watch_title.append(f"   [S {SORT_FIELDS[self.watchlist_sort]}]", "#95a5b5")
        if self.size.width >= 66:
            watch_title.append("   Enter 或双击查看标的", "#95a5b5")
        self.screen.query_one("#watch-title", Static).update(watch_title)
        online = sum(row[0] is not None for row in data_by_symbol.values())
        top = Table.grid(expand=True, padding=0)
        top.add_column()
        top.add_column(justify="right")
        top.add_row(
            Text("Binance  ·  USDT 永续" if self.size.width >= 53 else "Binance · USDT", "bold #79d9df"),
            Text(
                ("接口受限 · " if self.watchlist_blocked else "")
                + f"{online}/{len(self.symbols)} 在线",
                "#97aabd",
            ),
        )
        self.screen.query_one("#top", Static).update(top)
        changes = [m[1] for m in data_by_symbol.values() if m[1] is not None]
        vol = self.volatility.snapshot(int(now*1000))
        active = [(m[4],coin) for coin,m in data_by_symbol.items() if m[4] is not None]
        flow = max(active, key=lambda pair:abs(pair[0])) if active else None
        breadth = [Text("市场概览    ·    24h", "bold #79d9df"), Text(""),
                   Text(f"上涨 {sum(x>0 for x in changes)}   下跌 {sum(x<0 for x in changes)}   "
                        f"覆盖 {len(changes)}/{len(self.symbols)}"),
                   Text("BTC DVOL     "+fmt(vol['dvol_pct'],2,'%')),
                   Text(f"OI 1h 最大变动    {flow[1]} {flow[0]:+.2f}%" if flow else "OI 1h 待更新")]
        calendar = [Text("美联储日程   ·   美东时间    B 详情","bold #79d9df"),Text("")]
        calendar.extend(Text(line) for line in self.calendar[:3] or ["日程待更新"])
        key = tuple((k,id(v)) for k,v in self.news_results.items())
        if key != self.headlines_key:
            self.headlines_key = key
            self.headlines = combine_news(self.news_results).items
        news = [Text("已加载自选动态    ·    A 全部事件", "bold #79d9df"),Text("")]
        for story in self.headlines[:6]:
            news.extend([Text(f"{story.headline.display_time()}   {' / '.join(story.assets)}    {story.source}", "#97aabd"),
                         Text(story.headline.title, no_wrap=True, overflow="ellipsis"), Text("")])
        if not self.headlines:
            news.append(Text("暂无报道"))
        grid = Table.grid(expand=True, padding=(0,4))
        left = Group(*breadth,Text(""),Text(""),*calendar)
        if self.size.width >= 115:
            grid.add_column(ratio=2)
            grid.add_column(ratio=3)
            grid.add_row(left,Group(*news))
        else:
            grid.add_row(Group(left,Text(""),*news))
        self.screen.query_one("#market-context", Static).update(grid)

    def quote_table(self, rows, *, watchlist=False, roomy=False, compact=False):
        width = self.size.width
        if compact and width >= ASSET_SPLIT_WIDTH:
            width = int(width*(.68 if width>=200 else .65))-5
        show_extras = width >= 90
        show_1h = width >= 65
        show_range = width >= 75
        table = Table(
            expand=not compact, box=None, padding=(0, 1),
            header_style="bold #95a5b5",
        )
        columns = ["标的", "标记价"]
        if show_1h:
            columns.append("1h")
        columns += ["24h", "24h 成交额"]
        if show_range:
            columns.append("24h 区间")
        spark = watchlist and width >= 145
        if spark:
            columns.append("7日走势")
        if show_extras:
            columns.extend(("OI 1h", "异动"))
        for label in columns:
            table.add_column(
                label, justify="left" if label == "标的" else "right",
                no_wrap=True,
            )
        for index, (symbol, metrics) in enumerate(rows):
            if index and roomy:
                table.add_row(*[""] * len(columns))
            mark, day, turnover, hour, oi, bounds, signal = metrics
            selected = watchlist and self.coin == symbol
            name = Text("▸ " if selected else "  " if watchlist else "", "#79d9df")
            name.append("● " if mark is not None else "○ ", "#66d8ac" if mark is not None else "#97aabd")
            name.append(symbol, "bold")
            row = [name, fmt(mark, 3 if symbol in ("UNI", "HYPE") else 2)]
            if show_1h:
                row.append(signed_percent(hour))
            row.extend((signed_percent(day), compact_number(turnover)))
            if show_range:
                digits = (3 if symbol in ("UNI", "HYPE") else 2) if width >= 140 else None
                row.append(range_bar(bounds, digits))
            if spark:
                cached = self.weekly_lines.get(symbol)
                row.append(cached[1] if cached and 0 <= time.time()-cached[0]/1000 < 7200 else "—")
            if show_extras:
                row.extend((fmt(oi, 2, "%", True), Text(signal[1] or "—", "#efbd72" if signal[0] else "#97aabd")))
            table.add_row(*row, style="on #244252" if selected else "")
        return table

    def refresh_asset(self, now):
        screen = self.screen
        self.liquidations.refresh(now)
        board = screen.query_one("#dashboard", Dashboard)
        board.set_class(self.size.height <= 26, "short")
        home = screen.query_one("#home", VerticalScroll)
        home.set_class(self.size.width >= ASSET_SPLIT_WIDTH, "split")
        home.set_class(self.size.width >= 200, "ultra")
        home.set_class(130 <= self.size.width < ASSET_SPLIT_WIDTH, "medium")
        home.set_class(bool(screen.region_index), "show-info")
        if screen.last_coin != self.coin:
            screen.change_view(screen.view if self.coin=="BTC" or screen.view!=2 else 0)
            return
        for i,label in enumerate(VIEWS):
            button = screen.query_one(f"#view-{i}", Control)
            button.display = i != 2 or self.coin=="BTC"
            button.set_class(screen.view==i, "chosen")
            button.label = ("▸ " if i==screen.view else "")+label
        focus = ("盘面","AI","新闻")[screen.region_index]
        if self.size.width < ASSET_SPLIT_WIDTH:
            focus = "返回盘面" if screen.region_index else "解读与新闻"
        screen.query_one("#region-hint",Static).update(f"← → 切换    Tab · {focus}" if self.size.width>=95 else "")
        title = Text(f"{self.coin} / USDT", "bold #79d9df", no_wrap=True, overflow="ellipsis")
        if self.size.width >= 56:
            title.append("   Binance 永续", "#97aabd")
        screen.query_one("#asset-title", Static).update(title)
        screen.query_one("#open-chart", Button).label = f"K  K线 · {self.window}"
        metrics = self.current_watchlist_metrics(self.coin, now)
        screen.query_one("#asset-quote", Static).update(self.quote_table([(self.coin, metrics)], compact=True))
        screen.refresh_trend(self.coin, now)
        structure = screen.query_one("#board", Static)
        width = structure.content_size.width or (
            self.size.width * 65 // 100 if self.size.width >= ASSET_SPLIT_WIDTH else self.size.width
        ) - 5
        if screen.view == 2:
            data = self.volatility.snapshot(int(now*1000))
            structure.update(volatility_study(self.volatility, data, metrics[0], width))
        else:
            structure.update(self.summary(self.coin, now, width=width, view=screen.view))
        self.refresh_analysis()
        self.refresh_home_news()

    def action_analyze(self):
        coin = self.coin
        tag = (coin, self.screen.view)
        if tag in self.analysis_pending:
            return
        key = read_api_key("DEEPSEEK_API_KEY")
        if not key:
            self.analysis_status[tag] = "请在私有配置中填写 DEEPSEEK_API_KEY"
            self.refresh_analysis()
            return
        now = int(time.time())
        history = self.selected_structure_history(coin, now)
        depth_band, depth_changes = self.depth_movement(coin, now)
        evidence = make_binance_evidence(
            now, history, self.futures_live.get(coin), self.news_results.get(coin),
            self.price_ranges(coin, now), self.funding_intervals.get(coin, (0, None))[1],
            self.daily_baseline(coin, history.end) if history else [],
            liquidation_windows={period: self.liquidations.windows.get((coin, period))
                                 for period, _ in LIQUIDATION_PERIODS},
            depth_changes={"band": depth_band, **depth_changes} if depth_changes else None,
        )
        comp = self.comparisons.get(coin)
        if comp and comp.ratios:
            ratios = {name: {"time_ms":ts, "ratio":ratio} for name,(ts,ratio) in comp.ratios.items()
                      if -5 <= now-ts/1000 <= 900}
            if ratios:
                evidence["BN_ratios"] = ratios
        if coin == "BTC":
            evidence["BTC_volatility"] = self.volatility.snapshot(int(now*1000))
        if not any(field.startswith(("HL_", "BN_")) for field in evidence) and not evidence.get("BTC_volatility",{}).get("dvol_pct"):
            self.analysis_status[tag] = "暂无可用行情，采集后按 G 重试"
            self.refresh_analysis()
            return
        self.analysis_pending.add(tag)
        self.analysis_status[tag] = "正在分析…"
        self.refresh_analysis()
        stories = available_news(now, self.news_results.get(coin))
        self.request_analysis(tag, key, now, evidence, stories)

    def action_analysis_details(self):
        if entry := self.analysis_results.get((self.coin,self.screen.view)):
            self.push_screen(AnalysisScreen(self.coin+" · "+VIEWS[self.screen.view], entry))

    @work(group="analysis")
    async def request_analysis(self, tag, key, now, evidence, stories):
        coin, view = tag
        entry = self.analysis_results.get(tag)
        previous = None
        if entry:
            prior_at, prior_result, prior_evidence, _, _ = entry
            previous = {
                "as_of_unix": prior_at,
                "judgment": prior_result["judgment"],
                "watch": prior_result["watch"],
                "evidence": {k: v for k, v in prior_evidence.items() if k.startswith("BN_")},
            }
        try:
            async with client() as session:
                result = await analyze(session, key, coin, now, evidence, previous,
                                       instructions=INSTRUCTIONS+"\n本次重点："+FOCUS[view])
            cited = [stories[ref] for ref in result["evidence"] if ref in stories]
            self.analysis_results[tag] = (now, result, evidence, entry[0] if entry else None, cited)
            self.analysis_status.pop(tag, None)
        except ValueError as error:
            message = str(error)
            self.analysis_status[tag] = message if message.startswith("DeepSeek ") else "DeepSeek 响应无法解析"
        except TimeoutError:
            self.analysis_status[tag] = "DeepSeek 请求超时 · 按 G 重试"
        except (ClientConnectionError, ClientPayloadError, OSError):
            self.analysis_status[tag] = "DeepSeek 网络连接中断 · 按 G 重试"
        except (ClientError, IndexError, KeyError, TypeError, AttributeError):
            self.analysis_status[tag] = "DeepSeek 响应格式无法读取 · 按 G 重试"
        finally:
            self.analysis_pending.discard(tag)
        if not isinstance(self.screen, ModalScreen) and self.coin == coin:
            self.refresh_panel()

    def refresh_analysis(self):
        screen = self.screen
        if not isinstance(screen, AssetScreen):
            return
        panel = screen.query_one("#analysis", Static)
        text = Text()
        status = self.analysis_status.get((self.coin,self.screen.view))
        entry = self.analysis_results.get((self.coin,self.screen.view))
        screen.query_one("#sidebar", Vertical).set_class(not entry, "pending")
        screen.query_one("#analysis-title", Static).update(
            Text(f"AI分析 · {VIEWS[screen.view]}", "bold #79d9df", no_wrap=True, overflow="ellipsis"))
        screen.query_one("#run-analysis", Button).label = "G 重新分析" if entry else "G 分析"
        screen.query_one("#open-analysis", Button).disabled = not entry
        if status:
            text.append(status, "#efbd72")
        elif not entry:
            text.append("按 G 分析当前盘面", "#97aabd")
        if entry:
            captured_at, result, _, previous_at, stories = entry
            text.append(("  ·  " if status else "") + "快照 " + datetime.fromtimestamp(captured_at).strftime("%m-%d %H:%M"), "#97aabd")
            if time.time() - captured_at > 900:
                text.append("  ·  已过 15 分钟", "#efbd72")
            text.append("  ·  F 引用" if stories else "  ·  F 单独阅读", "#79d9df")
            if stories:
                text.append(f"  ·  {len(stories)} 条引用", "#97aabd")
            panel.update(Group(text, Text(""), note_body(result, previous_at)))
            return
        panel.update(text)

    def refresh_home_news(self):
        if not isinstance(self.screen, AssetScreen) or not self.screen.query("#dashboard"):
            return
        side = self.size.width >= ASSET_SPLIT_WIDTH
        news = self.screen.query_one("#side-news", NewsPanel)
        scroll = self.screen.query_one("#side-scroll", VerticalScroll)
        result = self.news_results.get(self.coin)
        expanded = side or (self.size.width >= 100 and self.size.height >= 45)
        news.show_news(self.coin, result, home=True, expanded=expanded, show_header=False,
                       notice=self.news_refresh_notice, scroll=scroll if side else None)
        notice = self.news_refresh_notice
        if side and news.new_while_scrolling and scroll.scroll_y and not self.news_refresh_pending:
            notice = "有新消息"
        self.screen.query_one("#side-news-title", Static).update(
            news_heading(self.coin, result, notice=notice), layout=False,
        )

    @staticmethod
    def structure_value_rows():
        table = Table.grid(padding=(0, 1), pad_edge=False)
        table.add_column(width=14, no_wrap=True, style="bold #97aabd")
        table.add_column(width=12, justify="right", no_wrap=True)
        table.add_column(style="#97aabd")
        return table

    def selected_structure_history(self, symbol, now):
        return selected_structure_history(symbol, self.comparisons.get(symbol), self.histories.get(symbol), now)

    def liquidation_panel(self, symbol):
        title = Text("实际清算 · 已成交快照 · USDT", "bold #79d9df")
        status = self.liquidations.status
        title.append("   " + status, "#97aabd" if status == "在线" else "#efbd72")
        table = Table(box=None, padding=(0, 1), pad_edge=False, header_style="#97aabd")
        table.add_column("窗口", no_wrap=True)
        for label in ("多头", "空头", "记录", "连接覆盖"):
            table.add_column(label, justify="right", no_wrap=True)
        for label, _ in LIQUIDATION_PERIODS:
            record = self.liquidations.windows.get((symbol, label))
            if record is None or (record.covered == 0 and record.count == 0):
                table.add_row(label, "—", "—", "—", "0s · 0%")
                continue
            coverage = int(100 * record.covered / record.seconds)
            minutes, seconds = divmod(int(record.covered), 60)
            duration = f"{minutes}m{seconds:02d}s" if minutes else f"{seconds}s"
            table.add_row(
                label, compact_number(record.long_usdt) if record.long_usdt else "—",
                compact_number(record.short_usdt) if record.short_usdt else "—",
                str(record.count), f"{duration} · {coverage}%",
            )
        caption = Text("仅每合约每秒最大快照中的全成单。覆盖率为本机连接时长。", "#97aabd")
        return Group(title, table, caption)

    def summary(self, symbol, now, *, width, view=0):
        contract_code = FUTURES_SYMBOLS.get(symbol)
        title = Text(f"{symbol}  盘面结构", "bold #79d9df")
        if not contract_code:
            return Group(title, Text("没有对应的 Binance 永续合约", "#97aabd"))
        title = Text("资金结构" if view else "盘面摘要","bold #79d9df")
        comparison = self.comparisons.get(symbol)
        live = self.futures_live.get(symbol)
        quote = live.quote if live and live.quote and -5 <= now - live.quote[0] <= 20 else None
        book = live.book if live and live.book and -5 <= now - live.book[0] <= 20 else None
        history = self.selected_structure_history(symbol, now)
        blocked = bool((comparison and comparison.blocked) or (live and live.blocked))
        if blocked:
            title.append("   Binance 接口受限（451）", "#efbd72")
        wide = width >= 100
        gap = [Text("")] if self.size.height > 26 else []
        matrix_body = [Text("多周期结构", "bold #79d9df")]
        if history:
            age = max(0, int(now - history.end / 1000))
            title.append(f"   收盘 {stamp(history.end)[-5:]} · {age // 60}m前", "#97aabd")
            periods = PERIODS if width >= 68 else tuple(p for p in PERIODS if p[0] in ("5m", "1h", "24h"))
            windows = matrix(history, self.daily_baseline(symbol, history.end))
            table = Table(box=None, padding=(0, 1), pad_edge=False, header_style="#97aabd")
            table.add_column("指标", width=14, no_wrap=True, style="bold #97aabd")
            value_width = min(16, max(7, (width - 25) // len(periods)))
            for label, _ in periods:
                table.add_column(label, justify="right", no_wrap=True, min_width=value_width)
            fields = [("成交价变化", "return_pct"), ("OI 数量变化", "oi_pct"), ("永续成交差", "perp_delta_pct")]
            if symbol in SPOT_COINS:
                fields.append(("现货成交差", "spot_delta_pct"))
            fields.append(("相对成交量", "relative_volume"))
            for label, field in fields:
                values = [windows[period][field] for period, _ in periods]
                if field == "relative_volume":
                    rendered = ["—" if value is None else f"×{value:.2f}" for value in values]
                elif field == "oi_pct":
                    rendered = [fmt(value, 2, "%", True) for value in values]
                else:
                    rendered = [signed_percent(value) for value in values]
                table.add_row(label, *rendered)
            matrix_body.append(table)
            if symbol in SPOT_COINS:
                matrix_body.append(Text("现货成交差为 Binance 现货对照", "#97aabd"))
            previous = history.volume_qty(history.end - 12 * STEP, 12)
            latest = history.volume_qty(history.end, 12)
            if previous and latest is not None:
                matrix_body.append(Text(f"1h 成交量环比  ×{latest / previous:.2f}", "#97aabd"))
        else:
            status = "暂无近期收盘数据" if comparison or live else "正在加载 Binance 永续数据…"
            matrix_body.append(Text(status, "#97aabd"))

        if quote:
            rates = self.structure_value_rows()
            _, hours = self.funding_intervals.get(symbol, (0, None))
            suffix = f"最近间隔 {hours}h" if hours else "结算间隔待确认"
            rates.add_row("最近费率", fmt(quote[3], 5, "%", True), suffix)
            if quote[2] > 0:
                basis_bp = 10_000 * (quote[1] / quote[2] - 1)
                rates.add_row("标记较指数", fmt(basis_bp, 1, signed=True), "bp")

        heading = "永续盘口"
        liquidity = []
        if book:
            heading += f"  /  {max(0, int(now - book[0]))}s 前 · USDT"
            _, spread, bid, ask, bid_limited, ask_limited = book
            depth = self.structure_value_rows()
            depth.add_row("买卖价差", f"{spread:.1f}", "bp")
            bid_text = ("≥" if bid_limited else "") + compact_number(bid)
            ask_text = ("≥" if ask_limited else "") + compact_number(ask)
            depth.add_row("买盘深度", bid_text, "±0.5%")
            depth.add_row("卖盘深度", ask_text, "±0.5%")
            if not (bid_limited or ask_limited) and bid + ask > 0:
                depth.add_row("挂单不平衡", signed_percent(100 * (bid - ask) / (bid + ask)), "买 − 卖")
            band, movement = self.depth_movement(symbol, now)
            if "total_change" in movement:
                depth.add_row("1m 双边深度", signed_percent(movement["total_change"]), "±" + band)
                depth.add_row("1m 买 / 卖", fmt(movement.get("bid_change"), 1, "%", True),
                              fmt(movement.get("ask_change"), 1, "%", True))
            else:
                depth.add_row("1m 深度变化", "—", "覆盖不足")
            for label in ("1m", "5m"):
                if (imbalance := movement.get("imbalance_" + label)) is not None:
                    depth.add_row(f"{label} 均不平衡", signed_percent(imbalance), "±" + band)
            liquidity.append(depth)
        else:
            liquidity.append(Text("盘口已过期" if live and live.book else "盘口暂不可用", "#97aabd"))
        liquidity.insert(0, Text(heading, "bold #79d9df"))
        if quote:
            liquidity.extend((*gap, Text("资金费率与基差", "bold #79d9df"), rates))

        if view == 1:
            coverage = [self.liquidation_panel(symbol), *gap, *self.positioning(symbol, now)]
            parts = [title, *gap]
            if history:
                parts.extend([Text(f"未平仓量   {fmt(history.oi.get(history.end))} {symbol}", "bold"), *gap])
        else:
            parts = [title, *gap]
            ranges = self.price_ranges(symbol, now)
            bounds = self.current_watchlist_metrics(symbol,now)[5]
            if bounds or ranges:
                ranges = {24:(bounds,0), **ranges}
                parts.extend((Text("价格位置", "bold #79d9df"),
                              self.range_table(ranges, tuple(t for t in (24,7,30) if t in ranges),
                                               compact=width<80), *gap))
            parts.extend([*matrix_body,*gap])
            pressure = self.structure_value_rows()
            pressure.add_row("未平仓量", compact_number(history.oi.get(history.end) if history else None),symbol)
            pressure.add_row("最近费率", fmt(quote[3] if quote else None,5,"%",True), "永续")
            record = self.liquidations.windows.get((symbol,"1h"))
            if record and (record.covered or record.count):
                pressure.add_row("1h 多头清算",compact_number(record.long_usdt),"USDT")
                pressure.add_row("1h 空头清算",compact_number(record.short_usdt),f"连接覆盖 {record.covered/36:.0f}%")
            else:
                pressure.add_row("1h 清算","—","暂无覆盖")
            liquidity = [Text("持仓压力   ·   清算为观测快照","bold #79d9df"), pressure]
            if symbol=="BTC":
                vol = self.volatility.snapshot(int(now*1000))
                mark = quote[1] if quote else self.current_watchlist_metrics(symbol, now)[0]
                coverage = [volatility_summary(vol, mark),
                            Text("30D Skew    "+fmt(vol["skew_30d"]["current_pp"],2," pp",True))]
            else:
                coverage = [Text("多空持仓","bold #79d9df"),*self.positioning(symbol,now)]
        if wide:
            grid = Table.grid(padding=(0, 2), pad_edge=False)
            left_width = min(60, (width - 2) // 2)
            grid.add_column(width=left_width)
            grid.add_column(width=min(68, width - left_width - 2))
            grid.add_row(Group(*liquidity), Group(*coverage))
            parts.append(grid)
        else:
            parts.extend((*liquidity, *gap, *coverage))
        return Group(*parts)

    @staticmethod
    def range_table(ranges, periods, *, compact=False):
        table = Table(box=None, padding=(0, 1), pad_edge=False, header_style="#97aabd")
        table.add_column("区间", width=11)
        for label in (("位置", "距低", "距高") if compact else ("位置", "低点", "高点", "距低", "距高")):
            table.add_column(label, justify="right", no_wrap=True)
        for period in periods:
            bounds, coverage = ranges[period]
            label = "滚动 24h" if period == 24 else f"UTC {period}日"
            if bounds:
                low, high, _ = bounds
                position, to_low, to_high = range_distances(bounds)
                digits = 4 if high < 10 else 2
                bar = Text.assemble((fmt(position, 0, "%") + "  ", "#97aabd"), range_bar(bounds))
                prices = () if compact else (fmt(low, digits), fmt(high, digits))
                table.add_row(label, bar, *prices, fmt(to_low, 2, "%", True), fmt(to_high, 2, "%", True))
            else:
                table.add_row(label, f"{coverage}天覆盖", *(["—"] * (2 if compact else 4)))
        return table

    def structure_details(self, symbol, now, history, quote):
        parts = [Text(""), Text("Binance 永续明细", "bold #79d9df")]
        if quote:
            ts, mark, index, _, next_funding = quote
            parts.append(Text(f"标记价／指数快照  {max(0, int(now - ts))}s 前", "#97aabd"))
            parts.append(Text(f"标记价 {fmt(mark, 4)} USDT   指数价 {fmt(index, 4)} USDT", "#97aabd"))
            if next_funding:
                parts.append(Text(f"下次资金费率结算 {stamp(next_funding)}", "#97aabd"))
        if history:
            if oi := history.oi.get(history.end):
                parts.append(Text(f"未平仓量 {fmt(oi, 2)} {symbol}   {stamp(history.end)}", "#97aabd"))
            if bounds := history.range_24h():
                lo, hi, close = bounds
                parts.append(Text(
                    f"24h 成交区间 {fmt(lo, 4)} – {fmt(hi, 4)} USDT   最近收盘 {fmt(close, 4)}",
                    "#97aabd",
                ))
            parts.append(history.table())
            hour = history.metrics(history.end, 12)
            if hour["delta"] is not None:
                parts.append(Text(f"1h 原始净主动量 {fmt(hour['delta'], 2, signed=True)} {symbol}", "#97aabd"))
        if ranges := self.price_ranges(symbol, now):
            parts.append(self.range_table(ranges, (7, 30, 90)))
        parts.extend(self.positioning(symbol, now))
        return parts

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
        if self.size.width >= ASSET_SPLIT_WIDTH and self.screen.region_index:
            scroll = self.screen.query_one("#analysis-scroll" if self.screen.region_index==1 else "#side-scroll")
            scroll.scroll_relative(y=direction*scroll.content_size.height, animate=False)
            return
        selector = "#home-scroll" if self.size.width >= ASSET_SPLIT_WIDTH else "#home"
        scroll = self.screen.query_one(selector, VerticalScroll)
        if direction > 0:
            scroll.scroll_page_down(animate=False)
        else:
            scroll.scroll_page_up(animate=False)

    def action_scroll_news(self, direction):
        if self.size.width < ASSET_SPLIT_WIDTH:
            self.action_scroll_home(direction)
            return
        scroll = self.screen.query_one("#side-scroll", VerticalScroll)
        if direction > 0:
            scroll.scroll_page_down(animate=False)
        else:
            scroll.scroll_page_up(animate=False)

    def select_symbol(self, symbol):
        changed = symbol != self.coin
        self.coin = symbol
        if changed:
            self.event_scope = "current"
            if not self.news_refresh_pending:
                self.news_refresh_notice = ""
            self.watch_book()
            self.watch_comparison()
            self.watch_futures_live()
            self.watch_range_days()
            if isinstance(self.screen, EventsPage):
                self.action_news()
            if isinstance(self.screen, ReviewPage):
                self.screen.reload()
        self.news_changed.set()
        self.refresh_panel()

    def action_move(self, delta):
        order = self.watchlist_order if self.coin in self.watchlist_order else self.symbols
        self.select_symbol(order[(order.index(self.coin) + delta) % len(order)])
        if not isinstance(self.screen,WatchlistScreen):
            return
        scroll = self.screen.query_one("#watch-scroll", VerticalScroll)
        overview = self.screen.query_one(WatchTable)
        row = overview.virtual_region.y + 1 + self.watchlist_order.index(self.coin) * overview.row_stride
        if not scroll.scroll_y <= row < scroll.scroll_y + scroll.content_size.height:
            scroll.scroll_to(y=row, animate=False)

    def action_step(self, delta):
        screen = self.screen
        screen.change_view((screen.view+delta)%(3 if self.coin=="BTC" else 2))

    def action_chart(self):
        self.push_screen(
            CandleScreen(self.coin, self.window, binance=True)
        )

    def action_open_asset(self):
        self.action_page(2)

    def action_details(self):
        now = time.time()
        live = self.futures_live.get(self.coin)
        quote = live.quote if live and live.quote and -5 <= now-live.quote[0] <= 20 else None
        detail = self.structure_details(self.coin, now, self.selected_structure_history(self.coin,now),quote)
        self.push_screen(Reading(Group(self.refresh_data_status(now), *detail)))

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
