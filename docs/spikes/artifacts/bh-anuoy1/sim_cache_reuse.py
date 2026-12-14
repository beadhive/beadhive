#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-anuoy1: what share of native-owned calls would a native cache READER answer on the factory?

Same transcript walk, tokeniser and de-duplication as bh-nv6v67's count_shapes.py (it execs the
same bh-37jb2y helper half), but it keeps each call's TIMESTAMP and its classification, and
replays the calls in time order against the cross-process effective-config cache:

* the cache is host-wide, one entry, valid ``TTL`` seconds after the Python process that read HQ
  live seeded it (the api plane's own validity is 30 s, ``API_CONFIG_VALID_FOR_S``);
* a call that a native port can answer (HQ-less classification from bh-nv6v67's
  ``shapes-classified.json``) is answered natively while the entry is valid, and never seeds it;
* every other call runs Python: with a valid entry it reuses it, otherwise it reads live
  and seeds the entry (``fetched_at`` = its own start).

Only counts leave this script: no argv value, no transcript text. usage:
  sim_cache_reuse.py [--days 14] [--ttl 30 --ttl 300] [--root DIR]
"""

import argparse
import collections
import datetime as dt
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "..", "..", "scripts")
_h = os.path.join(SCRIPTS, "bh-nv6v67", "count_shapes.py")
_src = open(_h).read().rsplit("\ndef main():\n", 1)[0]
_ns = {"__name__": "shape_helpers", "__file__": _h}
exec(compile(_src, _h, "exec"), _ns)  # noqa: S102 - our own checked-in file
segments, bh_key, safe_key, shape_of = (
    _ns[n] for n in ("segments", "bh_key", "safe_key", "shape_of")
)
CLASSIFIED = os.path.join(SCRIPTS, "bh-nv6v67", "results", "shapes-classified.json")


def calls(root, start, end):
    seen = set()
    for dp, _, fs in os.walk(root):
        for fn in fs:
            if not fn.endswith(".jsonl"):
                continue
            p = os.path.join(dp, fn)
            if dt.datetime.fromtimestamp(os.path.getmtime(p), dt.UTC) < start:
                continue
            with open(p, errors="replace") as fh:
                for line in fh:
                    if '"tool_use"' not in line or '"assistant"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                        t = dt.datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00"))
                    except (ValueError, KeyError):
                        continue
                    if d.get("type") != "assistant" or not (start <= t <= end):
                        continue
                    for b in d.get("message", {}).get("content", []):
                        if not isinstance(b, dict) or b.get("type") != "tool_use":
                            continue
                        if b.get("id") in seen or b.get("name") != "Bash":
                            continue
                        seen.add(b.get("id"))
                        for seg in segments((b.get("input") or {}).get("command", "")):
                            k = bh_key(seg)
                            if k:
                                yield t.timestamp(), safe_key(k), tuple(shape_of(seg))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--ttl", type=float, action="append")
    ap.add_argument("--root", default="/data/bees/agents/claude/projects")
    a = ap.parse_args()
    end = dt.datetime.now(dt.UTC)
    start = end - dt.timedelta(days=a.days)
    owned = {
        (x["key"], tuple(x["shape"])): x["hqless"] == "native" for x in json.load(open(CLASSIFIED))
    }
    events = sorted(calls(a.root, start, end))
    total = len(events)
    eligible = sum(owned.get((k, s), False) for _, k, s in events)
    out = {
        "days": a.days,
        "calls": total,
        "native_eligible_hqless": eligible,
        "version_calls_always_native": sum(k == "bh --version" for _, k, _ in events),
    }
    for ttl in a.ttl or [30.0]:
        seeded_until, hit = -1.0, collections.Counter()
        py_live = py_reuse = 0
        for ts, key, shape in events:
            if key == "bh --version":
                continue  # answered by the shim itself with or without a cache (always native)
            if owned.get((key, shape), False) and ts < seeded_until:
                hit[key] += 1
            elif ts < seeded_until:
                py_reuse += 1
            else:
                py_live += 1
                seeded_until = ts + ttl
        # today: every non-version call is Python, a live read whenever the entry has lapsed
        seeded_until, today_live = -1.0, 0
        for ts, key, _shape in events:
            if key != "bh --version" and ts >= seeded_until:
                today_live += 1
                seeded_until = ts + ttl
        out[f"ttl_{int(ttl)}s"] = {
            "native_answered": sum(hit.values()),
            "native_answered_per_day": round(sum(hit.values()) / a.days, 1),
            "share_of_calls": round(sum(hit.values()) / total, 4),
            "share_of_eligible": round(sum(hit.values()) / max(1, eligible), 4),
            "python_live_reads": py_live,
            "python_live_reads_today": today_live,
            "python_live_reads_today_per_day": round(today_live / a.days, 1),
            "python_live_reads_per_day": round(py_live / a.days, 1),
            "python_cache_reuse": py_reuse,
            "by_verb": dict(hit.most_common()),
        }
    print(json.dumps(out, indent=1))


main()
