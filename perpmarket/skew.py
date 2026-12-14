"""Observed 30-day Deribit put minus call IV, sampled by actual quote time."""
import math

from .structure import DAY

MINUTE = 60_000
HOUR = 60 * MINUTE


class SkewHistory:
    def __init__(self):
        self.hourly = {}
        self.recent = {}
        self.last_read = None

    def add(self, stamp, value, now):
        if (not isinstance(stamp, int) or not isinstance(value, (float, int))
                or not math.isfinite(value) or not now-91*DAY <= stamp <= now):
            return
        # Keys are interval ends. Store the last actual observation, never a carry-forward.
        for step, dest in ((HOUR, self.hourly), (MINUTE, self.recent)):
            if step == MINUTE and stamp < now-8*DAY:
                continue
            key = (stamp//step+1)*step
            if key not in dest or dest[key][0] <= stamp:
                dest[key] = stamp, round(value, 3)

    def prune(self, now):
        for series, span in ((self.hourly, 91*DAY), (self.recent, 8*DAY)):
            for key in tuple(series):
                if key < now-span:
                    del series[key]

    def load(self, db, now):
        start = max(now-91*DAY, (self.last_read or 0)-5*MINUTE)
        rows = db.execute("""
            SELECT json_extract(payload,'$.options_ms'),
                   json_extract(payload,'$.curve."30d".skew_pp')
              FROM btc_vol_snapshots
             WHERE end_ms BETWEEN ? AND ? AND json_valid(payload)
        """, (start, now))
        for stamp, value in rows:
            self.add(stamp, value, now)
        self.last_read = now
        self.prune(now)

    def stats(self, now, current, stamp):
        hour = now//HOUR*HOUR
        values = [v for t, (_,v) in self.hourly.items() if hour-90*DAY < t <= hour]
        rank = None
        if current is not None and len(values) >= 2052:
            rank = round(100*sum(v <= current for v in values)/len(values), 1)
        result = dict(current_pp=current, percentile_90d=rank, hours_90d=len(values),
                      hours_7d=sum(hour-7*DAY < t <= hour for t in self.hourly))
        for label, days in (("24h",1), ("7d",7)):
            target = (stamp or now)-days*DAY
            base = None
            for i in range(6):
                item = self.recent.get((target//MINUTE+1-i)*MINUTE)
                if item and target-5*MINUTE <= item[0] <= target:
                    base = item
                    break
            result[f"base_{label}_ms"] = base[0] if base else None
            result[f"change_{label}_pp"] = (round(current-base[1],3)
                                             if current is not None and base else None)
        return result

    def points(self, end, step=HOUR, count=168):
        series = self.hourly if step == HOUR else self.recent
        return [series.get(t, (None,None))[1] for t in range(end-(count-1)*step, end+1, step)]
