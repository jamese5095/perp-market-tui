"""Trade candles rendered in terminal cells."""

import asyncio
import time
from datetime import datetime

import aiohttp
from rich.text import Text
from textual import work
from textual.screen import ModalScreen
from textual.widgets import Footer, Static, Input
from textual.containers import VerticalScroll

from .data import WINDOWS, snapshot
from .hyperliquid import VENUE, candles
from .comparison import futures_candles, load_comparison
from .structure import Bar, History, STEP, DAY, change, fmt, stamp, client, load
from .chart_plot import GUTTER, MA_COLORS, averages, draw, price


class CandlePlot(Static):
    def on_mouse_move(self, event):
        self.screen.inspect_column(event.x)

    def on_click(self, event):
        self.screen.inspect_column(event.x, pin=True)

    def on_leave(self):
        self.screen.clear_hover()

    def on_mouse_scroll_up(self, event):
        event.stop()
        self.screen.page(-1)

    def on_mouse_scroll_down(self, event):
        event.stop()
        self.screen.page(1)


class Zone(ModalScreen):
    BINDINGS = [("escape", "dismiss", "取消")]

    def compose(self):
        yield Input(placeholder="观察区间：下限 上限；输入 clear 清除")

    def on_mount(self):
        self.query_one(Input).focus()

    def on_input_submitted(self, event):
        import math

        value = event.value.strip()
        if value.lower() == "clear":
            self.dismiss(())
            return
        try:
            low, high = map(float, value.split())
            if not (0 < low <= high and math.isfinite(high)):
                raise ValueError()
        except ValueError:
            self.notify("请输入两个正价格，下限在前")
            return
        self.dismiss((low, high))


class CandleScreen(ModalScreen):
    BINDINGS = [
        ("left", "period(-1)", "较短周期"),
        ("right", "period(1)", "较长周期"),
        ("s", "structure", "结构"),
        ("z", "zone", "标区间"),
        ("m", "averages", "均线"),
        ("i", "indicator", "切副图"),
        ("v", "compare", "BN 对照"),
        ("plus,equals", "zoom(1)", "放大"),
        ("minus", "zoom(-1)", "缩小"),
        ("end", "live", "最新"),
        ("h", "cursor(-1)", "前一根"),
        ("l", "cursor(1)", "后一根"),
        ("escape", "dismiss", "返回"),
    ]
    DEFAULT_CSS = """
    CandleScreen { padding: 0 1; }
    #candle_title { color: #6ad9d0; text-style: bold; margin: 1 0; }
    #candle_chart { height: auto; }
    """

    def __init__(self, coin, interval, history=None, anchor=None, *, binance=False):
        super().__init__()
        self.coin, self.interval = coin, interval
        self.history = history
        self.binance = binance
        self.binance_days = {}
        self.anchor = anchor
        self.structured = anchor is not None
        self.rows = []
        self.grid = []
        self.stride = 2
        self.hover = None
        self.hover_edge = None
        self.edge = anchor
        self.show_ma = False
        self.subpanel = 0
        self.show_comparison = False
        self.status = "加载中"

    def compose(self):
        yield Static(id="candle_title")
        with VerticalScroll():
            yield Static(id="candle_summary")
            yield CandlePlot(id="candle_chart")
        yield Footer()

    def on_mount(self):
        self.redraw()
        self.fetch()

    def on_resize(self):
        if self.is_mounted and self.query("#candle_summary"):
            self.redraw()

    def check_action(self, action, parameters):
        if self.binance and action == "compare":
            return False
        return super().check_action(action, parameters)

    def structure_history(self, comparison):
        return History(
            self.coin, comparison.end, perp=comparison.perp, oi=comparison.oi,
            days=self.binance_days,
        )

    def redraw(self):
        history = self.history
        if self.structured:
            if self.binance:
                comparison = self.app.comparisons.get(self.coin)
                latest = self.structure_history(comparison) if comparison and comparison.perp else None
            else:
                latest = self.app.histories.get(self.coin)
            if latest and latest.perp and (not history or latest.end >= history.end):
                self.history = history = latest
        period = "5m" if self.structured else self.interval
        step = WINDOWS[period] * 1000
        mode = "收盘结构" if self.structured else "K 线"
        if self.hover is not None:
            badge = "查看"
        elif self.anchor is not None:
            badge = "固定"
        elif self.edge is not None:
            badge = "历史"
        else:
            badge = "最新收盘" if self.structured else "实时"
        venue_name = "Binance USDT 永续" if self.binance else "Hyperliquid"
        title = Text(f"{self.coin} · {venue_name} · {period} {mode} · {badge}")
        if self.show_ma:
            for period_name, color in zip(("MA20", "MA60"), MA_COLORS):
                title.append(f"  {period_name}", color)
        self.query_one("#candle_title", Static).update(title)

        rows = self.rows
        if self.structured:
            rows = (
                [
                    (b.t, b.o, b.h, b.l, b.c, b.v, b.t + STEP - 1)
                    for b in (history.perp[t] for t in sorted(history.perp))
                ]
                if history
                else []
            )
        summary = self.query_one("#candle_summary", Static)
        chart = self.query_one("#candle_chart", CandlePlot)
        if not rows:
            self.grid = []
            summary.update(
                "正在读取结构历史…"
                if self.structured and not history
                else "结构历史不可用" if self.structured else self.status
            )
            chart.update("")
            return

        first, last = rows[0][0], rows[-1][0]
        width = max(1, (self.size.width - 4 - GUTTER) // self.stride)
        edge = self.hover_edge if self.hover_edge is not None else self.edge
        edge = last if edge is None else max(first, min(edge, last))
        start = max(first, edge - (width - 1) * step)
        self.grid = list(range(start, edge + 1, step))
        cursor_time = self.hover if self.hover is not None else self.anchor
        cursor = self.grid.index(cursor_time) if cursor_time in self.grid else None
        table = {row[0]: row for row in rows}
        selected = cursor_time if cursor_time in self.grid else edge
        row = table.get(selected)
        lines = []
        if row:
            t, o, h, l, c, v, end = row
            state = "未收盘" if time.time() * 1000 <= end else "已收盘"
            lines.append(
                f"{stamp(t)}  开 {price(o)}  高 {price(h)}  低 {price(l)}  收 {price(c)}  量 {v:,.2f}  {state}"
            )
        else:
            lines.append(f"{stamp(selected)}  行情缺口")

        guides = []
        days = self.binance_days if self.binance else history.days if history else {}
        day = days.get(selected // DAY * DAY - DAY)
        if day:
            guides.extend(((day.h, "前高"), (day.l, "前低")))
        zone = self.app.db.execute(
            "select low,high from watch_zone where coin=?", (self.coin,)
        ).fetchone()
        if zone:
            guides.extend(((zone[0], "区间下沿"), (zone[1], "区间上沿")))
        if guides:
            lines.append(
                "  ".join(f"{label} {price(value)}" for value, label in guides)
            )
        if self.binance:
            snapshot_data = self.app.futures_live.get(self.coin)
            live_quote = snapshot_data.quote if snapshot_data else None
            fresh = live_quote and -2 <= time.time() - live_quote[0] < 30
            mark, oracle = live_quote[1:3] if fresh else (None, None)
            reference_label = "指数"
        else:
            quote = snapshot(self.app.db, self.coin, period)["venues"][VENUE]
            stamp_now = quote.get("price_unix")
            fresh = stamp_now is not None and time.time() - stamp_now < 30
            mark = quote.get("mark") if fresh else None
            oracle = quote.get("oracle") if fresh else None
            reference_label = "预言机"
        if mark is not None:
            lines.append(
                f"标记 {price(mark)}"
                + (f"  {reference_label} {price(oracle)}" if oracle is not None else "")
            )
        series = []
        if self.structured and history:
            m = history.metrics(selected + STEP, 1)
            oi = history.oi.get(selected + STEP)
            prefix = "BN" if self.binance else "HL"
            evidence = [f"{prefix} OI {price(oi) if oi is not None else '—'}  ΔOI {fmt(m['oi'])}"]
            if m["delta"] is not None:
                evidence.append(f"{prefix} 永续 Δ {fmt(m['delta'], '')}")
            if m["spotdelta"] is not None:
                evidence.append(f"BN 现货 Δ {fmt(m['spotdelta'], '')}")
            oi_values = [history.oi.get(t + STEP) for t in self.grid]
            oi_lines = [(oi_values, "#76cfee")]
            sources = [(history.perp, "#efbf74", f"{prefix} 永续 CVD")]
            if history.spot:
                sources.append((history.spot, "#93aafa", "BN 现货 CVD"))
            bn = getattr(self.app, "comparisons", {}).get(self.coin) if self.show_comparison else None
            oi_title = f"{prefix} OI"
            if bn:
                if bar := bn.perp.get(selected):
                    evidence.append(f"BN 永续 Δ {fmt(bar.delta, '')}")
                if value := bn.oi.get(selected + STEP):
                    evidence.append(f"BN OI {price(value)}")
                bn_values = [bn.oi.get(t + STEP) for t in self.grid]
                common = next(
                    (i for i, (hl, ref) in enumerate(zip(oi_values, bn_values)) if hl and ref),
                    None,
                )
                if common is not None:
                    oi_lines = [
                        ([change(values[common], v) if i >= common else None
                          for i, v in enumerate(values)], color)
                        for values, color in ((oi_values, "#76cfee"), (bn_values, "#cf9ef4"))
                    ]
                    oi_title = "OI %"
                elif any(bn_values):
                    series.append(("BN OI", [(bn_values, "#cf9ef4")]))
                if bn.perp:
                    sources.append((bn.perp, "#79dbae", "BN 永续 CVD"))
                if bn.blocked:
                    lines.append("BN 永续访问受限 (451)")
                elif not (bn.perp or bn.oi):
                    lines.append("BN 永续在此时间段暂无数据")
            elif self.show_comparison:
                lines.append("当前合约暂无 BN 永续对照数据")
            lines.append("  ·  ".join(evidence))
            series.insert(0, (oi_title, oi_lines))
            flows = []
            for source, color, label in sources:
                total = 0
                values = []
                for t in self.grid:
                    bar = source.get(t)
                    if bar is None or bar.delta is None:
                        total = 0
                        values.append(None)
                    else:
                        total += bar.delta
                        values.append(total)
                if any(value is not None for value in values):
                    flows.append((values, color))
            series.append(("CVD", flows or [([None] * len(self.grid), "#efbf74")]))
            if self.size.height < 27:
                series = [series[-1] if self.subpanel else series[0]]
                if not self.subpanel and len(oi_lines) == 1 and oi_title == "HL OI" and bn and any(bn_values):
                    series.append(("BN OI", [(bn_values, "#cf9ef4")]))
        if self.show_ma:
            ma = averages([r for r in rows if r[6] < time.time() * 1000], step)
        else:
            ma = ()
        if not self.structured and self.status.startswith("更新失败"):
            lines.append(self.status)
        info = Text("\n".join(lines))
        if any(label == "CVD" for label, _ in series):
            for source, color, label in sources:
                if any(t in source and source[t].delta is not None for t in self.grid):
                    info.append("  " + label, color)
        if any(label == "OI %" for label, _ in series):
            info.append("  HL OI", "#76cfee")
            info.append("  BN OI", "#cf9ef4")
        summary.update(info)
        height = max(5, self.size.height - 10 - len(lines) - 3 * len(series))
        chart.update(
            draw(
                self.grid,
                table,
                self.stride,
                height,
                cursor,
                ma,
                guides,
                mark,
                series,
            )
        )

    def action_compare(self):
        self.show_comparison = not self.show_comparison
        if self.show_comparison and not self.structured:
            self.action_structure()
        else:
            self.redraw()

    def inspect_column(self, x, pin=False):
        i = x // self.stride
        if not 0 <= i < len(self.grid):
            self.clear_hover()
            return
        t = self.grid[i]
        if pin:
            self.anchor = t
            self.edge = self.grid[-1]
        if t != self.hover or pin:
            self.hover = t
            self.hover_edge = self.grid[-1]
            self.redraw()

    def clear_hover(self):
        if self.hover is not None:
            self.hover = self.hover_edge = None
            self.redraw()

    def page(self, d):
        if not self.grid:
            return
        step = STEP if self.structured else WINDOWS[self.interval] * 1000
        self.edge = self.grid[-1] + d * max(1, len(self.grid) // 3) * step
        self.hover = self.hover_edge = None
        self.redraw()
        self.edge = self.grid[-1] if self.grid else None
        if self.anchor not in self.grid:
            self.anchor = None
            self.redraw()

    def action_zoom(self, d):
        self.stride = max(1, min(4, self.stride + d))
        self.hover = self.hover_edge = None
        if self.anchor in self.grid:
            self.edge = self.anchor
        self.redraw()

    def action_live(self):
        self.anchor = self.edge = self.hover = self.hover_edge = None
        self.redraw()

    def action_averages(self):
        self.show_ma = not self.show_ma
        self.redraw()

    def action_indicator(self):
        if not self.structured:
            self.action_structure()
        elif self.size.height < 27:
            self.subpanel = 1 - self.subpanel
            self.redraw()

    def action_zone(self):
        def save(values):
            if values is None:
                return
            with self.app.db:
                if values:
                    self.app.db.execute(
                        "insert or replace into watch_zone values(?,?,?)",
                        (self.coin, *values),
                    )
                else:
                    self.app.db.execute(
                        "delete from watch_zone where coin=?", (self.coin,)
                    )
            if not self.structured:
                self.action_structure()
            else:
                self.redraw()

        self.app.push_screen(Zone(), save)

    def action_structure(self):
        self.structured = not self.structured
        self.anchor = self.edge = self.hover = self.hover_edge = None
        self.redraw()
        if self.structured and self.history is None:
            self.get_history()

    @work(group="history", exclusive=True)
    async def get_history(self):
        async with client() as session:
            if self.binance:
                end = int(time.time() * 1000) // STEP * STEP
                comparison = await load_comparison(session, self.coin, end)
                if comparison.perp:
                    self.history = self.structure_history(comparison)
            else:
                self.history = await load(session, self.coin, self.app.db)
        self.redraw()

    def action_cursor(self, d):
        if self.structured:
            times = sorted(self.history.perp) if self.history else []
        else:
            times = [r[0] for r in self.rows]
        if not times:
            return
        current = self.hover if self.hover is not None else self.anchor
        if current is None and self.grid:
            current = self.grid[-1]
        index = (
            min(range(len(times)), key=lambda i: abs(times[i] - current))
            if current is not None
            else len(times) - 1
        )
        target = index + d
        if target >= len(times):
            self.action_live()
            return
        self.anchor = times[max(0, target)]
        self.hover = self.hover_edge = None
        if self.anchor not in self.grid:
            self.edge = self.anchor
        elif self.grid:
            self.edge = self.grid[-1]
        self.redraw()

    def action_period(self, delta):
        if self.structured:
            self.action_cursor(delta)
            return
        keys = list(WINDOWS)
        self.interval = keys[(keys.index(self.interval) + delta) % len(keys)]
        self.rows = []
        self.anchor = self.edge = self.hover = self.hover_edge = None
        self.status = "加载中"
        self.redraw()
        self.fetch()

    @work(exclusive=True)
    async def fetch(self):
        interval = self.interval
        daily_cutoff = None
        async with client() as session:
            while True:
                try:
                    start = int(time.time() * 1000) - 500 * WINDOWS[interval] * 1000
                    if self.binance:
                        rows = await futures_candles(session, self.coin, interval)
                        utc_day = int(time.time() * 1000) // DAY
                        if utc_day != daily_cutoff:
                            daily_cutoff = utc_day
                            try:
                                days = await futures_candles(session, self.coin, "1d", limit=7)
                            except (aiohttp.ClientError, OSError, TimeoutError, ValueError, TypeError, KeyError):
                                pass
                            else:
                                self.binance_days = {
                                    t: Bar(t, o, h, l, c, v, None) for t, o, h, l, c, v, _ in days
                                }
                    else:
                        rows = await candles(session, self.coin, interval, start)
                    self.rows = [r[:7] for r in rows[-500:]]
                    self.status = (
                        "更新 " + datetime.now().strftime("%H:%M:%S")
                        if rows
                        else "暂无行情"
                    )
                except (
                    aiohttp.ClientError,
                    TimeoutError,
                    OSError,
                    ValueError,
                    IndexError,
                    KeyError,
                    TypeError,
                ) as exc:
                    self.status = "更新失败 · 5 秒后重试 · " + type(exc).__name__
                self.redraw()
                await asyncio.sleep(5)
