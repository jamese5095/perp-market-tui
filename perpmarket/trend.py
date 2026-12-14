"""Aligned Binance market trends for the asset dashboard."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from rich.text import Text
from textual.widgets import Static

from .chart_plot import averages, price
from .comparison import FUTURES, FUTURES_SYMBOLS
from .structure import DAY, SPOT, SPOT_COINS, get

PERIODS = {
    "24h": ("5m", 300_000, 288),
    "7d": ("30m", 1_800_000, 336),
    "30d": ("4h", 14_400_000, 180),
}
GUIDE_WIDTH = 13


@dataclass
class Trend:
    times: tuple
    series: dict
    guides: tuple = ()
    spot: bool = False
    failed: tuple = ()

    @property
    def needs_retry(self):
        return bool(self.failed) or any(self.series[key][-1] is None for key in ("close", "oi"))


def candle_rows(response, end):
    rows = {}
    if isinstance(response, list):
        for row in response:
            try:
                values = tuple(float(row[i]) for i in (4, 5, 7, 9))
                if int(row[6]) < end and all(map(isfinite, values)):
                    rows[int(row[0])] = values
            except (ValueError, TypeError, IndexError):
                continue
    return rows


def accumulate(times, rows, *, vwap=False):
    result = []
    total = volume = 0.0
    for t in times:
        row = rows.get(t)
        if row is None:
            total = volume = 0.0
            result.append(None)
            continue
        _, quantity, quote, buy = row
        if vwap:
            total += quote
            volume += quantity
            result.append(total / volume if volume else None)
        else:
            total += 2 * buy - quantity
            result.append(total)
    return tuple(result)


async def load_trend(session, coin, period, end):
    interval, step, count = PERIODS[period]
    symbol = FUTURES_SYMBOLS[coin]
    params = dict(symbol=symbol, interval=interval, endTime=end - 1)
    requests = {
        "永续": get(session, FUTURES + "/fapi/v1/klines", **params, limit=count + 59),
        "持仓": get(session, FUTURES + "/futures/data/openInterestHist",
                  symbol=symbol, period=interval, endTime=end, limit=count + 1),
        "前日高低点": get(session, FUTURES + "/fapi/v1/klines", symbol=symbol, interval="1d",
                       endTime=end // DAY * DAY - 1, limit=1),
    }
    if coin in SPOT_COINS:
        requests["现货"] = get(session, SPOT, **params, limit=count)
    responses = dict(zip(requests, await asyncio.gather(*requests.values(), return_exceptions=True)))
    candles = candle_rows(responses["永续"], end)
    spot = candle_rows(responses.get("现货"), end)
    oi = {}
    if isinstance(responses["持仓"], list):
        for row in responses["持仓"]:
            try:
                value = float(row["sumOpenInterest"])
                if isfinite(value):
                    oi[int(row["timestamp"])] = value
            except (TypeError, KeyError, ValueError):
                continue
    times = tuple(range(end - (count - 1) * step, end + 1, step))
    starts = tuple(t - step for t in times)
    ma20, ma60 = averages([(t, 0, 0, 0, row[0], 0, 0) for t, row in sorted(candles.items())], step)
    series = {
        "close": tuple(candles[t][0] if t in candles else None for t in starts),
        "ma20": tuple(ma20.get(t) for t in starts),
        "ma60": tuple(ma60.get(t) for t in starts),
        "oi": tuple(oi.get(t) for t in times),
        "perp": accumulate(starts, candles),
        "spot": accumulate(starts, spot),
        "vwap": accumulate(starts, candles, vwap=True),
    }
    guides = ()
    daily = responses["前日高低点"]
    if isinstance(daily, list) and daily:
        try:
            if int(daily[-1][0]) == end // DAY * DAY - DAY:
                guides = ((float(daily[-1][2]), "前高"), (float(daily[-1][3]), "前低"))
        except (TypeError, ValueError, IndexError):
            pass
    failed = tuple(name for name, response in responses.items() if isinstance(response, Exception))
    return Trend(times, series, guides, coin in SPOT_COINS, failed)


# Connections from a cell to its left, right, top and bottom neighbors.
LEFT, RIGHT, UP, DOWN = 1, 2, 4, 8
STROKE = {
    LEFT: "╸", RIGHT: "╺", UP: "╹", DOWN: "╻", LEFT | RIGHT: "━", UP | DOWN: "┃",
    LEFT | UP: "┛", LEFT | DOWN: "┓", RIGHT | UP: "┗", RIGHT | DOWN: "┏",
}


def solid_stroke(line, columns, level):
    cells = {}
    for x, index in enumerate(columns):
        value = line[index]
        if value is None:
            continue
        y = level(value)
        cells.setdefault((x, y), 0)
        if not x:
            continue
        start = columns[x - 1]
        if any(v is None for v in line[start:index + 1]):
            continue
        old_y = level(line[start])
        cells[x - 1, old_y] |= RIGHT
        cells[x, old_y] = cells.get((x, old_y), 0) | LEFT
        for row in range(min(y, old_y), max(y, old_y)):
            cells[x, row] = cells.get((x, row), 0) | DOWN
            cells[x, row + 1] = cells.get((x, row + 1), 0) | UP
    return cells


def plot(out, series, columns, height, cursor, ticks, guides=(), zero=False):
    rows = [[("╎", "#385064") if x in ticks else (" ", "") for x in range(len(columns))]
            for _ in range(height)]
    values = [v for line, _, _ in series for v in line if v is not None]
    if not values:
        out.append("  暂无覆盖数据\n", "#97aabd")
        return
    low, high = min(values), max(values)

    def level(value):
        return round((high - value) * (height - 1) / (high - low)) if high > low else height // 2

    labels = {}
    references = (*guides, (0, "零线")) if zero and low < 0 < high else guides
    for value, label in references:
        if low <= value <= high:
            y = level(value)
            rows[y] = [("┄" if x % 4 == 0 else " ", "#526575") for x in range(len(columns))]
            labels[y] = label
    for line, glyph, color in reversed(series):
        if glyph == "━":
            for (x, y), mask in solid_stroke(line, columns, level).items():
                rows[y][x] = (STROKE.get(mask, "●"), color)
        else:
            for x, index in enumerate(columns):
                if (value := line[index]) is not None:
                    rows[level(value)][x] = (glyph, color)
    main = series[0][0]
    if main[-1] is not None:
        y = level(main[-1])
        rows[y][-1] = ("●", "#e1edf5")
    for y, row in enumerate(rows):
        for x, (glyph, color) in enumerate(row):
            if x == cursor and glyph in (" ", "╎"):
                glyph, color = "┆", "#a8becf"
            out.append(glyph, color + (" bold underline" if x == cursor else ""))
        value = high if y == 0 else low if y == height - 1 and low != high else None
        edge = price(value) if value is not None else ""
        out.append(f" │ {labels.get(y, edge)}\n", "#97aabd")


class TrendPlot(Static):
    data = None
    cursor = None
    columns = ()
    vwap = ma = spot = False
    separate_spot = False
    price_only = False
    last_mode = None

    def show(self, data, vwap, ma=False, spot=False):
        mode = self.price_only, self.separate_spot
        if self.last_mode != mode or data is not self.data or (vwap, ma, spot) != (self.vwap, self.ma, self.spot):
            self.last_mode = mode
            self.data, self.vwap, self.ma, self.spot = data, vwap, ma, spot
            self.cursor = None
            self.redraw()

    def on_resize(self):
        self.cursor = None
        self.redraw()

    def on_mouse_move(self, event):
        offset = event.get_content_offset(self)
        cursor = offset.x if offset and 0 <= offset.x < len(self.columns) else None
        if cursor != self.cursor:
            self.cursor = cursor
            self.redraw()

    def on_leave(self):
        if self.cursor is not None:
            self.cursor = None
            self.redraw()

    def on_click(self, event):
        if event.button == 1:
            self.app.action_chart()

    def redraw(self):
        data = self.data
        if data is None:
            self.columns = ()
            self.update("正在读取 Binance 趋势数据…")
            return
        width = max(2, min(len(data.times), self.content_size.width - GUIDE_WIDTH))
        self.columns = tuple(round(i * (len(data.times) - 1) / (width - 1)) for i in range(width))
        colors = ("#dfeaf1", "#edc37c", "#9bb4fd", "#71cfb0")
        out = Text(no_wrap=True, overflow="crop")
        data_lines = data.series
        ticks = tuple(round((width - 1) * index / 4) for index in range(5)) if width >= 64 else (0, width // 2, width - 1)

        def reading(key):
            value = data_lines[key][-1]
            return price(value) if value is not None else "—"

        def coverage(key):
            count = sum(value is not None for value in data_lines[key])
            return f"  覆盖 {count}/{len(data.times)}" if count != len(data.times) else ""

        price_lines = [(data_lines["close"], "━", colors[0])]
        extras = ""
        if self.ma:
            price_lines.extend(((data_lines["ma20"], "·", colors[1]), (data_lines["ma60"], "┄", colors[2])))
            extras += "   · MA20  ┄ MA60"
        if self.vwap:
            price_lines.append((data_lines["vwap"], ":", colors[3]))
            extras += "   : VWAP"
        out.append(f"收盘价  {reading('close')}{coverage('close')}{extras}\n", "bold")
        plot(out, price_lines, self.columns, 11 if self.price_only else 8, self.cursor, ticks, data.guides)

        if not self.price_only:
            out.append(f"\n未平仓量 OI  {reading('oi')}{coverage('oi')}\n", "bold")
            plot(out, [(data_lines["oi"], "━", colors[2])], self.columns, 4, self.cursor, ticks)

            legend = f"永续 CVD  {reading('perp')}{coverage('perp')}"
            flow_lines = [(data_lines["perp"], "━", colors[3])]
            if data.spot and self.spot and not self.separate_spot:
                legend += f"   ┄ 现货 {reading('spot')}{coverage('spot')}"
                flow_lines.append((data_lines["spot"], "┄", colors[1]))
            out.append("\n" + legend + "\n", "bold")
            plot(out, flow_lines, self.columns, 4, self.cursor, ticks, zero=True)
            if data.spot and self.spot and self.separate_spot:
                out.append(f"\n现货 CVD  {reading('spot')}{coverage('spot')}\n", "bold")
                plot(out, [(data_lines["spot"], "━", colors[1])], self.columns, 4, self.cursor, ticks, zero=True)
        labels = [" "] * width
        for x in ticks:
            stamp = datetime.fromtimestamp(data.times[self.columns[x]] / 1000)
            label = stamp.strftime("%H:%M" if len(data.times) == 288 else "%m-%d")
            start = min(x, width - len(label))
            if start >= 0 and not any(c != " " for c in labels[start:start + len(label)]):
                labels[start:start + len(label)] = label
        out.append("".join(labels) + "\n", "#97aabd")
        if self.cursor is None:
            status = "本地时间 · 悬停对照同一时刻 · 点击进入 K 线"
            if data.failed:
                status += "\n暂不可用 " + " / ".join(data.failed)
            else:
                status += "\n覆盖不足时按实际区间断线" if any(coverage(key) for key in ("close", "oi", "perp")) else "\n "
        else:
            index = self.columns[self.cursor]
            stamp = datetime.fromtimestamp(data.times[index] / 1000).strftime("%m-%d %H:%M")
            fields = [("收盘", "close")]
            if not self.price_only:
                fields.extend([("OI", "oi"), ("永续 CVD", "perp")])
                if data.spot and self.spot:
                    fields.append(("现货 CVD", "spot"))
            else:
                if self.ma:
                    fields.extend([("MA20","ma20"),("MA60","ma60")])
                if self.vwap:
                    fields.append(("VWAP","vwap"))
            readings = []
            for label, key in fields:
                value = data_lines[key][index]
                readings.append(f"{label} {price(value) if value is not None else '—'}")
            split = 2
            status = "   ".join((stamp, *readings[:split])) + "\n" + "   ".join(readings[split:])
        out.append(status, "#97aabd")
        self.update(out)
