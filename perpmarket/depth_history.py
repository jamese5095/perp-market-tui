"""Changes in comparable full-band snapshots of the selected perpetual order book."""

from statistics import mean


def summarize_depth(samples, now):
    valid = [book for book in samples if -5 <= now - book[0] <= 310
             and not (book[4] or book[5]) and book[2] + book[3] > 0]
    if not valid or now - valid[-1][0] > 15:
        return {}
    latest = valid[-1]
    cutoff = latest[0] - 60
    pair = min(valid, key=lambda row: abs(row[0] - cutoff))
    values = {}
    elapsed = latest[0] - pair[0]
    if 50 <= elapsed <= 70 and sum(row[0] >= pair[0] for row in valid) >= 9:
        for side, index in (("bid", 2), ("ask", 3)):
            if pair[index] > 0:
                values[side + "_change"] = 100 * (latest[index] / pair[index] - 1)
        baseline_total = pair[2] + pair[3]
        values["total_change"] = 100 * ((latest[2] + latest[3]) / baseline_total - 1)
        recent = valid[-3:]
        values["sustained_contraction"] = (
            len(recent) == 3 and recent[-1][0] - recent[0][0] <= 16
            and all(row[2] + row[3] <= baseline_total * .75 for row in recent)
        )
    for label, seconds, minimum in (("1m", 60, 9), ("5m", 300, 45)):
        window = [row for row in valid if latest[0] - row[0] <= seconds]
        if (len(window) >= minimum and latest[0] - window[0][0] >= seconds * .8
                and all(b[0] - a[0] <= 15 for a, b in zip(window, window[1:]))):
            values["imbalance_" + label] = mean(
                100 * (row[2] - row[3]) / (row[2] + row[3]) for row in window
            )
    return values
