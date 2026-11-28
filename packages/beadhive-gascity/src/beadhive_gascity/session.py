"""The gc session program: what the city's `bh-seat` provider runs in each tmux pane.

    <python> -m beadhive_gascity.session --spool <dir>

It reads the inputs `schedule()` left for this session (`<dir>/$GC_ALIAS.json`) and replaces
itself with the seat manager (`python -m beadhive.runtime.manager ...`), so the manager is the
pane's process, as the manager requires. The environment is the one the runtime recorded from
the loop, plus gc's own `GC_*` variables and the terminal variables tmux set. Everything else gc
put there is dropped, in particular `BEADS_ACTOR`, `BEADS_DOLT_AUTO_START` and the other `BEADS_*`
and `BD_*` values that point bd at the city's own store.

When there is nothing to run (no inputs, or the turn was already settled and its inputs retired)
the program asks gc to close this session and waits for the stop. gc 1.5.1 sometimes starts a
replacement session under the same alias after `gc session close`; this is what ends it.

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

__all__ = ["main", "session_env"]

#: Kept from the environment gc gave the pane.
_KEEP_PREFIXES = ("GC_",)
_KEEP_NAMES = frozenset({"TERM", "TMUX", "TMUX_PANE", "COLORTERM", "TERM_PROGRAM"})

#: How long a session with nothing to run waits for gc's stop before it exits by itself.
RETIRE_WAIT_SECONDS = 120.0

EXIT_USAGE = 2
EXIT_INSECURE = 3


def session_env(gc_env: dict[str, str], recorded: dict[str, str]) -> dict[str, str]:
    """The manager's environment: gc's `GC_*` and terminal variables, then the loop's."""
    env = {
        key: value
        for key, value in gc_env.items()
        if key.startswith(_KEEP_PREFIXES) or key in _KEEP_NAMES
    }
    env.update(recorded)
    return env


def _retire_self(gc_env: dict[str, str], wait: float) -> int:
    gc_bin = gc_env.get("GC_BIN") or "gc"
    session = gc_env.get("GC_SESSION_ID") or gc_env.get("GC_ALIAS") or ""
    city = gc_env.get("GC_CITY") or gc_env.get("GC_CITY_PATH") or ""
    if session:
        argv = [gc_bin, "session", "close", session]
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
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m beadhive_gascity.session")
    parser.add_argument("--spool", required=True, help="the runtime's plugins.gascity.spool_dir")
    args = parser.parse_args(argv)
    gc_env = dict(os.environ)
    alias = gc_env.get("GC_ALIAS", "")
    if not spool.is_alias(alias):
        # Not a session the runtime asked for (no alias, or another template's): run nothing.
        print("beadhive-gascity: GC_ALIAS is not a beadhive session alias", file=sys.stderr)
        return EXIT_USAGE
    try:
        doc = spool.read(Path(args.spool), alias)
    except spool.InsecureSpool as exc:
        # Someone else could have written this argv: run nothing at all.
        print(f"beadhive-gascity: refusing to run: {exc}", file=sys.stderr)
        return EXIT_INSECURE
    except (OSError, ValueError):
        doc = None
    if not doc or doc.get("retired") or not doc.get("argv"):
        return _retire_self(gc_env, RETIRE_WAIT_SECONDS)
    command = [str(part) for part in doc["argv"]]
    env = session_env(gc_env, {str(k): str(v) for k, v in (doc.get("env") or {}).items()})
    os.execve(command[0], command, env)
    return 0  # pragma: no cover - execve does not return


if __name__ == "__main__":
    raise SystemExit(main())
