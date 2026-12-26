#!/usr/bin/env python3
"""Alternating pairs of `bh work approve` and floor.py on fresh submitted beads; run via lab.sh.

    python3 -I compare.py <pairs> <out.json>

Compares stdout, stderr, exit status and what each left in the store, and times both sides."""

import difflib
import json
import os
import re
import resource
import subprocess
import sys
import time

here = os.path.dirname(os.path.abspath(__file__))
pairs, out = int(sys.argv[1]), sys.argv[2]
hive, bh = os.environ["HIVE"], os.environ["BH"]
ACTOR = "disp/rev"
python_env = dict(os.environ)
src = os.path.join(here, "src-py")
python_env["PYTHONPATH"] = os.pathsep.join(
    [os.path.join(src, "src")]
    + sorted(
        os.path.join(src, "packages", p, "src")
        for p in os.listdir(os.path.join(src, "packages"))
        if os.path.isdir(os.path.join(src, "packages", p, "src"))
    )
)


def bd(*args):
    res = subprocess.run(["bd", "-C", hive, *args], capture_output=True, text=True)
    if res.returncode:
        sys.exit(f"bd {args[0]} failed: {res.stderr[-600:]}")
    return res.stdout


def submitted(n):
    """The state `work submit` leaves: claimed, review:pending, one human review gate."""
    bead = json.loads(bd("create", f"fixture {n}", "-t", "task", "-p", "2", "--json"))["id"]
    bd("--actor", "dev/lab", "update", bead, "--claim")
    bd(
        "--actor",
        "dev/lab",
        "gate",
        "create",
        "--blocks",
        bead,
        "--type",
        "human",
        "--reason",
        "bh:review 0123abc",
    )
    bd("--actor", "dev/lab", "set-state", bead, "review=pending", "--reason", "submitted 0123abc")
    return bead


def head():
    return json.loads(bd("sql", "--json", "SELECT HASHOF('HEAD') AS h"))[0]["h"]


def written(since, bead):
    """The store commits made after `since`, oldest last, and what is left uncommitted."""
    log = json.loads(bd("sql", "--json", "SELECT commit_hash, message FROM dolt_log LIMIT 20"))
    new = []
    for row in log:
        if row["commit_hash"] == since:
            break
        new.append(re.sub(r"lb-[a-z0-9.]+", "<id>", row["message"].replace(bead, "<bead>")))
    dirty = json.loads(bd("sql", "--json", "SELECT table_name, status FROM dolt_status"))
    return {"commits": sorted(new), "uncommitted": sorted(d["table_name"] for d in dirty or [])}


def approve(side, bead):
    argv = (
        [bh, "work", "approve", bead, "--as", ACTOR]
        if side == "python"
        else [sys.executable, "-I", os.path.join(here, "floor.py"), bead, ACTOR]
    )
    load = os.getloadavg()[0]
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    res = subprocess.run(
        argv,
        cwd=hive,
        capture_output=True,
        text=True,
        env=python_env if side == "python" else os.environ,
    )
    wall = time.monotonic() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {
        "side": side,
        "rc": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "wall": round(wall, 3),
        "cpu": round(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, 3),
        "load": round(load, 1),
    }


def left(bead):
    """What the store holds for `bead` and its gate, with ids, times and revisions named."""
    shown = json.loads(bd("show", bead, "--json"))[0]
    gate = shown["dependencies"][0]["id"]
    events = json.loads(
        bd(
            "sql",
            "--json",
            "SELECT issue_id, event_type, actor, old_value, new_value, comment FROM events "
            f"WHERE issue_id IN ('{bead}', '{gate}') ORDER BY issue_id = '{gate}', created_at, "
            "event_type",
        )
    )
    # bd stamps events to the second, so ties order arbitrarily: compare them as a set of rows
    events.sort(key=lambda e: (e["issue_id"] != bead, e["event_type"], e["actor"] or ""))
    state = {
        "bead": shown,
        "gate": json.loads(bd("show", gate, "--json"))[0],
        "events": events,
    }
    text = json.dumps(state, sort_keys=True)
    text = re.sub(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)?", "<time>", text)
    text = re.sub(r'(\\?"(revision|content_hash)\\?": ?\\?")[^"\\]+', r"\1<rev>", text)
    title = shown["title"]
    return text.replace(bead, "<bead>").replace(gate, "<gate>").replace(title, "<title>")


def names(text, bead):
    text = text.replace(bead, "<bead>")
    return re.sub(r"(Gate resolved: |gate\(s\) )[a-z]+-[a-z0-9.]+", r"\1<gate>", text)


rows = []
for i in range(pairs):
    beads = {side: submitted(f"{i} {side}") for side in ("python", "floor")}
    order = ["python", "floor"] if i % 2 == 0 else ["floor", "python"]
    pair, commits = {}, {}
    for side in order:
        since = head()
        row = approve(side, beads[side])
        commits[side] = written(since, beads[side])
        row["written"] = commits[side]
        row["stdout"] = names(row["stdout"], beads[side])
        row["stderr"] = names(row["stderr"], beads[side])
        pair[side] = row
    state = {side: left(beads[side]) for side in pair}
    same = {
        "rc": pair["python"]["rc"] == pair["floor"]["rc"],
        "stdout": pair["python"]["stdout"] == pair["floor"]["stdout"],
        "stderr": pair["python"]["stderr"] == pair["floor"]["stderr"],
        "store": state["python"] == state["floor"],
        "commits": commits["python"] == commits["floor"],
    }
    rows.append({"pair": i, "first": order[0], "same": same, **pair})
    if not same["store"]:
        rows[-1]["store_diff"] = list(
            difflib.unified_diff(
                *(json.dumps(json.loads(state[s]), indent=1).splitlines() for s in pair),
                lineterm="",
                n=2,
            )
        )
    if i == 0:
        rows[-1]["store"] = {side: json.loads(text) for side, text in state.items()}
    print(
        i,
        order[0],
        same,
        " ".join(f"{s}={pair[s]['wall']:.2f}s/{pair[s]['cpu']:.2f}cpu" for s in pair),
        "load",
        pair[order[0]]["load"],
        flush=True,
    )
json.dump(rows, open(out, "w"), indent=1)
