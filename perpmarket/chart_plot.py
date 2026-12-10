"""Cell-based chart rendering with shared candle columns and independent price scales."""

from collections import deque

from rich.text import Text

from .structure import stamp

UP, DOWN = "#60d4ac", "#f17e83"
CURSOR = " on #304356"
MA_COLORS = ("#efbf74", "#93aafa")
GUTTER = 14
BODY = {
    ("b", "b"): "█",
    ("b", ""): "▀",
    ("", "b"): "▄",
    ("w", "w"): "│",
    ("w", ""): "╵",
    ("", "w"): "╷",
    ("b", "w"): "▀",
    ("w", "b"): "▄",
}


def price(value):
    return f"{value:,.{4 if abs(value) < 10 else 3 if abs(value) < 100 else 2}f}"


def averages(rows, step, periods=(20, 60)):
    """Use completed candles and restart the warm-up after a missing bucket."""
    output = []
    for period in periods:
        values = deque(maxlen=period)
        series = {}
        previous = None
        for row in rows:
            t, _, _, _, close, _, _ = row
            if previous is not None and t - previous != step:
                values.clear()
            values.append(close)
            if len(values) == period:
                series[t] = sum(values) / period
            previous = t
        output.append(series)
    return output


def cell(out, glyph, color, stride, selected, fill=False):
    out.append(
        glyph * stride if fill else glyph.ljust(stride),
        color + (CURSOR if selected else ""),
    )


def axis(out, label):
    out.append(f" │{label:>11}", "dim")
    out.append("\n")


def draw(grid, rows, stride, height, cursor, ma=(), guides=(), live=None, series=()):
    out = Text(no_wrap=True, overflow="crop")
    candles = [rows.get(t) for t in grid]
    present = [row for row in candles if row is not None]
    if not present:
        return Text("暂无 K 线")
    low, high = min(row[3] for row in present), max(row[2] for row in present)
    margin = max((high - low) * 0.03, abs(high) * 0.000001, 0.000001)
    low, high = low - margin, high + margin
    subrows = 2 * height - 1

    def level(v):
        return round((v - low) / (high - low) * subrows)

    bars = [tuple(map(level, row[1:5])) if row else None for row in candles]
    colors = [
        (
            UP
            if row and row[4] > row[1]
            else DOWN if row and row[4] < row[1] else "#bac9d5"
        )
        for row in candles
    ]
    tags = {level(v) // 2: label for v, label in guides if low <= v <= high}
    live_row = level(live) // 2 if live is not None and low <= live <= high else None
    for y in reversed(range(height)):
        for index, (t, bar, color) in enumerate(zip(grid, bars, colors)):
            parts = []
            for sub in (2 * y + 1, 2 * y):
                if bar is None:
                    parts.append("")
                    continue
                o, h, l, c = bar
                parts.append(
                    "b"
                    if min(o, c) <= sub <= max(o, c)
                    else "w" if l <= sub <= h else ""
                )
            glyph = BODY.get(tuple(parts))
            fill = glyph in ("█", "▀", "▄") and stride >= 3
            if glyph is None:
                glyph, color = (
                    ("┄", "#3c596d") if y in tags or y == live_row else (" ", "")
                )
                for line, shade in zip(ma, MA_COLORS):
                    value = line.get(t)
                    if value is not None and level(value) // 2 == y:
                        glyph, color = ("•", shade)
                        break
            cell(out, glyph, color, stride, index == cursor, fill)
        tick = (
            price(low + (high - low) * (2 * y + 0.5) / subrows)
            if y in (0, height // 2, height - 1)
            else ""
        )
        label = ("标 " + price(live)) if y == live_row else tags.get(y, tick)
        axis(out, label)
    peak = max(c[5] for c in present)
    for y in (1, 0):
        for i, (row, color) in enumerate(zip(candles, colors)):
            filled = round(16 * row[5] / peak) - 8 * y if peak and row else 0
            glyph = " ▁▂▃▄▅▆▇█"[max(0, min(8, filled))]
            cell(out, glyph, color, stride, i == cursor, stride >= 3)
        axis(out, "成交量" if y else "")
    for label, lines in series:
        subplot(out, label, lines, stride, cursor)
    width = len(grid) * stride
    labels = [" "] * width
    for i in dict.fromkeys((0, len(grid) // 2, len(grid) - 1)):
        value = stamp(grid[i])[-5:]
        start = min(i * stride, width - len(value))
        if start >= 0 and not "".join(labels[start : start + len(value)]).strip():
            labels[start : start + len(value)] = value
    out.append("".join(labels), "dim")
    return out


def subplot(out, label, lines, stride, cursor):
    valid = [v for values, _ in lines for v in values if v is not None]
    lo, hi = (min(valid), max(valid)) if valid else (0, 0)
    for y in (2, 1, 0):
        for i in range(len(lines[0][0])):
            glyph, color = " ", ""
            for values, shade in lines:
                value = values[i]
                if value is None:
                    if y == 1 and glyph == " ":
                        glyph, color = "·", "#506775"
                    continue
                previous = values[i - 1] if i else None
                level = round(11 * (value - lo) / (hi - lo)) if hi > lo else 5
                start = (
                    round(11 * (previous - lo) / (hi - lo))
                    if previous is not None and hi > lo
                    else level
                )
                bits = 0
                for dot, mask in enumerate((64, 4, 2, 1)):
                    if min(level, start) <= 4 * y + dot <= max(level, start):
                        bits |= mask
                if bits:
                    if color and glyph != "·":
                        glyph, color = (
                            chr(0x2800 + ((ord(glyph) - 0x2800) | bits)),
                            "#dfebf2",
                        )
                    else:
                        glyph, color = chr(0x2800 + bits), shade
            cell(out, glyph, color, stride, i == cursor)
        axis(
            out, label if y == 2 else f"{(hi if y == 1 else lo):,.1f}" if valid else "—"
        )
