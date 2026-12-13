#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-nv6v67: bh-37jb2y's counting method, over a new window, keeping each call's SHAPE.

Same transcript walk, tokeniser (`segments`, `bh_key`) and de-duplication as
docs/spikes/scripts/bh-37jb2y/count_invocations.py (imported by exec of its helper half so the
counting rules are literally the same).  Additionally, for every bh call it keeps a shape: the
command words and flag NAMES, with every other token (a positional or a flag value) replaced by
the placeholder P, so no argv value is ever stored.  Also records bh calls inside the call's
transcript with non-empty global flags (-r/--hive/-a/--all), kept in the shape.

usage: count_shapes.py [--days 14] [--root DIR ...] [--out counts.json]
"""

import argparse
import collections
import datetime as dt
import json
import os
import re

_h = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "bh-37jb2y", "count_invocations.py"
)
_src = open(_h).read().split("def main():")[0]
_ns = {"__name__": "counting_helpers"}
exec(compile(_src, _h, "exec"), _ns)  # noqa: S102 - our own checked-in file
segments, bh_key, ASSIGN = _ns["segments"], _ns["bh_key"], _ns["ASSIGN"]
GLOBAL_VAL, GLOBAL_BOOL = _ns["GLOBAL_VAL"], _ns["GLOBAL_BOOL"]
FLAG = re.compile(r"^(-{1,2}[A-Za-z][\w-]*)(=.*)?$")
WORD = re.compile(r"^[a-z][a-z0-9-]*$")


def safe_key(key):
    """Keep only command words and flag names in a bh_key; anything else (a path, a shell variable
    such as $c, a quoted value) becomes P, so no argv value is stored as a key."""
    out = ["bh"]
    for t in key.split()[1:]:
        m = FLAG.match(t)
        out.append(m.group(1) if m and "=" not in t else (t if WORD.match(t) else "P"))
    return " ".join(out)


def shape_of(seg):
    """argv words after `bh`: flags keep their name, every other token becomes P."""
    i = 0
    while i < len(seg) and (
        ASSIGN.match(seg[i]) or seg[i] in ("time", "exec", "then", "do", "else", "!")
    ):
        i += 1
    w = seg[i + 1 :]
    w = [x for x in w if not re.match(r"^\d*[<>]", x)]
    out = []
    for t in w:
        m = FLAG.match(t)
        out.append(m.group(1) if m else "P")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--root", action="append")
    ap.add_argument("--out", default="counts.json")
    a = ap.parse_args()
    roots = a.root or ["/data/bees/agents/claude/projects"]
    end = dt.datetime.now(dt.UTC)
    start = end - dt.timedelta(days=a.days)
    uses, results = {}, {}
    seen, bh, mcp = set(), collections.Counter(), collections.Counter()
    shapes = collections.Counter()  # (key, tuple(shape)) -> n
    by_seat = collections.defaultdict(collections.Counter)
    files = bash_total = 0
    sessions = set()
    for root in roots:
        for dp, _, fs in os.walk(root):
            for fn in fs:
                if not fn.endswith(".jsonl"):
                    continue
                p = os.path.join(dp, fn)
                if dt.datetime.fromtimestamp(os.path.getmtime(p), dt.UTC) < start:
                    continue
                files += 1
                kind = "subagent" if "/subagents/" in p else "main"
                with open(p, errors="replace") as fh:
                    for line in fh:
                        if '"tool_use"' not in line and '"tool_result"' not in line:
                            continue
                        try:
                            d = json.loads(line)
                        except ValueError:
                            continue
                        if d.get("type") == "user" and '"tool_result"' in line:
                            try:
                                rt = dt.datetime.fromisoformat(
                                    d.get("timestamp", "").replace("Z", "+00:00")
                                )
                            except ValueError:
                                continue
                            c = d.get("message", {}).get("content")
                            for b in c if isinstance(c, list) else []:
                                if isinstance(b, dict) and b.get("type") == "tool_result":
                                    results[b.get("tool_use_id")] = rt
                            continue
                        if d.get("type") != "assistant":
                            continue
                        try:
                            t = dt.datetime.fromisoformat(
                                d.get("timestamp", "").replace("Z", "+00:00")
                            )
                        except ValueError:
                            continue
                        if not (start <= t <= end):
                            continue
                        for b in d.get("message", {}).get("content", []):
                            if not isinstance(b, dict) or b.get("type") != "tool_use":
                                continue
                            tid = b.get("id")
                            if tid in seen:
                                continue
                            seen.add(tid)
                            sessions.add(d.get("sessionId"))
                            name = b.get("name", "")
                            if re.match(r"mcp__(plugin_bh_)?bh__", name):
                                mcp[re.sub(r"^mcp__(plugin_bh_)?bh__", "", name)] += 1
                            elif name == "Bash":
                                bash_total += 1
                                cmd = (b.get("input") or {}).get("command", "")
                                keys = []
                                for seg in segments(cmd):
                                    k = bh_key(seg)
                                    k = safe_key(k) if k else k
                                    if k:
                                        bh[k] += 1
                                        by_seat[kind][k] += 1
                                        shapes[(k, tuple(shape_of(seg)))] += 1
                                        keys.append(k)
                                if len(keys) == 1 and not b.get("input", {}).get(
                                    "run_in_background"
                                ):
                                    uses[tid] = (t, keys[0])
    dur = collections.defaultdict(list)
    for tid, (t0, k) in uses.items():
        if tid in results and results[tid] >= t0:
            dur[k].append((results[tid] - t0).total_seconds())

    def pct(v, q):
        v = sorted(v)
        return v[min(len(v) - 1, int(round(q * (len(v) - 1))))]

    res = dict(
        durations_from_transcripts={
            k: dict(n=len(v), p50=pct(v, 0.5), p95=pct(v, 0.95), total_s=sum(v))
            for k, v in dur.items()
        },
        window_days=a.days,
        start=start.isoformat(),
        end=end.isoformat(),
        files=files,
        sessions=len(sessions),
        unique_tool_uses=len(seen),
        bash_calls=bash_total,
        bh_invocations=sum(bh.values()),
        mcp_calls=sum(mcp.values()),
        bh=dict(bh.most_common()),
        mcp=dict(mcp.most_common()),
        by_kind={k: dict(v.most_common()) for k, v in by_seat.items()},
        shapes=[{"key": k, "shape": list(s), "n": n} for (k, s), n in shapes.most_common()],
    )
    json.dump(res, open(a.out, "w"), indent=1)
    print(
        json.dumps(
            {
                k: v
                for k, v in res.items()
                if k not in ("bh", "mcp", "by_kind", "shapes", "durations_from_transcripts")
            },
            indent=1,
        )
    )


main()
