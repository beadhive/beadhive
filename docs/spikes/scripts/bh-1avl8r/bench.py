# ruff: noqa: E501, E701, E702
"""G1 warm-overhead bench (bh-1avl8r). Interleaves the candidates round by round so host drift hits
every candidate equally.   bench.py -n 200 -- <bh args> -- name=cmdpath[,KEY=VAL...] ...
First candidate is the baseline (the payload script invoked directly)."""

import json
import os
import subprocess
import sys
import time


def main():
    a = sys.argv[1:]
    n = int(a[a.index("-n") + 1])
    i = a.index("--")
    j = a.index("--", i + 1)
    args, cands = a[i + 1 : j], a[j + 1 :]
    spec = []
    for c in cands:
        name, rest = c.split("=", 1)
        p = rest.split(",")
        spec.append((name, p[0], dict(x.split("=", 1) for x in p[1:])))
    samples = {s[0]: [] for s in spec}
    for _ in range(3):  # untimed warm-up of the page cache
        for _, exe, ex in spec:
            subprocess.run(
                [exe, *args],
                env={**os.environ, **ex},
                capture_output=True,
                stdin=subprocess.DEVNULL,
            )
    for _ in range(n):
        for name, exe, ex in spec:
            t = time.perf_counter()
            subprocess.run(
                [exe, *args],
                env={**os.environ, **ex},
                capture_output=True,
                stdin=subprocess.DEVNULL,
            )
            samples[name].append((time.perf_counter() - t) * 1000)

    def pct(v, q):
        v = sorted(v)
        return v[min(len(v) - 1, int(round(q * (len(v) - 1))))]

    base = samples[spec[0][0]]
    out = {"load": os.getloadavg(), "args": args, "n": n, "rows": []}
    for name, _, _ in spec:
        v = samples[name]
        out["rows"].append(
            {
                "name": name,
                "p50": round(pct(v, 0.5), 1),
                "p95": round(pct(v, 0.95), 1),
                "min": round(min(v), 1),
                "added_p50": round(pct(v, 0.5) - pct(base, 0.5), 1),
                "added_p95": round(pct(v, 0.95) - pct(base, 0.95), 1),
            }
        )
    print(json.dumps(out, indent=1))


main()
