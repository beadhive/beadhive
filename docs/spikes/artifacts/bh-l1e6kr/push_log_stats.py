"""Summarise <bh home>/logs/state-push.log (work.state_push: background child outcomes).

Spike bh-l1e6kr; read-only. Usage: python3 -I push_log_stats.py <state-push.log>
Prints per-day counts of pushed / coalesced / failed, push-duration percentiles and the
CPU-time proxy (sum of push seconds, which is almost all `dolt fsck`).
"""

import re
import sys
from collections import defaultdict

LINE = re.compile(r"^(?P<day>\d{4}-\d{2}-\d{2})T(?P<time>\S+) pid=\d+ (?P<rest>.*)$")


def pct(values, q):
    if not values:
        return float("nan")
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def main(path):
    days = defaultdict(lambda: {"pushed": 0, "coalesced": 0, "failed": 0, "secs": 0.0})
    durations, failures = [], []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            m = LINE.match(raw.strip())
            if not m:
                continue
            d, rest = days[m["day"]], m["rest"]
            if "state pushed in" in rest:
                secs = float(re.search(r"pushed in ([0-9.]+)s", rest)[1])
                d["pushed"] += 1
                d["secs"] += secs
                durations.append(secs)
            elif "coalesced" in rest:
                d["coalesced"] += 1
            elif "push failed" in rest:
                d["failed"] += 1
                failures.append(raw.strip()[:240])
    print("day        pushed coalesced failed push-hours")
    for day in sorted(days):
        d = days[day]
        print(f"{day} {d['pushed']:6} {d['coalesced']:9} {d['failed']:6} {d['secs'] / 3600:10.2f}")
    total = sum(durations)
    print(
        f"pushes={len(durations)} min={min(durations):.0f}s p50={pct(durations, 0.5):.0f}s "
        f"p90={pct(durations, 0.9):.0f}s max={max(durations):.0f}s total={total / 3600:.1f}h"
    )
    for line in failures:
        print("FAIL", line)


if __name__ == "__main__":
    main(sys.argv[1])
