#!/usr/bin/env python3
# ruff: noqa: E501, E701, E702
"""bh-37jb2y: count `bh ...` Bash invocations and bh MCP tool calls in Claude Code transcripts.

Streams every *.jsonl under the given roots (never loads one whole), keeps assistant
tool_use blocks inside the window, de-duplicates by tool_use id, and writes a JSON
summary.  Transcript contents are treated purely as data.

usage: count_invocations.py [--days 14] [--root DIR ...] [--out counts.json]
"""

import argparse
import collections
import datetime as dt
import json
import os
import re
import shlex

HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n\s*\1\b", re.S)
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SEPS = {";", "&&", "||", "|", "&", "(", ")", "\n"}
GLOBAL_VAL = {"-r", "--hive"}  # global flags that take a value
GLOBAL_BOOL = {"-a", "--all", "--json", "-q", "--quiet", "-v", "--verbose"}


def segments(cmd):
    """Split a shell line into simple-command token lists, quote-aware."""
    cmd = HEREDOC.sub("", cmd)
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return []
    seg, out = [], []
    for t in toks:
        if t and set(t) <= set(";&|()"):
            if seg:
                out.append(seg)
            seg = []
        else:
            seg.append(t)
    if seg:
        out.append(seg)
    return out


def bh_key(seg):
    """Return normalised key for a segment that runs bh, else None."""
    i = 0
    while i < len(seg) and (
        ASSIGN.match(seg[i]) or seg[i] in ("time", "exec", "then", "do", "else", "!")
    ):
        i += 1
    if i >= len(seg) or os.path.basename(seg[i]) != "bh":
        return None
    w = seg[i + 1 :]
    while w and (w[0] in GLOBAL_VAL or w[0] in GLOBAL_BOOL):
        w = w[2:] if w[0] in GLOBAL_VAL else w[1:]
    w = [x for x in w if not re.match(r"^\d*[<>]", x)]  # drop redirections (2>&1, >f)
    words = [x for x in w if not x.startswith("-")][:3] if w else []
    if not w:
        return "bh"
    if w[0].startswith("-"):
        return "bh " + w[0]  # bh --version / --help
    head = words[0]
    if head == "bd":  # passthrough: key on the bd verb
        return "bh bd " + (words[1] if len(words) > 1 else "")
    two = {
        "work",
        "plan",
        "hive",
        "worktree",
        "hq",
        "config",
        "labels",
        "plugin",
        "release",
        "backfill",
        "doctor",
        "sync",
        "dispatch",
        "agent",
        "seat",
        "frame",
        "mcp",
    }
    if head in two and len(words) > 1:
        return f"bh {head} {words[1]}"
    return "bh " + head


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
    by_seat = collections.defaultdict(collections.Counter)  # main|subagent -> key -> n
    files = lines = bash_total = main_started = 0
    sessions = set()
    first = last = None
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
                if kind == "main":
                    with open(p, errors="replace") as fh0:
                        for l0 in fh0:
                            m0 = re.search(r'"timestamp":"([^"]+)"', l0)
                            if m0:
                                t0 = dt.datetime.fromisoformat(m0.group(1).replace("Z", "+00:00"))
                                if start <= t0 <= end:
                                    main_started += 1
                                break
                with open(p, errors="replace") as fh:
                    for line in fh:
                        if '"tool_use"' not in line and '"tool_result"' not in line:
                            continue
                        lines += 1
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
                        ts = d.get("timestamp", "")
                        try:
                            t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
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
                            first = min(first, t) if first else t
                            last = max(last, t) if last else t
                            sessions.add(d.get("sessionId"))
                            name = b.get("name", "")
                            if re.match(r"mcp__(plugin_bh_)?bh__", name):
                                k = re.sub(r"^mcp__(plugin_bh_)?bh__", "", name)
                                mcp[k] += 1
                                by_seat[kind]["mcp:" + k] += 1
                            elif name == "Bash":
                                bash_total += 1
                                cmd = (b.get("input") or {}).get("command", "")
                                keys = []
                                for seg in segments(cmd):
                                    k = bh_key(seg)
                                    if k:
                                        bh[k] += 1
                                        by_seat[kind][k] += 1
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

    durations = {
        k: dict(n=len(v), p50=pct(v, 0.5), p95=pct(v, 0.95), total_s=sum(v)) for k, v in dur.items()
    }
    res = dict(
        durations_from_transcripts=durations,
        window_days=a.days,
        start=start.isoformat(),
        end=end.isoformat(),
        first_event=first and first.isoformat(),
        last_event=last and last.isoformat(),
        files=files,
        main_sessions_started_in_window=main_started,
        sessions=len(sessions),
        unique_tool_uses=len(seen),
        bash_calls=bash_total,
        bh_invocations=sum(bh.values()),
        mcp_calls=sum(mcp.values()),
        bh=dict(bh.most_common()),
        mcp=dict(mcp.most_common()),
        by_kind={k: dict(v.most_common()) for k, v in by_seat.items()},
    )
    json.dump(res, open(a.out, "w"), indent=1)
    print(json.dumps({k: v for k, v in res.items() if k not in ("bh", "mcp", "by_kind")}, indent=1))
    for k, n in bh.most_common(40):
        print(f"{n:6d}  {k}")
    print("-- mcp")
    [print(f"{n:6d}  {k}") for k, n in mcp.most_common(20)]


main()
