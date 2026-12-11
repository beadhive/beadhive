"""The host-config freeze while a switch is unconfirmed (bh-gb9kb7; host runtime ADR Decision 13).

``bh config set`` / ``unset`` of the **host** partition refuse while ``$BH_HOME/switch.json``,
read through the reconcile rule under ``switch.lock`` (:func:`beadhive.host_runtime_reader.read`,
which repairs a stale row through ``bh-host-launch reconcile`` first), is ``pending`` or ``held``,
or is unreadable (fail closed). A config that ``from`` cannot read would break the rollback.
The fleet partition is the fleet reader guard's (Decision 12).

**One exception: ``rollback-refused``.** While the switch is ``held`` with that reason, a
host-partition write is allowed only if ``from``'s own ``bh config validate`` exits **0** on the
resulting config: the candidate is written to a temporary file beside the host config, checked
with ``BH_CONFIG`` naming it, and removed. Any other exit (1, 75, 70, a signal, a timeout) refuses
and nothing is written. That is the way out of ``rollback-refused``: fix the host config until
``from`` accepts it, then ``bh host runtime rollback``.

It never writes ``switch.json``, the pointers or ``launcher/``. Its only write is the
temporary candidate beside the host config (``.<name>.rollback-check-<pid>``, which may be under
``$BH_HOME``), removed after ``from``'s check.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import host_runtime_reader as reader

#: Seconds ``from``'s ``bh config validate`` may take before the write is refused.
CHECK_TIMEOUT_S = 120

Dump = Callable[[Any, Path], None]

#: Runs ``from``'s ``bh config validate`` and the reader's repair; a seam for tests.
_run: reader.Runner = subprocess.run


def refusal(
    candidate: Any,
    *,
    home: Path,
    config_file: Path,
    dump: Dump,
    runner: reader.Runner | None = None,
    timeout: float = CHECK_TIMEOUT_S,
) -> str | None:
    """Why a host-partition write of *candidate* is refused now, or ``None`` when it may go."""
    runner = runner or _run
    if not (home / "switch.json").exists() and not (home / "switch.json").is_symlink():
        return None
    found = reader.read(home, runner=runner).classification
    if not found.frozen:
        return None
    rec = found.record
    if rec is None:
        return (
            "host config writes are frozen: $BH_HOME/switch.json is unreadable, which counts as "
            f"an unconfirmed switch ({found.detail}). Recovery: {_UNREADABLE}"
        )
    switch = f"the switch {rec.from_version} -> {rec.to_version} is `{rec.state}`"
    if found.row == reader.INCONSISTENT:
        return (
            f"host config writes are frozen: {switch} and `current` names neither release "
            f"({found.detail}); point `current` back by hand, then confirm or roll back"
        )
    if rec.state == "held" and rec.reason == "rollback-refused":
        return _from_accepts(
            candidate,
            rec,
            home=home,
            config_file=config_file,
            dump=dump,
            runner=runner,
            timeout=timeout,
        )
    return (
        f"host config writes are frozen while {switch}: {rec.from_version} must still be able "
        "to read the host config for a rollback. Finish the switch first (`bh host runtime "
        "confirm`, or `bh host runtime rollback`, fix the config, switch again)"
    )


_UNREADABLE = (
    "check which release `current` names, then move switch.json aside (for example to "
    "switch.json.bad), or run `$BH_HOME/launcher/bh-host-launch reconcile` once a launcher that "
    "understands the format is in place"
)


def _from_accepts(
    candidate: Any,
    rec: reader.SwitchRecord,
    *,
    home: Path,
    config_file: Path,
    dump: Dump,
    runner: reader.Runner,
    timeout: float,
) -> str | None:
    """The ``rollback-refused`` exception: ``None`` only when ``from``'s validate exits 0."""
    program = home / "releases" / rec.from_version / "bin" / "bh"
    try:
        sealed = program.is_file() and reader.read_seal(home, rec.from_version) is not None
    except OSError:
        sealed = False
    if not sealed:
        return (
            f"host config writes are frozen (held, rollback-refused) and {rec.from_version} is "
            "not a sealed release whose `bh config validate` could check the change"
        )
    check = config_file.with_name(f".{config_file.name}.rollback-check-{os.getpid()}")
    try:
        dump(candidate, check)
        env = {**os.environ, "BH_HOME": str(home), "BH_CONFIG": str(check)}
        try:
            done = runner(
                [str(program), "config", "validate"],
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            code: int | None = done.returncode
            why = f"exited {code}"
        except subprocess.TimeoutExpired:
            code, why = None, f"timed out after {int(timeout)}s"
        except (OSError, subprocess.SubprocessError) as exc:
            code, why = None, f"could not run ({type(exc).__name__})"
    finally:
        check.unlink(missing_ok=True)
    if code == 0:
        return None
    return (
        f"host config writes are frozen (held, rollback-refused): {rec.from_version}'s "
        f"`bh config validate` {why} on the resulting config, and only a config it accepts "
        "(exit 0) may be written. Nothing was written"
    )
