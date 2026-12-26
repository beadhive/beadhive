# ruff: noqa

"""run.py <tag> [--key k] -- cmd...: time one command, attribute it to phases, append a JSON line."""

import collections
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

J = os.path.dirname(os.path.abspath(__file__))
i = sys.argv.index("--")
tag, cmd = sys.argv[1], sys.argv[i + 1 :]
out = tempfile.mkdtemp(dir=J, prefix="tr-")
env = dict(os.environ)
if os.environ.get("NOTRACE") != "1":
    env["PYTHONPATH"] = os.path.join(J, "tracer")
    env["BH_PHASE_TRACE"] = out
load = os.getloadavg()[0]
ru0 = os.times()
t0 = time.monotonic()
p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
output = p.communicate()[0]
t1 = time.monotonic()
ru1 = os.times()
open(os.path.join(J, "last.out"), "w").write(output)


def attribute(d):
    """Each instant goes to one phase: imports win, then context (guard, statesync, config),
    then the innermost (latest started) interval; uncovered time is other Python."""
    iv = [x for x in d["iv"]]
    cuts = sorted({d["start"], d["end"], *[x[0] for x in iv], *[x[1] for x in iv]})
    ph = collections.Counter()
    for a, b in zip(cuts, cuts[1:]):
        act = [x for x in iv if x[0] <= a and x[1] >= b]
        if not act:
            ph["python_other"] += b - a
            continue
        cats = {x[2] for x in act}
        inner = max(act, key=lambda x: x[0])
        if inner[2] == "import":
            c = "import"
        elif inner[2] == "lock":
            c = "lock"
        elif "guard" in cats:
            c = "guard"
        elif "statesync" in cats:
            c = "statesync"
        else:
            c = inner[2]
        ph[c] += b - a
    return ph


rec = {
    "tag": tag,
    "rc": p.returncode,
    "wall": t1 - t0,
    "load": load,
    "cpu": (ru1.children_user - ru0.children_user) + (ru1.children_system - ru0.children_system),
}
files = glob.glob(out + "/*.json")
if files:
    ds = [json.load(open(f)) for f in files]
    top = next((d for f, d in zip(files, ds) if f.endswith(f"/{p.pid}.json")), None) or min(
        ds, key=lambda d: d["start"]
    )
    ph = attribute(top)
    ph["py_start"] = max(0.0, top["start"] - t0)
    ph["py_exit"] = max(0.0, t1 - top["end"])
    calls = collections.defaultdict(lambda: [0, 0.0])
    for a, b, c, lab, main in top["iv"]:
        if c != "import":
            calls[f"{c}|{lab}"][0] += 1
            calls[f"{c}|{lab}"][1] += b - a
    rec.update(phases=dict(ph), calls={k: v for k, v in calls.items()}, procs=len(files))
shutil.rmtree(out)
open(os.path.join(J, "results.jsonl"), "a").write(json.dumps(rec) + "\n")
ph = rec.get("phases", {})
print(
    f"{tag:22s} rc={p.returncode} wall={rec['wall']:.2f} load={load:.1f} "
    + " ".join(f"{k}={v:.2f}" for k, v in sorted(ph.items(), key=lambda x: -x[1]))
)
if p.returncode:
    print(output[-1500:])
