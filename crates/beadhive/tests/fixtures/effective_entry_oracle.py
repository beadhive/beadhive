"""The Python side of tests/native_effective_entry.rs (bh-rl4txx): the oracle the native reader
of the schema-2 effective-config entry is held to.

Usage: ``python effective_entry_oracle.py SPEC.json``. ``SPEC.json`` is
``{"env": {...}, "cwd": "...", "now": <epoch seconds>, "fleet": "<fleet.yaml>", "runs": [[...],
...], "digest_envs": [{...}, ...], "merged": <bool, optional>, "closed_stderr": <bool,
optional>, "closed_stdout": <bool, optional>, "full": <bool, optional>, "serve_only": <bool,
optional>, "write_once": <bool, optional>, "bd_count": "<path, optional>", "errnos": [<int>, ...,
optional], "efbig": "<path, optional>"}``. A run is an argv list, run in
``cwd``, or ``{"argv": [...], "cwd": "..."}`` for a run in another working directory.
Everything lives in the planted world the Rust test built (its ``HOME``, ``BH_HOME``, host
``config.yaml``, restore floor and state files); nothing of this process's own environment
reaches a run.

It prints one JSON object:

* ``names``: ``config_store``'s name tables (selecting, exact-case and refusing variables) and
  the native input names, for the Rust constants to be compared with.
* ``digests``: ``_selecting_env_digest()`` under each of ``digest_envs`` (the ``env_sha256``
  byte format), each computed with exactly that environment.
* ``code``, ``package``, ``purelib``: this payload's ``_code_identity()`` and the two
  directories it walks, for the Rust walk to recompute.
* ``writer`` and ``served``: for each argv of ``runs``, two fresh ``bh`` processes in the
  planted world with the wall clock fixed at ``now``: the first reads HQ "live" from a planted
  snapshot (the restore floor, the fleet document) and writes the schema-2 entry; the second
  must be served from that entry (a live read fails it). Each is ``{"stdout", "stderr",
  "code"}``, as bytes decoded with ``surrogateescape``-free UTF-8; a stdout that is not UTF-8 also
  comes exactly, as ``stdout_hex``.
* ``merged``: only with ``"merged": true``, for each argv a third fresh process served from the
  entry with stderr sent to the same pipe as stdout (``stderr=STDOUT``): ``{"merged", "code"}``,
  both streams as one reader sees them, in the order the process wrote and flushed them (a
  terminal, ``2>&1``, an agent's capture).
* ``closed_stderr``: only with ``"closed_stderr": true``, for each argv one more fresh process
  served from the entry with stderr the write end of a pipe whose read end is closed (every
  write to it fails with ``EPIPE``): ``{"stdout", "code"}``.
* ``closed_stdout``: only with ``"closed_stdout": true``, the same with stdout the closed
  pipe: ``{"stderr", "code"}``.
* ``full_stdout`` and ``full_stderr``: only with ``"full": true``, for each argv two more fresh
  processes served from the entry with stdout (then stderr) opened on ``/dev/full``, where every
  write fails with ``ENOSPC``: ``{"stderr", "code"}`` and ``{"stdout", "code"}``.
* ``efbig_stdout``: only with ``"efbig"`` (a scratch file's path in the planted world), for
  each argv one more fresh process served from the entry with stdout that file, one byte short
  of the process's file size limit (``RLIMIT_FSIZE``, ``SIGXFSZ`` ignored), so its first write
  takes one byte and every write after it fails with ``EFBIG``: ``{"stdout": what the file
  took, "stderr", "code"}``.
* ``serve``: the argument vector of one served run, to which a case's argv is appended.
* ``unpublished``: what ``state_unpublished`` (and its writer, ``state_push``) defines that the
  native reader repeats: names, the tail's size, the line's pattern and the default threshold.
* ``raised``: only with ``"errnos"``, for each errno ``"<class>: [Errno <n>] <strerror>"``,
  the ``OSError`` this interpreter raises for it, as ``str(type(e).__name__) + ": " + str(e)``.

``"service": true`` runs a service process (the same planted read, not a ``bh`` command) before
and after each writer; ``service_entries`` holds, per case, the entry files after each of the
two (never a service's own file). ``"keep_entries": true`` leaves the files an earlier report
wrote in place.

``"serve_only": true`` runs no writer and leaves the entry directory as the test planted it
(each ``writer`` item is ``null``): the served runs say what Python makes of a world the test
changed after an earlier report wrote its entry (a hit prints the answer; a miss is the live
read the served run forbids). ``"write_once": true`` writes the entry for the first argv only
and serves every argv from it (later ``writer`` items are ``null``).
* ``entries``: the entry files after each case's runs.
* ``bd_runs``: only with ``"bd_count"``, the file the world's planted ``bd`` appends one line to
  each time it runs: ``{"writer", "served", "merged", "closed_stderr", "closed_stdout",
  "full_stdout", "full_stderr", "efbig_stdout"}``, each a list with how many times each case's
  run of that kind started ``bd``.

A test helper, not part of the shim: nothing under crates/*/src runs Python. The payload is
this checkout's editable install, so the writer is told it is not editable (the native
reader refuses an editable payload, and the Rust test points it at this checkout instead).
"""

from __future__ import annotations

import json
import os
import resource
import signal
import subprocess
import sys
from pathlib import Path

# One fresh `bh` process: the wall clock fixed, the HQ read planted (`write`) or forbidden
# (`serve`), then the payload's own module entry with the given argv.
BOOT = r"""
import datetime, sys
phase, now, fleet = sys.argv[1], float(sys.argv[2]), sys.argv[3]
argv = sys.argv[4:]
from beadhive import config_store, state_unpublished
from beadhive.modules.config.domain.ports import FleetConfigDocument, FleetConfigSnapshot

config_store._wall_clock = lambda: now
# The unpublished-state line judges age by the same planted clock (`current`'s `now`).
_current = state_unpublished.current
_at = datetime.datetime.fromtimestamp(now, datetime.UTC)
state_unpublished.current = lambda **kw: _current(**{**kw, "now": _at})
if phase in ("write", "service"):
    snapshot = FleetConfigSnapshot(
        "api:planted", "a" * 40, "planted", now, now + 30.0,
        (FleetConfigDocument("fleet.yaml", fleet),),
    )
    config_store._sql_attachment = lambda api, host=None, **_: (None, snapshot)
    config_store._editable_payload = lambda: False
else:
    def _live(*_args, **_kwargs):
        raise SystemExit("the served run read HQ live: no entry was reused")
    config_store._sql_attachment = _live
if phase == "service":
    # Not a `bh` command (a timer unit, the daemon, MCP): it only reads the config.
    from beadhive import config
    config.load()
    raise SystemExit(0)
sys.argv = ["bh", *argv]
import runpy
runpy.run_module("beadhive", run_name="__main__", alter_sys=True)
"""


def run(phase: str, spec: dict, case: list[str] | dict, merged: bool = False) -> dict:
    argv, cwd = (case["argv"], case["cwd"]) if isinstance(case, dict) else (case, spec["cwd"])
    done = subprocess.run(
        [sys.executable, "-P", "-c", BOOT, phase, repr(spec["now"]), spec["fleet"], *argv],
        env=spec["env"],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merged else subprocess.PIPE,
        timeout=300,
        check=False,
    )
    if merged:
        return {"merged": done.stdout.decode("utf-8", "replace"), "code": done.returncode}
    try:
        done.stdout.decode("utf-8")
        exact = {}
    except UnicodeDecodeError:
        exact = {"stdout_hex": done.stdout.hex()}
    return {
        **exact,
        "stdout": done.stdout.decode("utf-8", "replace"),
        "stderr": done.stderr.decode("utf-8", "replace"),
        "code": done.returncode,
    }


def run_closed(spec: dict, case: list[str] | dict, closed: str) -> dict:
    """One served run with ``closed`` (``"stdout"`` or ``"stderr"``) the write end of a pipe
    whose read end is closed; the other stream captured."""
    argv, cwd = (case["argv"], case["cwd"]) if isinstance(case, dict) else (case, spec["cwd"])
    read_end, write_end = os.pipe()
    os.close(read_end)
    streams = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, closed: write_end}
    try:
        done = subprocess.run(
            [sys.executable, "-P", "-c", BOOT, "serve", repr(spec["now"]), spec["fleet"], *argv],
            env=spec["env"],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            timeout=300,
            check=False,
            **streams,
        )
    finally:
        os.close(write_end)
    other = "stderr" if closed == "stdout" else "stdout"
    return {other: getattr(done, other).decode("utf-8", "replace"), "code": done.returncode}


def run_full(spec: dict, case: list[str] | dict, full: str) -> dict:
    """One served run with ``full`` (``"stdout"`` or ``"stderr"``) opened on ``/dev/full``
    (every write fails with ``ENOSPC``); the other stream captured."""
    argv, cwd = (case["argv"], case["cwd"]) if isinstance(case, dict) else (case, spec["cwd"])
    device = os.open("/dev/full", os.O_WRONLY)
    streams = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, full: device}
    try:
        done = subprocess.run(
            [sys.executable, "-P", "-c", BOOT, "serve", repr(spec["now"]), spec["fleet"], *argv],
            env=spec["env"],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            timeout=300,
            check=False,
            **streams,
        )
    finally:
        os.close(device)
    other = "stderr" if full == "stdout" else "stdout"
    return {other: getattr(done, other).decode("utf-8", "replace"), "code": done.returncode}


# The file size limit of an ``efbig`` run (bytes): roomy enough for anything else the process
# writes, while its stdout file starts one byte short of it.
FSIZE = 1024


def _at_the_size_limit() -> None:
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    _soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (FSIZE, hard))


def run_efbig(spec: dict, case: list[str] | dict, scratch: Path) -> dict:
    """One served run whose stdout is a file one byte short of the process's file size limit:
    its first write takes one byte, every later one fails with ``EFBIG``."""
    argv, cwd = (case["argv"], case["cwd"]) if isinstance(case, dict) else (case, spec["cwd"])
    scratch.write_bytes(b"z" * (FSIZE - 1))
    with scratch.open("ab") as out:
        done = subprocess.run(
            [sys.executable, "-P", "-c", BOOT, "serve", repr(spec["now"]), spec["fleet"], *argv],
            env=spec["env"],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.PIPE,
            preexec_fn=_at_the_size_limit,
            timeout=300,
            check=False,
        )
    took = scratch.read_bytes()[FSIZE - 1 :]
    scratch.unlink()
    return {
        "stdout": took.decode("utf-8", "replace"),
        "stderr": done.stderr.decode("utf-8", "replace"),
        "code": done.returncode,
    }


def lines(path: str | None) -> int:
    if path is None:
        return 0
    try:
        return len(Path(path).read_text().splitlines())
    except FileNotFoundError:
        return 0


def counted(path: str | None, runs: dict, kind: str, call, *args, **kwargs):
    """``call(*args, **kwargs)``, with how many times it started ``bd`` appended to
    ``runs[kind]``."""
    before = lines(path)
    result = call(*args, **kwargs)
    runs[kind].append(lines(path) - before)
    return result


def digest_under(env: dict) -> str:
    code = "from beadhive import config_store;print(config_store._selecting_env_digest(), end='')"
    done = subprocess.run(
        [sys.executable, "-P", "-c", code],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=300,
        check=True,
    )
    return done.stdout.decode()


def entries(home: Path) -> list[dict]:
    """The entries in the directory, as Python wrote them (a planted file that is not one, a
    link or unparsable bytes, is left out: the test planted it)."""
    directory = home / "state" / "hq-effective-config"
    others = ("host-", "service-")
    found = sorted(p for p in directory.glob("*.json") if not p.name.startswith(others))
    parsed = []
    for path in found:
        if path.is_symlink():
            continue
        try:
            parsed.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return parsed


def unpublished_rule(home: Path) -> dict:
    """What the native reader takes from Python's definition of the unpublished-state line."""
    from beadhive import state_push, state_unpublished

    return {
        "log": state_unpublished.LOG_NAME,
        "tail_bytes": state_unpublished.TAIL_BYTES,
        "marker_suffix": state_unpublished.FLUSH_SUFFIX,
        "line": state_unpublished._LINE.pattern,
        "default_after_s": state_unpublished.threshold_seconds({}),
        "writer_log": state_push.LOG_NAME,
        "writer_marker_suffix": state_push.FLUSH_SUFFIX,
        "paths": [
            str(path.relative_to(home))
            for path in (
                state_unpublished.default_log_path(),
                state_unpublished.default_marker_dir(),
            )
        ],
    }


def main(argv: list[str]) -> int:
    import sysconfig

    spec = json.loads(Path(argv[1]).read_text())
    # This process imports the payload too (for its tables and digests): only ever in the
    # planted world, never in the environment `uv run` started it with.
    os.environ.clear()
    os.environ.update(spec["env"])
    os.chdir(spec["cwd"])
    from beadhive import config_store

    home = Path(spec["env"]["BH_HOME"])
    writer, served, merged, closed_stderr, closed_stdout, after = [], [], [], [], [], []
    full_stdout, full_stderr, efbig_stdout = [], [], []
    service_entries = []
    count = spec.get("bd_count")
    kinds = ("writer", "served", "merged", "closed_stderr", "closed_stdout")
    bd_runs = {kind: [] for kind in (*kinds, "full_stdout", "full_stderr", "efbig_stdout")}
    for at, args in enumerate(spec["runs"]):
        writes = not spec.get("serve_only") and (at == 0 or not spec.get("write_once"))
        if writes:
            if not spec.get("keep_entries"):
                for item in (home / "state" / "hq-effective-config").glob("*.json"):
                    item.unlink()
            if spec.get("service"):
                assert run("service", spec, args)["code"] == 0
                before_writer = entries(home)
            writer.append(counted(count, bd_runs, "writer", run, "write", spec, args))
            if spec.get("service"):
                assert run("service", spec, args)["code"] == 0
                service_entries.append([before_writer, entries(home)])
        else:
            writer.append(None)
        served.append(counted(count, bd_runs, "served", run, "serve", spec, args))
        if spec.get("merged"):
            merged.append(counted(count, bd_runs, "merged", run, "serve", spec, args, merged=True))
        if spec.get("closed_stderr"):
            closed_stderr.append(
                counted(count, bd_runs, "closed_stderr", run_closed, spec, args, "stderr")
            )
        if spec.get("closed_stdout"):
            closed_stdout.append(
                counted(count, bd_runs, "closed_stdout", run_closed, spec, args, "stdout")
            )
        if spec.get("full"):
            full_stdout.append(
                counted(count, bd_runs, "full_stdout", run_full, spec, args, "stdout")
            )
            full_stderr.append(
                counted(count, bd_runs, "full_stderr", run_full, spec, args, "stderr")
            )
        if spec.get("efbig"):
            efbig_stdout.append(
                counted(count, bd_runs, "efbig_stdout", run_efbig, spec, args, Path(spec["efbig"]))
            )
        after.append(entries(home))
    report = {
        "names": {
            "selecting": list(config_store.SHARED_EFFECTIVE_SELECTING_ENV),
            "exact_case": list(config_store.SHARED_EFFECTIVE_EXACT_CASE_ENV),
            "refusing": list(config_store.SHARED_EFFECTIVE_REFUSING_ENV),
            "schema": config_store.SHARED_EFFECTIVE_SCHEMA,
            "dir": config_store.SHARED_EFFECTIVE_DIR,
            "inputs": [name for name, _ in config_store._native_input_paths()],
        },
        "digests": [digest_under(env) for env in spec["digest_envs"]],
        "code": config_store._code_identity(),
        "package": str(Path(config_store.__file__).resolve().parent),
        "purelib": os.path.realpath(sysconfig.get_paths()["purelib"]),
        "writer": writer,
        "served": served,
        "merged": merged,
        "closed_stderr": closed_stderr,
        "closed_stdout": closed_stdout,
        "full_stdout": full_stdout,
        "full_stderr": full_stderr,
        "efbig_stdout": efbig_stdout,
        "entries": after,
        "service_entries": service_entries,
    }
    report["unpublished"] = unpublished_rule(home)
    # A served run as a command of its own, for a test that must signal the process itself.
    report["serve"] = [sys.executable, "-P", "-c", BOOT, "serve", repr(spec["now"]), spec["fleet"]]
    if spec.get("errnos"):
        raised = {}
        for number in spec["errnos"]:
            error = OSError(number, os.strerror(number))
            raised[str(number)] = f"{type(error).__name__}: {error}"
        report["raised"] = raised
    if count is not None:
        report["bd_runs"] = bd_runs
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
