"""``bh host runtime status|switch|confirm|rollback|prune``: thin wrappers (bh-vukgy5).

Host runtime ADR Decision 9 and Rust ADR A13: the switch logic lives once, in the Rust pointer
primitive, run as ``$BH_HOME/launcher/bh-host-launch <subcommand>``. These wrappers only find
that program and run it with the caller's arguments, passing its output, ``--json`` and exit
code through unchanged. They **write nothing** under ``$BH_HOME`` and decide nothing about a
switch; ``tests/test_host_runtime_verbs.py`` holds them to that. They are deleted when the M2
native-ownership table (``bh-fplzbl``) routes the five operations to the native side.

Which program (docs/HOST-RUNTIME.md, "Which binary writes, and the no-launcher bootstrap"):
``$BH_HOME/launcher/bh-host-launch`` when present; else, once, the ``bin/bh`` of the release
``current`` names, or of the switch target when there is no ``current``, invoked under the name
``bh-host-launch`` (the multicall shim dispatches on ``argv[0]``). That rule is
:func:`beadhive.host_runtime_reader.launcher_command`, shared with the reader's repair.

``status`` first reads the state through the reader, which asks ``reconcile`` to repair a
record that is ahead of the pointers, then runs ``bh-host-launch status``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import host_runtime_reader as reader

#: The bh-host-launch subcommands these wrappers run, and nothing else.
SUBCOMMANDS = ("status", "switch", "confirm", "rollback", "prune")

#: No program to run (no launcher and no release to run it from): refused, nothing written.
EXIT_NO_LAUNCHER = 1

Runner = Callable[..., "subprocess.CompletedProcess[Any]"]
Echo = Callable[[str], None]


def _stderr(line: str) -> None:
    print(line, file=sys.stderr)


def delegate(
    home: Path,
    subcommand: str,
    args: Sequence[str] = (),
    *,
    target: str | None = None,
    runner: Runner | None = None,
    echo_err: Echo = _stderr,
) -> int:
    """Run ``bh-host-launch <subcommand> <args>`` for *home*; return its exit code.

    The child inherits stdin, stdout and stderr, so its human or ``--json`` output reaches the
    caller as it wrote it. *target* is the release a ``switch`` names (the fallback when there
    is no ``current``).
    """
    if subcommand not in SUBCOMMANDS:
        raise ValueError(f"not a wrapped bh-host-launch subcommand: {subcommand}")
    found = reader.launcher_command(home, target=target)
    if found is None:
        echo_err(
            f"bh host runtime {subcommand}: no {home / 'launcher' / reader.LAUNCHER_NAME} and "
            "no release to run it from; stage a release first (bh host runtime stage <version>)"
        )
        return EXIT_NO_LAUNCHER
    program, argv0 = found
    try:
        done = (runner or subprocess.run)(
            [argv0, subcommand, *args],
            executable=program,
            env={**os.environ, "BH_HOME": str(home)},
            check=False,
        )
    except OSError as exc:
        echo_err(f"bh host runtime {subcommand}: cannot run {program}: {exc}")
        return EXIT_NO_LAUNCHER
    return int(done.returncode)


#: The subcommands the daemon's health gate runs (:mod:`beadhive.host_runtime_gate`).
GATE_SUBCOMMANDS = ("ready", "confirm", "hold", "rollback")


def run_captured(
    home: Path,
    subcommand: str,
    args: Sequence[str] = (),
    *,
    runner: Runner | None = None,
    timeout: float | None = None,
) -> tuple[int, str]:
    """Run ``bh-host-launch <subcommand> <args>`` for *home* with its output captured.

    The daemon's gate calls it (it has no terminal to inherit). Returns the exit code and the
    output, stderr first. Like :func:`delegate` it decides nothing and writes nothing itself;
    with no program to run it returns :data:`EXIT_NO_LAUNCHER`.
    """
    if subcommand not in GATE_SUBCOMMANDS:
        raise ValueError(f"not a gate bh-host-launch subcommand: {subcommand}")
    found = reader.launcher_command(home)
    if found is None:
        return EXIT_NO_LAUNCHER, "no launcher and no release to run it from"
    program, argv0 = found
    try:
        done = (runner or subprocess.run)(
            [argv0, subcommand, *args],
            executable=program,
            env={**os.environ, "BH_HOME": str(home)},
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return EXIT_NO_LAUNCHER, f"cannot run {program}: {type(exc).__name__}: {exc}"
    output = "\n".join(part.strip() for part in (done.stderr, done.stdout) if part and part.strip())
    return int(done.returncode), output


def _classification_json(home: Path, found: reader.Classification) -> dict[str, Any]:
    """What the reader saw, for a home with nothing that can run ``bh-host-launch status``."""
    return {
        "home": str(home),
        "launcher": None,
        "record_status": found.record_status,
        "unconfirmed": found.unconfirmed,
        "reconcile": {
            "row": found.row,
            "needs_repair": found.needs_repair,
            "inconsistent": found.inconsistent,
            "detail": found.detail,
        },
    }


def status(
    home: Path,
    *,
    as_json: bool = False,
    runner: Runner | None = None,
    echo: Echo = print,
    echo_err: Echo = _stderr,
) -> int:
    """Repair through the reader if needed, then run ``bh-host-launch status``."""
    reading = reader.read(home, runner=runner or subprocess.run)
    repair = reading.repair
    if repair is not None:
        outcome = "did not run" if not repair.ran else f"exited {repair.returncode}"
        echo_err(
            f"the record was ahead of the pointers; {' '.join(repair.command) or 'reconcile'} "
            f"{outcome}{': ' + repair.output if repair.output else ''}"
        )
    if reader.launcher_command(home) is None:
        found = reading.classification
        if as_json:
            echo(json.dumps(_classification_json(home, found), sort_keys=True))
        else:
            echo(f"home: {home}")
            echo("launcher: none (no launcher and no release to run it from)")
            echo(f"record: {found.record_status}; reconcile row: {found.row}")
            if found.detail:
                echo(f"  {found.detail}")
        return 0
    return delegate(home, "status", ["--json"] if as_json else [], runner=runner)


def switch_args(version: str, *, nonce: str | None, state: str | None, as_json: bool) -> list[str]:
    return [version, *_cas(nonce, state), *(["--json"] if as_json else [])]


def confirm_args(*, nonce: str | None, state: str | None, as_json: bool) -> list[str]:
    return [*_cas(nonce, state), *(["--json"] if as_json else [])]


def rollback_args(
    *,
    reason: str | None,
    check_timeout: int | None,
    nonce: str | None,
    state: str | None,
    as_json: bool,
) -> list[str]:
    out = [*(["--reason", reason] if reason else [])]
    if check_timeout is not None:
        out += ["--check-timeout", str(check_timeout)]
    return [*out, *_cas(nonce, state), *(["--json"] if as_json else [])]


def prune_args(*, dry_run: bool, references: Sequence[str], as_json: bool) -> list[str]:
    out = ["--dry-run"] if dry_run else []
    for version in references:
        out += ["--reference-release", version]
    return [*out, *(["--json"] if as_json else [])]


def _cas(nonce: str | None, state: str | None) -> list[str]:
    return [*(["--nonce", nonce] if nonce else []), *(["--state", state] if state else [])]
