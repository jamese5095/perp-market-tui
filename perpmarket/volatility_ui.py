"""Read-only BTC risk panels shared by the dashboard and study screen."""
from datetime import datetime

from rich.console import Group
from rich.table import Table
from rich.text import Text

from .trend import plot
from .volatility import HOUR, MINUTE, issues

ACCENT = "bold #79d9df"
MUTED = "#97aabd"


def fmt(x, unit="%", signed=False):
    if x is None:
        return "—"
    return (f"{x:+.2f}" if signed else f"{x:.2f}") + unit


def clock(t):
    return datetime.fromtimestamp(t/1000).strftime("%H:%M") if t else "待更新"


def span(value, mark):
    if value is None:
        return "—"
    return f"±{value:.2f}%" + (f"   ±{mark*value/100:,.0f} U" if mark else "")


def summary(data, mark):
    iv = data["dvol_pct"]
    p = data["percentile_90d"]
    pos = round(p/10) if p is not None else None
    bar = "─"*pos+"●"+"─"*(10-pos) if pos is not None else ""
    grid = Table.grid(padding=(0,2), pad_edge=False)
    grid.add_column(style="bold")
    grid.add_column(justify="right")
    grid.add_column()
    grid.add_row("30日 DVOL", fmt(iv), "24h "+fmt(data["change_24h_pp"], " pp", True))
    grid.add_row("90日分位", fmt(p), bar or f"{data['hours_90d']}/2160 小时")
    scale, _, amount = span(data["move_pct"]["1d"], mark).partition("   ")
    grid.add_row("日波幅", scale, amount)
    return Group(Text("波动与预期 · Deribit   "+clock(data["dvol_ms"]), ACCENT), grid)


def study(feed, data, mark, width):
    left = Table(box=None, pad_edge=False, header_style=ACCENT)
    left.add_column("波动定价")
    left.add_column("数值", justify="right")
    left.add_column("对照", justify="right")
    left.add_row("30日 DVOL", fmt(data["dvol_pct"]), "年化")
    left.add_row("IV 变化", "24h "+fmt(data["change_24h_pp"], " pp", True),
                 "7d "+fmt(data["change_7d_pp"], " pp", True))
    left.add_row("实现波动率", "7d "+fmt(data["rv_7d_pct"]), "30d "+fmt(data["rv_30d_pct"]))
    left.add_row("IV − RV", fmt(data["iv_minus_rv30_pp"], " pp", True), "30日")
    left.add_row("90日分位", fmt(data["percentile_90d"]), f"{data['hours_90d']}/2160 小时")
    curve = Table(box=None, pad_edge=False, header_style=ACCENT)
    curve.add_column("期限")
    for name in ("ATM", "25Δ 看跌", "25Δ 看涨", "偏斜 pp"):
        curve.add_column(name, justify="right")
    moves = Table(box=None, pad_edge=False, header_style=ACCENT)
    moves.add_column("期限")
    moves.add_column("隐含波幅 · 标记价折算")
    for key, val in data["move_pct"].items():
        moves.add_row(key, span(val, mark))
    daily = data["move_pct"]["1d"]
    moves.add_row("5% 参考距离", f"{5/daily:.2f} 倍日波幅" if daily else "—")
    for key in ("7d", "30d", "90d"):
        row = data["curve"].get(key, {})
        curve.add_row(key, *(fmt(row.get(k)) for k in ("atm_pct","put25_pct","call25_pct")),
                      fmt(row.get("skew_pp"), "", True))
    cards = [left, moves, curve]
    body = [Text(f"市场风险定价   Deribit · DVOL {clock(data['dvol_ms'])}   期权链 {clock(data['options_ms'])}"
                 f"   Binance 永续 RV / IV 变化截至 {clock(data['hourly_end_ms'])}", ACCENT), Text("")]
    if width >= 134:
        grid = Table.grid(expand=True, padding=(0,3), pad_edge=False)
        for ratio in (40,38,45):
            grid.add_column(ratio=ratio)
        grid.add_row(*cards)
        body.append(grid)
    elif width >= 92:
        grid = Table.grid(expand=True, padding=(0,3), pad_edge=False)
        grid.add_row(left, moves)
        body.extend([grid, Text(""), curve])
    else:
        body.extend([left, Text(""), moves, Text(""), curve])
    body.extend([Text(""), Text("ATM 为平值期权估算，与 DVOL 口径不同。偏斜 = 25Δ 看跌 IV − 看涨 IV，正值表示下行保护较贵。", MUTED),
                 Text("pp 为百分点。波幅按时间平方根折算，用于对照距离，不能推算止损概率。", MUTED)])
    warnings = [msg for msg in issues(data) if not msg.startswith(("90 日覆盖", "Skew"))] + ([feed.warning] if feed.warning else [])
    if warnings:
        body.append(Text(" · ".join(warnings), "#efbd72"))
    if data["hours_90d"] < 2052:
        body.append(Text("历史覆盖未达 95%，暂不计算分位。", MUTED))
    body.extend(skew_panel(feed, data, width))
    return Group(*body)


def skew_panel(feed, data, width):
    skew = data["skew_30d"]
    rank = skew["percentile_90d"]
    cells = [
        ("当前偏斜", fmt(skew["current_pp"], " pp", True)),
        ("24h 变化", fmt(skew["change_24h_pp"], " pp", True)),
        ("7d 变化", fmt(skew["change_7d_pp"], " pp", True)),
        ("90日分位", fmt(rank, "%")),
    ]
    body = [Text(""), Text("30D Skew   ·   下行保护相对价格", ACCENT)]
    if width >= 76:
        table = Table.grid(padding=(0, 5), pad_edge=False)
        for _ in cells:
            table.add_column(min_width=12)
        table.add_row(*(Text(k, MUTED) for k, _ in cells))
        table.add_row(*(Text(v, "bold") for _, v in cells))
    else:
        table = Table.grid(padding=(0, 3), pad_edge=False)
        for k, v in cells:
            table.add_row(Text(k, MUTED), Text(v, "bold"))
    body.append(table)
    body.append(Text(f"本机小时覆盖   7日 {skew['hours_7d']}/168   90日 {skew['hours_90d']}/2160", MUTED))
    if skew["hours_90d"] < 2052 or any(skew[k] is None for k in ("change_24h_pp","change_7d_pp")):
        body.append(Text("变化需要对应时点前 5 分钟内的快照。90 日覆盖达到 95% 后显示分位。", MUTED))
    end = data["hourly_end_ms"]
    times = range(end-167*HOUR, end+HOUR, HOUR)
    prices = [feed.closes.get(t) for t in times]
    dvol = [feed.hourly.get(t) for t in times]
    series = feed.skew.points(end)
    body.append(Text("\n近 7 日   ·   同一时间轴，独立纵轴   ·   1h", ACCENT))
    for name, line, color in (("BTC 永续 · USDT", prices, "#dfeaf1"),
                              ("DVOL · %", dvol, "#9bb4fd"),
                              ("30D Skew · pp", series, "#edc37c")):
        if any(v is not None for v in line):
            body.append(history_plot(name, line, color, width, end, HOUR))
        elif line is series:
            body.append(Text("30D Skew · 暂无已结束小时的快照", MUTED))
    if skew["hours_7d"] < 2 and feed.skew.recent:
        last = min(max(feed.skew.recent), (data["options_ms"] or max(feed.skew.recent))//MINUTE*MINUTE)
        recent = feed.skew.points(last, MINUTE, 60)
        if any(v is not None for v in recent):
            body.append(history_plot("30D Skew · 初始采样 60 分钟 · pp", recent,
                                     "#edc37c", width, last, MINUTE))
    return body


def history_plot(name, line, color, width, end, step):
    w = max(2, min(width-15, len(line)))
    cols = tuple(round(i*(len(line)-1)/(w-1)) for i in range(w))
    out = Text("\n"+name+"\n", "bold", no_wrap=True, overflow="crop")
    ticks = [round(i*(w-1)/4) for i in range(5)]
    plot(out, [(line, "━", color)], cols, 5, None, ticks, zero="Skew" in name)
    labels = [" "]*w
    if w >= 32:
        for x in ticks:
            idx = min(x,w-5)
            t = end+(cols[x]-len(line)+1)*step
            labels[idx:idx+5] = datetime.fromtimestamp(t/1000).strftime("%m-%d" if step==HOUR else "%H:%M")
    out.append("".join(labels), MUTED)
    return out
