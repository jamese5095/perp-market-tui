"""Same-close Binance market structure and watchlist cues."""

from statistics import median

from .structure import DAY, STEP, History, change

PERIODS = (("5m", 1), ("15m", 3), ("1h", 12), ("4h", 48), ("24h", 288))


def relative_volume(history, bins):
    volume = history.volume_qty(history.end, bins)
    baseline = [
        value for index in range(1, 13)
        if (value := history.volume_qty(history.end - index * bins * STEP, bins)) is not None
    ]
    if volume is None or len(baseline) < 6:
        return None
    typical = median(baseline)
    return volume / typical if typical > 0 else None


def matrix(history, daily_volumes=()):
    rows = {}
    for label, bins in PERIODS:
        window = history.metrics(history.end, bins)
        rows[label] = {
            "return_pct": window["px"],
            "oi_pct": window["oi"],
            "spot_delta_pct": 2 * window["spotbuy"] - 100 if window["spotbuy"] is not None else None,
            "perp_delta_pct": 2 * window["buy"] - 100 if window["buy"] is not None else None,
            "relative_volume": relative_volume(history, bins),
        }
    if len(daily_volumes) >= 6 and rows["24h"]["relative_volume"] is None:
        volume = history.volume_qty(history.end, 288)
        typical = median(daily_volumes)
        if volume is not None and typical > 0:
            rows["24h"]["relative_volume"] = volume / typical
    return rows


def range_distances(bounds):
    low, high, reference = bounds
    position = 100 * (reference - low) / (high - low) if high > low else None
    return position, change(reference, low), change(reference, high)


def watch_signal(oi, bounds, relative, liquidations=None, depth_contraction=False):
    if (liquidations and liquidations.covered >= .8 * liquidations.seconds
            and liquidations.count >= 2
            and liquidations.long_usdt + liquidations.short_usdt >= 100_000):
        return 5, "清算集中"
    if depth_contraction:
        return 4, "深度收缩"
    if oi is not None and abs(oi) >= 2:
        return 3, "快速增仓" if oi > 0 else "快速减仓"
    if relative is not None and relative >= 2:
        return 2, "成交放大"
    if bounds:
        position, _, _ = range_distances(bounds)
        if position is not None and (position <= 10 or position >= 90):
            return 1, "近24h低" if position <= 10 else "近24h高"
    return 0, ""


def price_ranges(history, cached, now):
    """UTC trading days through the latest complete 5m candle."""
    if not cached or not history or not 0 <= now - history.end / 1000 < 600:
        return {}
    today = (history.end - 1) // DAY * DAY
    if cached[0] != today:
        return {}
    bars = [history.perp.get(t) for t in range(today, history.end, STEP)]
    if not bars or not all(bars):
        return {}
    lows = [min(bar.l for bar in bars)]
    highs = [max(bar.h for bar in bars)]
    for offset in range(1, 90):
        daily = cached[1].get(today - offset * DAY)
        if daily is None:
            break
        lo, hi = daily[:2]
        lows.append(lo)
        highs.append(hi)
    return {
        days: ((min(lows[:days]), max(highs[:days]), bars[-1].c) if len(lows) >= days else None, len(lows))
        for days in (7, 30, 90)
    }


def daily_baseline(cached, end):
    if not cached:
        return []
    values = []
    # Only days entirely before the current 24h window enter its baseline.
    boundary = (end - DAY) // DAY * DAY
    for offset in range(1, 13):
        row = cached[1].get(boundary - offset * DAY)
        if row is not None and len(row) > 2:
            values.append(row[2])
    return values


def selected_structure_history(symbol, comparison, spot, now):
    history = None
    if comparison and comparison.perp:
        candle_end = max(comparison.perp) + STEP
        oi_end = max(
            (t for t in comparison.oi if t <= candle_end and t - STEP in comparison.perp),
            default=0,
        )
        end = oi_end if 0 <= candle_end - oi_end <= 2 * STEP else candle_end
        if 0 <= now - end / 1000 < 900:
            history = History(symbol, end, perp=comparison.perp, oi=comparison.oi,
                              spot=spot.spot if spot else {})
    return history
