# ruff: noqa

import collections
import glob
import json
import os
import re
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

cut = time.time() - 7 * 86400
files = [
    f
    for f in glob.glob(os.environ["BH_SPIKE_TRANSCRIPTS"] + "/**/*.jsonl", recursive=True)
    if os.path.getmtime(f) > cut
]
T = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
VERB = re.compile(r"(?:^|[;&|(]\s*|\n\s*)(?:[A-Z_]+=\S+\s+)*bh\s+(.+?)(?=$|[;&|)\n])")


def key(a):
    w = [x for x in a.split() if re.fullmatch(r"[a-z][a-z-]+", x)]
    return " ".join(w[:3] if w[:1] in (["host"], ["hq"]) else w[:2])


def one(f):
    use = {}
    out = []
    try:
        for l in open(f, errors="replace"):
            if '"tool_use"' not in l and '"tool_result"' not in l:
                continue
            try:
                d = json.loads(l)
            except Exception:
                continue
            ts = d.get("timestamp")
            c = (d.get("message") or {}).get("content")
            if not ts or not isinstance(c, list):
                continue
            t = T(ts)
            if t < cut:
                continue
            for b in c:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") == "Bash":
                    i = b["input"]
                    use[b["id"]] = (t, i.get("command", ""), bool(i.get("run_in_background")))
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in use:
                    s, cmd, bg = use.pop(b["tool_use_id"])
                    vs = [
                        key(m)
                        for m in VERB.findall(cmd)
                        if "--help" not in m and "--preview" not in m
                    ]
                    if vs:
                        out.append(
                            (
                                b["tool_use_id"],
                                vs,
                                t - s,
                                bg,
                                bool(re.search(r"\b(for|while|sleep|pytest|just|cargo)\b", cmd)),
                            )
                        )
    except OSError:
        pass
    return out


seen = set()
n = collections.Counter()
solo = collections.defaultdict(list)
with ProcessPoolExecutor(8) as p:
    for o in p.map(one, files, chunksize=4):
        for i, vs, dt, bg, mixed in o:
            if i in seen:
                continue
            seen.add(i)
            for v in vs:
                n[v] += 1
            if len(vs) == 1 and not bg and not mixed:
                solo[vs[0]].append(dt)
print(len(files), "transcript files (mtime within 7 days)")
for v in [
    "assign",
    "claim",
    "resume",
    "approve",
    "submit",
    "bounce",
    "check",
    "merge",
    "finish",
    "next",
    "start",
]:
    k = "work " + v
    d = sorted(solo.get(k, []))
    q = lambda p: d[int(p * (len(d) - 1))] if d else 0
    print(
        f"{v:8s} calls={n[k]:4d} solo={len(d):4d} p25={q(0.25):.1f} p50={q(0.5):.1f} p75={q(0.75):.1f} p90={q(0.9):.1f}"
    )
