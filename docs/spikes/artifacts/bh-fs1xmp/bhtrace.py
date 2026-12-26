#!/usr/bin/env python3
"""Run the installed `bh` unchanged and record where its time went.

    python3 -I bhtrace.py work approve <id> --as <seat>

stdin, stdout, stderr, the exit code and the environment pass through. One JSON file per run goes
to ./traces beside this script (or $BHTRACE_DIR): names, durations and load only."""

import collections
import glob
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
VERBS = set(
    "work hive host config hq plan claim assign resume approve bounce submit check merge finish "
    "start next brief show review abandon close refine list issue ready --help --preview".split()
)


def original_environ():
    """The environment as this process received it, before Python could adjust it."""
    try:
        with open("/proc/self/environ", "rb") as fh:
            pairs = [e.split(b"=", 1) for e in fh.read().split(b"\0") if b"=" in e]
        return {os.fsdecode(k): os.fsdecode(v) for k, v in pairs}
    except OSError:
        return dict(os.environ)


def attribute(data):
    """Each instant goes to one phase: import, lock, guard, state sync, else the innermost."""
    iv = data["iv"]
    cpu_at = {data["t0"]: data["c0"], data["t1"]: data["c1"]}
    for t, u, _, _, c, d, _ in iv:
        cpu_at[t], cpu_at[u] = c, d
    cuts = sorted(x for x in cpu_at if data["t0"] <= x <= data["t1"])
    wall, cpu = collections.Counter(), collections.Counter()
    for a, b in zip(cuts, cuts[1:], strict=False):
        active = [x for x in iv if x[0] <= a and x[1] >= b]
        busy = [x for x in active if x[2] != "sleep"]  # a sleep inside a call is that call
        phase = "lock" if active and not busy else "python_other"
        active = busy
        if active:
            inner = max(active, key=lambda x: x[0])
            cats = {x[2] for x in active}
            if inner[2] in ("import", "lock"):
                phase = inner[2]
            elif "guard" in cats:
                phase = "guard"
            elif "statesync" in cats:
                phase = "statesync"
            else:
                phase = inner[2]
        wall[phase] += b - a
        cpu[phase] += max(0.0, cpu_at[b] - cpu_at[a])
    return wall, cpu


def main():
    args = sys.argv[1:]
    if args[:1] == ["--"]:
        args = args[1:]
    bh = shutil.which("bh")
    if bh is None:
        sys.exit("bhtrace: bh not found on PATH")
    out = os.environ.get("BHTRACE_DIR") or os.path.join(HERE, "traces")
    os.makedirs(out, exist_ok=True)
    raw = tempfile.mkdtemp(prefix="raw-", dir=out)
    env = original_environ()
    if "PYTHONPATH" in env:
        env["BH_PHASE_PRIOR_PYTHONPATH"] = env["PYTHONPATH"]
    env["PYTHONPATH"] = os.path.join(HERE, "tracer")
    env["BH_PHASE_TRACE"] = raw
    started = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    load0 = os.getloadavg()[0]
    r0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.monotonic()
    proc = subprocess.Popen(["bh", *args], executable=bh, env=env, close_fds=False)
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the terminal already signals the child
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, lambda num, _frame: proc.send_signal(num))
    rc = proc.wait()
    t1 = time.monotonic()
    r1 = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        record(out, raw, started, args, rc, t0, t1, load0, r0, r1, proc.pid)
    except Exception as exc:  # never turn a finished command into a failure
        print(f"bhtrace: could not record the trace ({type(exc).__name__})", file=sys.stderr)
    finally:
        shutil.rmtree(raw, ignore_errors=True)
    if rc < 0:
        signal.signal(-rc, signal.SIG_DFL)
        os.kill(os.getpid(), -rc)
    sys.exit(rc)


def record(out, raw, started, args, rc, t0, t1, load0, r0, r1, pid):
    words = [a for a in args[:3] if a in VERBS]
    words += [a for a in args if a in ("--help", "--preview") and a not in words]
    rec = {
        "verb": " ".join(words),
        "started": started,
        "rc": rc,
        "wall": round(t1 - t0, 3),
        "cpu_total": round(r1.ru_utime + r1.ru_stime - r0.ru_utime - r0.ru_stime, 3),
        "load_start": load0,
        "load_end": os.getloadavg()[0],
    }
    files = glob.glob(os.path.join(raw, "*.json"))
    if files:
        with open(files[0]) as fh:
            data = json.load(fh)
        wall, cpu = attribute(data)
        wall["py_start"] = max(0.0, data["t0"] - t0)
        cpu["py_start"] = data["c0"]
        wall["py_exit"] = max(0.0, t1 - data["t1"])
        rec["phases_wall"] = {k: round(v, 3) for k, v in wall.items()}
        rec["phases_cpu_bh_process"] = {k: round(v, 3) for k, v in cpu.items()}
        totals = collections.defaultdict(lambda: [0, 0.0, 0.0])
        children = []
        for s, e, cat, label, _c, _d, child in data["iv"]:
            if cat == "import":
                continue
            item = totals[f"{cat}|{label}"]
            item[0] += 1
            item[1] += e - s
            item[2] += child
            if (
                cat in ("bd", "git", "statesync", "guard", "other_proc", "lock", "sleep")
                and e - s >= 0.001
            ):
                at = round(s - data["t0"], 3)
                children.append([at, label, round(e - s, 3), round(child, 3)])
        rec["calls"] = {
            k: {"n": n, "wall": round(w, 3), "child_cpu": round(c, 3)}
            for k, (n, w, c) in sorted(totals.items(), key=lambda kv: -kv[1][1])
        }
        rec["timeline [start_s, label, wall_s, child_cpu_s]"] = sorted(children)
    name = f"{started}-{'-'.join(w.strip('-') for w in words) or 'bh'}-{pid}.json"
    with open(os.path.join(out, name), "w") as fh:
        json.dump(rec, fh, indent=1)


if __name__ == "__main__":
    main()
