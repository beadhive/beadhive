#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-nv6v67: invocation share and wall-time saving over the new window, rank.py's method.

Cost = count x p50, with p50 from `M` (this spike's Python-side measurement, BH_NATIVE=0) for the
keys that were timed, else `T` (transcript tool_use->tool_result gap in the new window, n >= 3),
else `F` (bh-37jb2y's verb floor, 4.02 s).  A call's native saving = p50_python - p50_native for
the measured native row of its key, and 0 when the shim would delegate it.  Two scenarios, from
classify_shapes.py: `hqless` (what the shipped shim does with no HQ checkout/section and none of
BH_DEV, BH_DEBUG, BH_BD_PASS_ENABLED set) and `factory` (HQ dir + hq section + BH_DEV set).
`native` shapes only count; `uncertain` / `mismatch` shapes count as delegated (a lower bound).

usage: rank_after.py counts.json shapes-classified.json timing-python-plain.json timing-native-plain.json timing-native-factory.json
"""

import json
import sys
from collections import defaultdict

counts, shapes, py, npl, nfa = (json.load(open(p)) for p in sys.argv[1:6])
PY, NP, NF = py["results"], npl["results"], nfa["results"]
dur = counts["durations_from_transcripts"]
FLOOR = 4.019  # bh-37jb2y `bh work claim --help` p50 (verb floor), carried over
ROW = {
    "bh --version": "bh --version",
    "bh -V": "bh --version",
    "bh config get": "bh config get",
    "bh hive context": "bh hive context --hook-json",
    "bh worktree path": "bh worktree path",
    "bh bd show": "bh bd show",
    "bh bd comments": "bh bd comments",
    "bh bd list": "bh bd list --limit 5",
    "bh bd search": "bh bd search",
    "bh work issue": "bh work issue",
    "bh work brief": "bh work brief",
    "bh work ready": "bh work ready",
    "bh work list": "bh work list --status open",
    "bh work show": "bh work show (stays Python)",
}


def p50_python(k, n):
    if k in ROW and ROW[k] in PY:
        return PY[ROW[k]]["p50"], "M"
    if k in dur and dur[k]["n"] >= 3:
        return dur[k]["p50"], "T"
    return FLOOR, "F"


rows = {}
for k, n in counts["bh"].items():
    p, src = p50_python(k, n)
    rows[k] = dict(n=n, p50=p, src=src, cost=n * p)
tot_cost = sum(r["cost"] for r in rows.values())
tot_n = sum(r["n"] for r in rows.values())


def scenario(name, native_rows):
    answered = defaultdict(int)
    delegated_owned = defaultdict(int)
    saving = 0.0
    for sh in shapes:
        k = sh["key"]
        if sh[name] == "native":
            answered[k] += sh["n"]
            nat = native_rows.get(ROW.get(k, ""), {}).get("p50")
            if nat is None:
                nat = 0.35  # no measured native row for this key: the ADR's expectation
            saving += sh["n"] * (rows[k]["p50"] - nat)
        else:
            delegated_owned[k] += sh["n"]
    n_native = sum(answered.values())
    return dict(
        native_calls=n_native,
        share=n_native / tot_n,
        saving_s=saving,
        saving_share_of_wall=saving / tot_cost,
        by_key=dict(sorted(answered.items(), key=lambda kv: -kv[1])),
        owned_but_delegated=sum(delegated_owned.values()),
    )


res = {
    "window": [counts["start"], counts["end"]],
    "bh_invocations": tot_n,
    "total_wall_s": tot_cost,
    "hqless": scenario("hqless", NP),
    "factory": scenario("factory", NF),
    "uncertain_calls": {
        s: sum(x["n"] for x in shapes if x[s] in ("uncertain", "mismatch"))
        for s in ("hqless", "factory")
    },
    "owned_family_calls": sum(x["n"] for x in shapes),
    "top_costs": [
        (k, r["n"], round(r["p50"], 2), r["src"], round(r["cost"] / 60, 1))
        for k, r in sorted(rows.items(), key=lambda kv: -kv[1]["cost"])[:15]
    ],
}
json.dump(res, open("results/rank-after.json", "w"), indent=1)
print(
    f"window {counts['start'][:10]} .. {counts['end'][:10]}: {tot_n} bh invocations, {tot_cost / 3600:.2f} h wall (count x p50)"
)
print(f"owned-family calls (shapes run through the shim): {res['owned_family_calls']}")
for s in ("hqless", "factory"):
    r = res[s]
    print(
        f"{s}: native-answered {r['native_calls']} = {r['share']:.1%} of invocations; saving {r['saving_s'] / 3600:.2f} h = {r['saving_share_of_wall']:.1%} of wall; uncertain/mismatch(treated delegated) {res['uncertain_calls'][s]}"
    )
    for k, n in list(r["by_key"].items())[:14]:
        print(f"   {n:5d} {k}")
print("top costs:")
for t in res["top_costs"]:
    print("  ", t)
