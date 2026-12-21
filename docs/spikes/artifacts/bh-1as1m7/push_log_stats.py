"""Summarise <bh home>/logs/state-push.log: pushes per hour, durations, failures. Read-only."""

import collections
import datetime as dt
import re
import statistics
import sys
from pathlib import Path

path = Path(sys.argv[1] if len(sys.argv) > 1 else Path.home() / ".beadhive/logs/state-push.log")
ok, fails = [], []
hours, coal, verbs = collections.Counter(), collections.Counter(), collections.Counter()
for line in path.read_text().splitlines():
    try:
        dt.datetime.fromisoformat(line[:25])
    except ValueError:
        continue
    hour = line[:13]
    m = re.search(r"state pushed in ([\d.]+)s", line)
    if m:
        ok.append(float(m[1]))
        hours[hour] += 1
    elif "coalesced" in line:
        coal[hour] += 1
    else:
        fails.append(line)
    v = re.search(r"\((\w+) ", line)
    if v:
        verbs[v[1]] += 1
active = sorted(set(hours) | set(coal))
print("pushed", len(ok), "coalesced", sum(coal.values()), "failed", len(fails))
mean = round(statistics.mean(ok), 1)
print("secs min/median/mean/max", min(ok), statistics.median(ok), mean, max(ok))
per_hour = round(sum(hours.values()) / len(active), 2)
print("pushed per active hour: mean", per_hour, "max", max(hours.values()))
print("verbs", dict(verbs))
print("failures with fsck timeout:", sum("integrity check timed out" in f for f in fails))
