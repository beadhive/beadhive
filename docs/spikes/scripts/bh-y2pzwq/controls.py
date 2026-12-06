"""Negative controls for the bh recording (spike bh-y2pzwq): does the oracle refuse what it must?

Run INSIDE the hermetic fence after `ra_eval.py record`, as ra_eval.py documents. Every control
works on a COPY of work/app (work/control-<name>/), so the real recording is never edited:

    canned        a "port" that prints each recorded stdout/stderr/exit code and does nothing
                  else (canned answers, no effects). Must fail every mutating case.
    edit          edit one recorded .stdout by hand, replay the original. Must fail.
    edit-accept   the same edit, plus deleting that case's digest from rust-anything.cases.json
                  (the documented way to "accept an edit on purpose"), replayed against a port
                  that prints the edited answer. Does it pass, and does the verdict say so?
    drop          delete one case (its files and its entries in both JSON files). Does replay
                  notice that the case set shrank?

`canned-port` is the build the canned control runs; it is only ever started by app replay.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(HERE, "work")
APP = os.path.join(WORK, "app")
RA = os.path.join(WORK, "tool", "bin", "rust-anything")
RESULTS = os.path.join(WORK, "results")
PY = "/usr/bin/python3"


def _copy(name: str) -> str:
    dest = os.path.join(WORK, f"control-{name}")
    if os.path.exists(dest):
        shutil.rmtree(dest)
    shutil.copytree(APP, dest, symlinks=True)
    return dest


def _cases(app: str) -> str:
    return os.path.join(app, "rust", "app-cases")


def _replay(name: str, app: str, build: str | None = None, case: str | None = None) -> int:
    args = ["app", "replay", app, "--json"]
    if build:
        args += ["--build", build]
    if case:
        args += ["--case", case]
    res = subprocess.run([RA, *args], capture_output=True, text=True)
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, f"control-{name}.out.txt"), "w") as f:
        f.write(f"$ rust-anything {' '.join(args)}\nexit {res.returncode}\n")
        f.write("--- stdout\n" + res.stdout + "--- stderr\n" + res.stderr)
    try:
        report = json.loads(res.stdout)
        summary = {k: report.get(k) for k in ("passed", "total", "skipped")}
        summary["failing"] = [f["case"] for f in report.get("failures", [])]
    except json.JSONDecodeError:
        summary = {"stdout": res.stdout[-400:]}
    print(f"{name}: exit {res.returncode} {json.dumps(summary)}")
    if res.stderr.strip():
        print("  stderr: " + res.stderr.strip().replace("\n", "\n  stderr: ")[-1200:])
    return res.returncode


def canned_port(argv: list[str]) -> int:
    """Answer from the recording, with no hive behind it. Never started by hand."""
    cases = _cases(APP)
    for name in sorted(os.listdir(cases)):
        if not name.endswith(".toml"):
            continue
        with open(os.path.join(cases, name), "rb") as f:
            spec = tomllib.load(f)
        if spec.get("args") != argv:
            continue
        stem = os.path.join(cases, name[: -len(".toml")])
        for suffix, stream in ((".stdout", sys.stdout), (".stderr", sys.stderr)):
            if os.path.exists(stem + suffix):
                with open(stem + suffix) as f:
                    stream.write(f.read())
        return int(spec.get("status", {}).get("code", 0))
    return 2


def edited_port(argv: list[str]) -> int:
    if argv == ["config", "get", "providers"]:
        print('["gitlab"]')
        return 0
    return 2


def _edit(app: str) -> None:
    path = os.path.join(_cases(app), "config-get.stdout")
    with open(path) as f:
        text = f.read()
    with open(path, "w") as f:
        f.write(text.replace("github", "gitlab"))


def main() -> int:
    step, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if step == "canned-port":
        return canned_port(rest)
    if step == "edited-port":
        return edited_port(rest)
    with open("/proc/1/comm") as f:
        if f.read().strip() != "bwrap":
            sys.exit("controls.py: run me inside scripts/hermetic.sh")
    if step == "canned":
        app = _copy("canned")
        return _replay("canned", app, build=f"{PY} {os.path.abspath(__file__)} canned-port")
    if step == "edit":
        app = _copy("edit")
        _edit(app)
        return _replay("edit", app, case="config-get")
    if step == "edit-accept":
        app = _copy("edit-accept")
        _edit(app)
        meta = os.path.join(_cases(app), "rust-anything.cases.json")
        with open(meta) as f:
            data = json.load(f)
        data["cases"].pop("config-get", None)
        with open(meta, "w") as f:
            json.dump(data, f, indent=2)
        build = f"{PY} {os.path.abspath(__file__)} edited-port"
        return _replay("edit-accept", app, build=build, case="config-get")
    if step == "drop":
        app = _copy("drop")
        cases = _cases(app)
        for suffix in (".toml", ".stdout", ".stderr", ".effects"):
            path = os.path.join(cases, "config-get" + suffix)
            if os.path.exists(path):
                os.remove(path)
        metas = (("rust-anything.cases.json", "cases"), ("rust-anything.json", "recorded"))
        for meta, key in metas:
            path = os.path.join(cases, meta)
            with open(path) as f:
                data = json.load(f)
            if isinstance(data[key], dict):
                data[key].pop("config-get", None)
            else:
                data[key] = [c for c in data[key] if c != "config-get"]
            with open(path, "w") as f:
                json.dump(data, f, indent=2)
        return _replay("drop", app)
    sys.exit(__doc__)


if __name__ == "__main__":
    raise SystemExit(main())
