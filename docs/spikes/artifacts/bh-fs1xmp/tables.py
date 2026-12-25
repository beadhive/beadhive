# ruff: noqa

import collections
import json
import statistics as st

V = [
    "assign",
    "claim_after_assign",
    "claim_fresh",
    "claim_repeat",
    "resume",
    "approve",
    "submit",
    "submit_again",
    "bounce",
]
PH = [
    ("Python start, imports, exit", ("py_start", "import", "py_exit")),
    ("config reads", ("config", "hqsql")),
    ("guards and fence reads", ("guard",)),
    ("bd calls", ("bd", "http")),
    ("git and provisioning", ("git", "other_proc")),
    ("state push or pull", ("statesync",)),
    ("waiting on locks", ("lock",)),
    ("other Python", ("python_other",)),
]


def load(f):
    return [json.loads(l) for l in open(f)]


def cell(v):
    return f"{st.median(v):.2f} ({min(v):.2f}-{max(v):.2f})"


for f in ("results.jsonl", "results-highload.jsonl"):
    R = load(f)
    by = collections.defaultdict(list)
    for r in R:
        if r["tag"] in V:
            by[r["tag"]].append(r)
    print("####", f)
    print("| Command | runs | load | wall s | CPU s |")
    for t in V:
        r = by[t]
        l = [x["load"] for x in r]
        print(
            f"| {t} | {len(r)} | {min(l):.0f}-{max(l):.0f} | {cell([x['wall'] for x in r])} | {st.median([x['cpu'] for x in r]):.2f} | rc={sorted({x['rc'] for x in r})}"
        )
    print("| Phase | " + " | ".join(V) + " |")
    for name, keys in PH:
        print(
            f"| {name} | "
            + " | ".join(cell([sum(x["phases"].get(k, 0) for k in keys) for x in by[t]]) for t in V)
            + " |"
        )
print("---- live")
R = load("results.jsonl")
for f in ("results-highload.jsonl",):
    for t in ["live_guard_probe", "live_claim_preview", "live_brief", "live_help"]:
        r = [x for x in load(f) if x["tag"] == t]
        l = [x["load"] for x in r]
        print(
            t,
            len(r),
            f"load {min(l):.0f}-{max(l):.0f} wall {cell([x['wall'] for x in r])}",
            " ".join(
                f"{n}={cell([sum(x['phases'].get(k, 0) for k in ks) for x in r])};" for n, ks in PH
            ),
        )
# counts inside one command

for t in V:
    r = [x for x in load("results.jsonl") if x["tag"] == t]
    c = lambda pre: st.median(
        [sum(n for k, (n, s) in x["calls"].items() if k.startswith(pre)) for x in r]
    )
    s = lambda pre: st.median([sum(s for k, (n, s) in x["calls"].items() if pre in k) for x in r])
    print(
        t,
        "config.load",
        c("config|config.load"),
        "fence-sql",
        c("guard|bd sql"),
        "bd-proc",
        sum([c("bd|bd"), c("guard|bd"), c("statesync|bd")]),
        "http",
        c("http|"),
        "git-proc",
        c("git|git"),
        "pull_s",
        round(s("bd dolt pull"), 2),
        "commit_s",
        round(s("bd dolt commit"), 2),
        "cfg_s",
        round(s("config.load"), 2),
    )
print("#### weekly")
calls = {
    "assign": 163,
    "claim_after_assign": 190,
    "resume": 74,
    "approve": 158,
    "submit": 208,
    "bounce": 62,
}
R = load("results.jsonl")
tot = collections.Counter()
print("| Phase | " + " | ".join(calls) + " | all |")
for n, ks in PH:
    row = []
    for t, c in calls.items():
        m = st.median([sum(x["phases"].get(k, 0) for k in ks) for x in R if x["tag"] == t]) * c / 60
        row.append(m)
        tot[t] += m
    print(f"| {n} | " + " | ".join(f"{v:.1f}" for v in row) + f" | {sum(row):.1f} |")
print("| sum | " + " | ".join(f"{tot[t]:.1f}" for t in calls) + f" | {sum(tot.values()):.1f} |")
for t in calls:
    r = [x for x in R if x["tag"] == t]
    print(
        t,
        "py parts",
        " ".join(
            f"{k}={st.median([x['phases'].get(k, 0) for x in r]):.2f}"
            for k in ("py_start", "import", "py_exit")
        ),
    )
