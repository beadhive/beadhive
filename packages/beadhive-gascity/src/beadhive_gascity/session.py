"""The gc session program: what the city's `bh-seat` provider runs in each tmux pane.

    <python> -m beadhive_gascity.session --spool <dir>

It reads the inputs `schedule()` left for this session (`<dir>/$GC_ALIAS.json`) and replaces
itself with the seat manager (`python -m beadhive.runtime.manager ...`), so the manager is the
pane's process, as the manager requires. The environment is the one the runtime recorded from
the loop, plus gc's own `GC_*` variables and the terminal variables tmux set. Everything else gc
put there is dropped, in particular `BEADS_ACTOR`, `BEADS_DOLT_AUTO_START` and the other `BEADS_*`
and `BD_*` values that point bd at the city's own store.

Before it execs, it takes the session's start gate (:func:`beadhive_gascity.spool.take_gate`).
The runtime takes the same gate when it ends a turn whose manager never started, so either this
program starts the manager or the runtime reports the turn over, never both. A program that
loses the gate runs nothing.

Whenever it runs nothing (no inputs, a retired turn, a lost gate, an insecure spool, an alias
that is not ours, a manager it could not exec) the program prints why on stderr and, when it can
show the session is its own, asks gc to close it and waits for the stop. It can show that only
when `$GC_ALIAS` is a beadhive alias and this process is the tmux pane's own process (tmux's
`pane_pid` for `$TMUX_PANE`); run by hand, from a seat that inherited `GC_*`, or inside another
gc session, it closes nothing. gc 1.5.1 sometimes starts a replacement session under the same
alias after `gc session close`; this is what ends it. A refusal thus also ends its own gc
session, which the runtime reads as a turn that ended before a seat manager started.

Standard library only, and it never imports beadhive: it must start in any interpreter that can
run the manager, and the manager does the rest.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import spool

__all__ = ["main", "own_session", "session_env"]

#: Kept from the environment gc gave the pane.
_KEEP_PREFIXES = ("GC_",)
_KEEP_NAMES = frozenset({"TERM", "TMUX", "TMUX_PANE", "COLORTERM", "TERM_PROGRAM"})

#: How long a session with nothing to run waits for gc's stop before it exits by itself.
RETIRE_WAIT_SECONDS = 120.0

EXIT_USAGE = 2
EXIT_INSECURE = 3
EXIT_NO_START = 4


def session_env(gc_env: dict[str, str], recorded: dict[str, str]) -> dict[str, str]:
    """The manager's environment: gc's `GC_*` and terminal variables, then the loop's."""
    env = {
        key: value
        for key, value in gc_env.items()
        if key.startswith(_KEEP_PREFIXES) or key in _KEEP_NAMES
    }
    env.update(recorded)
    return env


def _pane_pid(pane: str) -> int | None:
    """The pid tmux started for *pane* (the server is found through ``$TMUX``), or ``None``."""
    try:
        done = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pane, "#{pane_pid}"],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (done.stdout or "").strip()
    return int(text) if done.returncode == 0 and text.isdigit() else None


def own_session(gc_env: dict[str, str]) -> str | None:
    """The alias of the gc session whose pane program this process is, or ``None`` when that
    cannot be shown (and then nothing may be closed)."""
    alias = gc_env.get("GC_ALIAS", "")
    pane = gc_env.get("TMUX_PANE", "")
    if not spool.is_alias(alias) or not pane or not gc_env.get("TMUX"):
        return None
    return alias if _pane_pid(pane) == os.getpid() else None


def _retire_self(gc_env: dict[str, str], wait: float, code: int = 0) -> int:
    alias = own_session(gc_env)
    if alias is None:
        return code  # not provably our own session: close nothing, and no stop will come
    gc_bin = gc_env.get("GC_BIN") or "gc"
    city = gc_env.get("GC_CITY") or gc_env.get("GC_CITY_PATH") or ""
    argv = [gc_bin, "session", "close", alias]
    if city:
        argv += ["--city", city]
    try:
        # Its own session: the close stops this pane, and must outlive it.
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass
    stopped: list[int] = []
    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, lambda s, _f: stopped.append(s))
    deadline = time.monotonic() + wait
    while not stopped and time.monotonic() < deadline:
        time.sleep(0.2)
    return code


def _refuse(gc_env: dict[str, str], message: str, code: int) -> int:
    print(f"beadhive-gascity: {message}", file=sys.stderr, flush=True)
    return _retire_self(gc_env, RETIRE_WAIT_SECONDS, code)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m beadhive_gascity.session")
    parser.add_argument("--spool", required=True, help="the runtime's plugins.gascity.spool_dir")
    args = parser.parse_args(argv)
    gc_env = dict(os.environ)
    alias = gc_env.get("GC_ALIAS", "")
    if not spool.is_alias(alias):
        # Not a session the runtime asked for (no alias, or another template's): run nothing.
        return _refuse(gc_env, "GC_ALIAS is not a beadhive session alias", EXIT_USAGE)
    spool_dir = Path(args.spool)
    try:
        doc = spool.read(spool_dir, alias)
    except spool.InsecureSpool as exc:
        # Someone else could have written this argv: run nothing at all.
        return _refuse(gc_env, f"refusing to run: {exc}", EXIT_INSECURE)
    except (OSError, ValueError):
        doc = None
    if not doc or doc.get("retired") or not doc.get("argv"):
        return _retire_self(gc_env, RETIRE_WAIT_SECONDS)
    try:
        won, gate = spool.take_gate(spool_dir, alias, state=spool.GATE_STARTED)
    except spool.InsecureSpool as exc:
        return _refuse(gc_env, f"refusing to run: {exc}", EXIT_INSECURE)
    except OSError as exc:
        return _refuse(gc_env, f"could not take the start gate: {exc}", EXIT_NO_START)
    if not won:
        # Started once already (gc relaunched an exited session), or the runtime ended the turn.
        return _refuse(gc_env, f"not starting: the turn is {gate.get('state')}", 0)
    command = [str(part) for part in doc["argv"]]
    env = session_env(gc_env, {str(k): str(v) for k, v in (doc.get("env") or {}).items()})
    try:
        os.execve(command[0], command, env)
    except OSError as exc:
        reason = f"could not start the seat manager {command[0]}: {type(exc).__name__}: {exc}"
        try:
            spool.fail_start(spool_dir, alias, reason)
        except OSError:
            pass  # the gate stays "started": the runtime waits for gc or the wall-time cap
        return _refuse(gc_env, reason, EXIT_NO_START)
    return 0  # pragma: no cover - execve does not return


if __name__ == "__main__":
    raise SystemExit(main())
