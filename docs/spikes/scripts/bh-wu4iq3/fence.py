"""bh-wu4iq3: the rehearsal fence. Runs a command (with ``bwrap``) with

- its own network namespace (loopback only), so 127.0.0.1:3308 (the live shared server) and
  every per-hive ``bd serve`` port on the host are unreachable;
- the host root bound READ-ONLY, so /data (the live server's data dir) cannot be written;
- a tmpfs over ``$HOME`` (hides ~/.beads, ~/.beadhive, every endpoint record), with only the
  toolchain binaries, the read-only rehearsal SOURCE and this checkout bound back read-only;
- exactly one writable directory, WORK, which must be under /home/bees/scratch-builds/.

Usage, from the checkout root::

    python3 docs/spikes/scripts/bh-wu4iq3/fence.py WORK SOURCE -- command [args...]

``scripts/isolate`` is not used because its tmpfs ``$HOME`` hides the source (a cold copy under
``~/.beadhive/backups``) and its only writable scratch is removed when the command exits.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRATCH_PARENT = "/home/bees/scratch-builds/"
LIVE_PARENT = "/data/bees/beads/"
USAGE = "usage: fence.py WORK SOURCE -- command [args...]"


def main(argv: list[str]) -> None:
    if len(argv) < 4 or argv[2] != "--":
        sys.exit(USAGE)
    work = Path(os.path.realpath(argv[0]))
    source = Path(argv[1]).resolve(strict=True)
    command = argv[3:]
    if not str(work).startswith(SCRATCH_PARENT) or str(work) == SCRATCH_PARENT.rstrip("/"):
        sys.exit(f"fence.py: WORK must be under {SCRATCH_PARENT}, got {work}")
    if str(source).startswith(LIVE_PARENT):
        sys.exit(f"fence.py: refusing a live-store SOURCE ({source})")

    home = Path.home()
    checkout = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
    ).stdout.strip()
    (work / "tmp").mkdir(parents=True, exist_ok=True)

    binds: list[str] = []
    for sub in (".local/bin", ".local/lib/beadhive", ".local/share/dolt-2.7.7", ".nix-profile"):
        path = home / sub
        if path.exists():
            binds += ["--ro-bind", str(path), str(path)]

    args = [
        "bwrap",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--tmpfs", str(home),
        *binds,
        "--ro-bind", checkout, checkout,
        "--ro-bind", str(source), str(source),
        "--bind", str(work), str(work),
        "--unshare-all",
        "--die-with-parent",
        "--clearenv",
        "--setenv", "PATH", f"{home}/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "--setenv", "HOME", str(home),
        "--setenv", "USER", os.environ.get("USER", "bees"),
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "TMPDIR", str(work / "tmp"),
        "--setenv", "MIGPREP_FENCE", "1",
        "--setenv", "MIGPREP_WORK", str(work),
        "--setenv", "MIGPREP_SOURCE", str(source),
        "--chdir", str(work),
        "--",
        *command,
    ]  # fmt: skip
    os.execvp("bwrap", args)


if __name__ == "__main__":
    main(sys.argv[1:])
