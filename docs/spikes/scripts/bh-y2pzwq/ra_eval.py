"""Drive the pinned rust-anything 5.1.0 against the bh fixture hive (spike bh-y2pzwq).

Run every step INSIDE the hermetic fence, from the worktree root, with a scrubbed environment:

    env -i HOME=$HOME PATH=$HOME/.nix-profile/bin:/usr/bin:/bin LANG=C.UTF-8 \\
        scripts/hermetic.sh python3 docs/spikes/scripts/bh-y2pzwq/ra_eval.py <step>

Steps (each writes its console output and `--json` report under work/results/):

    record        app record, the core cases, no semantic traps
    record-traps  app record with the semantic traps, into a separate app folder
    replay        app replay of the original against the recording (must be 100%)
    replay-other  app replay with `--build` = another bh environment (BHY2_OTHER, a work/ path)
    record-drift  app record into app-drift with BHY2_BASE (an older release) as the original
    drift         app drift on app-drift: the original is now BHY2_OTHER, the build BHY2_BASE
    front-door    app front-door --no-check on a scratch copy of the app folder (never the repo)
    replay-front-door  app replay of the scratch front door, built by build_fenced.py front-door
    sandbox       app record --sandbox of one read-only case: does the Linux path run at all?
    sandbox-db    app record --sandbox of `work list --json` (needs Dolt), then with --db-dump
    selftest      rust-anything selftest (planted wrong ports, Python only)

The tool is never given `setup`, `mcp` or `doctor --fix`; nothing here registers it anywhere.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(HERE, "work")
RA = os.path.join(WORK, "tool", "bin", "rust-anything")
FIXTURE = os.path.join(HERE, "fixture.py")
RESULTS = os.path.join(WORK, "results")
APP = os.path.join(WORK, "app")
APP_TRAPS = os.path.join(WORK, "app-traps")
APP_DRIFT = os.path.join(WORK, "app-drift")
PY = "/usr/bin/python3"
ORIGINAL = [PY, FIXTURE, "bh"]
TIMEOUT = "180"


def _fence() -> None:
    with open("/proc/1/comm") as f:
        if f.read().strip() != "bwrap" or os.environ.get("BH_HERMETIC_FENCE") != "1":
            sys.exit("ra_eval.py: run me inside scripts/hermetic.sh")


def _ids() -> dict[str, str]:
    with open(os.path.join(WORK, "fixture-pristine", "ids.json")) as f:
        return json.load(f)


def cases() -> list[dict]:
    """The recorded catalog commands. Names are the case names rust-anything keeps."""
    ids = _ids()
    return [
        {"name": "version", "args": ["--version"]},
        {"name": "issue-json", "args": ["work", "issue", ids["task_a"], "--json"]},
        {"name": "issue-missing-json", "args": ["work", "issue", "fx-nope", "--json"]},
        {"name": "list-json", "args": ["work", "list", "--json"]},
        {"name": "ready-json", "args": ["work", "ready", "--json"]},
        {"name": "brief", "args": ["work", "brief", ids["task_a"]]},
        {"name": "config-get", "args": ["config", "get", "providers"]},
        {"name": "hive-context-hook-json", "args": ["hive", "context", "--hook-json"]},
        {"name": "claim", "args": ["work", "claim", ids["bug"], "--as", "dev/fixture"]},
        {"name": "config-set", "args": ["config", "set", "work.max_commits", "7"]},
    ]


def _write_inputs(app: str) -> str:
    os.makedirs(app, exist_ok=True)
    path = os.path.join(app, "inputs.jsonl")
    with open(path, "w") as f:
        for case in cases():
            f.write(json.dumps(case) + "\n")
    return path


def _effects() -> list[str]:
    return [
        "--db-reset",
        f"{PY} {FIXTURE} reset",
        "--db-dump",
        f"{PY} {FIXTURE} dump",
    ]


def _run(step: str, args: list[str]) -> int:
    os.makedirs(RESULTS, exist_ok=True)
    res = subprocess.run([RA, *args], capture_output=True, text=True)
    with open(os.path.join(RESULTS, f"{step}.out.txt"), "w") as f:
        f.write(f"$ rust-anything {' '.join(args)}\nexit {res.returncode}\n")
        f.write("--- stdout\n" + res.stdout + "--- stderr\n" + res.stderr)
    print(f"{step}: exit {res.returncode}")
    print(res.stdout[-4000:])
    print(res.stderr[-4000:], file=sys.stderr)
    return res.returncode


def record(app: str, traps: bool, step: str) -> int:
    inputs = _write_inputs(app)
    args = ["app", "record", app, "--inputs", inputs, "--name", "bh", "--timeout", TIMEOUT]
    # Without it, the two recording runs land in the same minute and only the seconds of a log
    # line's timestamp become a wildcard; a replay a minute later fails (see the spike doc).
    args += ["--normalize", "timestamps"]
    if not traps:
        args.append("--no-traps")
    return _run(step, [*args, *_effects(), "--json", "--", *ORIGINAL])


def _other() -> str:
    other = os.environ.get("BHY2_OTHER")
    if not other:
        sys.exit("set BHY2_OTHER to a bh environment under work/, e.g. venvs/v0.42.4")
    return os.path.join(WORK, other)


def _build_for(env_dir: str) -> str:
    return f"/usr/bin/env BHY2_BH={env_dir} {PY} {FIXTURE} bh"


class _Original:
    """Point work/original.txt (which bh "the original" is) at a work/ path for one step."""

    def __init__(self, rel: str) -> None:
        self.marker = os.path.join(WORK, "original.txt")
        self.rel = rel

    def __enter__(self) -> None:
        with open(self.marker) as f:
            self.saved = f.read().strip()
        with open(self.marker, "w") as f:
            f.write(self.rel + "\n")

    def __exit__(self, *exc) -> None:
        with open(self.marker, "w") as f:
            f.write(self.saved + "\n")


def _env(var: str) -> str:
    value = os.environ.get(var)
    if not value:
        sys.exit(f"set {var} to a bh environment under work/, e.g. venvs/v0.42.4")
    return value


def record_drift() -> int:
    """Record the drift folder with BHY2_BASE (the older release) as the original."""
    with _Original(_env("BHY2_BASE")):
        return record(APP_DRIFT, traps=False, step="record-drift")


def drift() -> int:
    """A release happened: the original is now BHY2_OTHER; the "port" is still BHY2_BASE."""
    with _Original(_env("BHY2_OTHER")):
        build = _build_for(os.path.join(WORK, _env("BHY2_BASE")))
        return _run("drift", ["app", "drift", APP_DRIFT, "--build", build, "--json"])


def front_door() -> int:
    scratch = os.path.join(WORK, "front-door-scratch")
    if os.path.exists(scratch):
        shutil.rmtree(scratch)
    shutil.copytree(APP, scratch, symlinks=True)
    # --no-check: the scaffold's own build needs crates.io, and the fence has no network. The
    # scaffold is built afterwards by build_fenced.py's front-door mode, then replayed below.
    return _run("front-door", ["app", "front-door", scratch, "--no-check", "--json"])


def replay_front_door() -> int:
    scratch = os.path.join(WORK, "front-door-scratch")
    binary = os.path.join(scratch, "rust", "app", "target", "release", "bh")
    return _run("replay-front-door", ["app", "replay", scratch, "--build", binary, "--json"])


def sandbox() -> int:
    app = os.path.join(WORK, "app-sandbox")
    os.makedirs(app, exist_ok=True)
    path = os.path.join(app, "inputs.jsonl")
    with open(path, "w") as f:
        f.write(json.dumps({"name": "version", "args": ["--version"]}) + "\n")
    args = ["app", "record", app, "--inputs", path, "--name", "bh", "--no-traps", "--sandbox"]
    return _run("sandbox", [*args, "--timeout", TIMEOUT, "--json", "--", *ORIGINAL])


def sandbox_db() -> int:
    """--sandbox on a command that needs the fixture's Dolt server, then with --db-dump too."""
    app = os.path.join(WORK, "app-sandbox-db")
    os.makedirs(app, exist_ok=True)
    path = os.path.join(app, "inputs.jsonl")
    with open(path, "w") as f:
        f.write(json.dumps({"name": "list-json", "args": ["work", "list", "--json"]}) + "\n")
    subprocess.run([PY, FIXTURE, "reset"], check=True)
    args = ["app", "record", app, "--inputs", path, "--name", "bh", "--no-traps", "--sandbox"]
    args += ["--timeout", TIMEOUT, "--normalize", "timestamps"]
    rc = _run("sandbox-db", [*args, "--json", "--", *ORIGINAL])
    rc2 = _run("sandbox-db-dump", [*args, *_effects(), "--json", "--", *ORIGINAL])
    return rc or rc2


def main() -> int:
    _fence()
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step == "record":
        return record(APP, traps=False, step="record")
    if step == "record-traps":
        return record(APP_TRAPS, traps=True, step="record-traps")
    if step == "replay":
        return _run("replay", ["app", "replay", APP, "--json"])
    if step == "replay-other":
        build = _build_for(_other())
        tag = os.path.basename(_other())
        tag = "m0-container" if tag == ".venv" else tag  # the worktree's own editable install
        return _run(f"replay-{tag}", ["app", "replay", APP, "--build", build, "--json"])
    if step == "record-drift":
        return record_drift()
    if step == "drift":
        return drift()
    if step == "front-door":
        return front_door()
    if step == "replay-front-door":
        return replay_front_door()
    if step == "sandbox":
        return sandbox()
    if step == "sandbox-db":
        return sandbox_db()
    if step == "selftest":
        return _run("selftest", ["selftest"])
    sys.exit(__doc__)


if __name__ == "__main__":
    raise SystemExit(main())
