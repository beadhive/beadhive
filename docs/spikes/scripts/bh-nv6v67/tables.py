#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-nv6v67: print the doc's markdown tables from results/*.json (nothing is hand-copied)."""

import json

r = lambda n: json.load(open(f"results/{n}.json"))  # noqa: E731
py, np_, nf = r("timing-python-plain"), r("timing-native-plain"), r("timing-native-factory")
PX = {
    "bh --version": ("bh --version", "0.109 / 0.133"),
    "bh config get": ("bh config get", "4.18 / 4.70"),
    "bh hive context --hook-json": ("bh hive context --hook-json", "4.30 / 4.60"),
    "bh worktree path": ("bh worktree path", "3.95 / 4.75"),
    "bh bd show": ("bh bd show", "2.80 / 3.31"),
    "bh bd comments": ("bh bd comments", "2.78 / 3.20"),
    "bh bd list --limit 5": ("bh bd list", "3.16 / 3.49"),
    "bh work issue": ("bh work issue", "4.80 / 5.07"),
    "bh work brief": ("bh work brief", "4.81 / 5.24"),
    "bh work ready": ("bh work ready", "5.30 / 5.52"),
    "bh work list --status open": ("bh work list", "-"),
    "bh work show (stays Python)": ("bh work show", "5.74 / 6.65"),
}
f = lambda d: f"{d['p50']:.3f} / {d['p90']:.3f}"  # noqa: E731
print(
    "| command | bh-37jb2y Python p50/p95 (s) | Python now, BH_NATIVE=0 p50/p90 (s) | native, HQ-less p50/p90 (s) | native answered? | factory-like p50/p90 (s) | native answered (factory-like)? |"
)
print("|---|--:|--:|--:|:-:|--:|:-:|")
for k in py["results"]:
    a, b, c = py["results"][k], np_["results"][k], nf["results"][k]
    old = PX.get(k, ("", "-"))[1]
    yn = lambda x: "native" if x["native_answered"] else "delegated"  # noqa: E731
    print(f"| `{k}` | {old} | {f(a)} | {f(b)} | {yn(b)} | {f(c)} | {yn(c)} |")
for n, d in (("python-plain", py), ("native-plain", np_), ("native-factory", nf)):
    print(
        n,
        "load avg (1/5/15) before",
        [round(x, 2) for x in d["load_before"]],
        "after",
        [round(x, 2) for x in d["load_after"]],
    )
