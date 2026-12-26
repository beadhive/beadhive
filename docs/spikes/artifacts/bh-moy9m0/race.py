#!/usr/bin/env python3
"""`bh work approve` against `bh work bounce` on one review gate, in forced orders (bh-moy9m0).

    python3 -I race.py [bh source tree, e.g. a bh-yhopnq export]     # run via lab.sh

Disposable hive only. The order is forced by a `bd` stand-in put first on PATH for the outer
command: just before its first `bd gate resolve` (so after it listed the gates) it runs the other
command to the end. No sleeps, no retries. Exit status 0: the script ran; read the report."""

import json
import os
import subprocess
import sys
import tempfile

HOOK = """#!/usr/bin/env python3
import json, os, subprocess, sys
real = {**os.environ, "PATH": os.environ["MOY_REAL_PATH"]}
hook = real.pop("MOY_HOOK", "")
if hook and "gate" in sys.argv and "resolve" in sys.argv:
    print("--- paused before: bd gate resolve", flush=True)
    rc = subprocess.run(json.loads(hook), env=real, stderr=subprocess.STDOUT).returncode
    print(f"  inner exit status: {rc}\\n--- resumed", flush=True)
os.execvpe("bd", ["bd", *sys.argv[1:]], real)
"""

hive, bh = os.environ["HIVE"], os.environ["BH"]
env = dict(os.environ)
if len(sys.argv) > 1:
    tree = sys.argv[1]
    packages = os.path.join(tree, "packages")
    env["PYTHONPATH"] = os.pathsep.join(
        [os.path.join(tree, "src")]
        + sorted(os.path.join(packages, p, "src") for p in os.listdir(packages))
    )


def out(*argv, cwd=hive, environ=env):
    res = subprocess.run(argv, cwd=cwd, env=environ, capture_output=True, text=True)
    if res.returncode:
        sys.exit(f"{' '.join(argv[:3])} failed: {res.stderr[-800:]}")
    return res.stdout


def submitted(name):
    """A bead taken through the real claim, commit and submit."""
    bead = json.loads(out("bd", "create", f"race {name}", "-t", "task", "--json"))["id"]
    out(bh, "work", "claim", bead, "--as", "dev/lab")
    tree = out(bh, "worktree", "path", "--bead", bead).splitlines()[-1]
    with open(os.path.join(tree, f"f-{bead}.txt"), "w") as fh:
        fh.write(name + "\n")
    out("git", "add", "-A", cwd=tree)
    out("git", "commit", "-qm", f"feat(lab): add {bead}", cwd=tree)
    out(bh, "work", "submit", bead, "--as", "dev/lab")
    return bead


def shown(bead):
    return json.loads(out("bd", "show", bead, "--json"))[0]


def gates(bead):
    return [g for g in shown(bead).get("dependencies") or [] if g["issue_type"] == "gate"]


def final(bead):
    row = shown(bead)
    print(f"  final labels: {row.get('labels') or []}  status: {row['status']}")
    for gate in gates(bead):
        print(f"  gate: {gate['status']}  close reason: {gate.get('close_reason')}")


def approve(bead):
    return [bh, "work", "approve", bead, "--as", "disp/rev"]


def bounce(bead):
    return [bh, "work", "bounce", bead, "-m", "planted: fix it", "--as", "rev/other"]


def run(argv, environ=env):
    sys.stdout.flush()
    return subprocess.run(argv, cwd=hive, env=environ, stderr=subprocess.STDOUT).returncode


def forced(title, outer, inner, hook_dir):
    print(f"=== {title}")
    bead = submitted(title.replace(" ", "-"))
    environ = {
        **env,
        "MOY_REAL_PATH": env["PATH"],
        "PATH": hook_dir + os.pathsep + env["PATH"],
        "MOY_HOOK": json.dumps(inner(bead)),
    }
    print(f"  outer exit status: {run(outer(bead), environ)}")
    final(bead)


def in_turn(title, first, second):
    print(f"=== {title}")
    bead = submitted(title.replace(" ", "-"))
    for command in (first, second):
        print(f"  {command(bead)[2]} exit status: {run(command(bead))}")
    final(bead)


with tempfile.TemporaryDirectory(dir=os.path.dirname(hive)) as hook_dir:
    path = os.path.join(hook_dir, "bd")
    with open(path, "w") as fh:
        fh.write(HOOK)
    os.chmod(path, 0o755)
    forced("A bounce lands inside approve", approve, bounce, hook_dir)
    forced("B approve lands inside bounce", bounce, approve, hook_dir)
in_turn("C bounce then approve", bounce, approve)
in_turn("D approve then bounce", approve, bounce)
print("=== E bd gate resolve on an already closed gate")
bead = submitted("e")
gate = gates(bead)[0]["id"]
for actor, reason in (("one", "first"), ("two", "second")):
    status = run(["bd", "--actor", actor, "gate", "resolve", gate, "--reason", reason])
    print(f"  {reason} exit status: {status}")
final(bead)
