#!/usr/bin/env python3
"""After a release push, run the ``rust`` attest key once on the release tree, in the background,
so later changes that do not touch rust carry from it (bh-mv65ha).

Usage:
  scripts/release_seed_rust.py start TAG [--hive HIVE]   (``just release``'s last step)
  scripts/release_seed_rust.py run SHA [--hive HIVE]     (the background process ``start`` starts)

A release tree is proven on GitHub, so this host holds no ``rust`` run of its own for it, and
carries read local runs only.  A carried verdict on the release tree is no substitute: it names
an older tree as its source, and the version bump in ``Cargo.*`` lies between the two.

``start`` returns at once and always exits 0: the release is already published.  It starts
nothing when this host is not Linux, is quiet (``bh host quiesce``), has the validation bypass
on, does not run attest keys, or already holds a run of ``rust`` for the tree, green or red.

``run`` is one ordinary clean-checkout validation run of the key's own command
(:func:`beadhive.worktree.clean_checkout`): it takes a host validation slot, records the run and
the verdict as every gate does, and removes its checkout.  It takes no release or landing lock.
Interrupted (``kill -TERM -PID``, SIGHUP, Ctrl-C) it records no verdict; a killed or rebooted
run records none either, and the next clean checkout reaps what it left.

A script and not a ``bh`` verb: a new verb or flag changes the published operation catalog.
It runs this tree's own code."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from beadhive import (
    config,
    config_work_settings,
    private_paths,
    registry,
    release,
    selective_validation,
    validation_bypass,
    validation_ledger,
    worktree,
)
from beadhive.bootstrap.impact import attest_keys
from beadhive.modules.work.application import host_quiesce
from beadhive.modules.work.domain.landing_boundary import release_label

KEY = "rust"
_PREFIX = "· release rust run:"
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


@dataclass(frozen=True)
class Target:
    """The one run to make: ``cmd`` (the key's own command) on the commit ``sha``."""

    entry: dict
    cfg: dict
    main: Path
    sha: str
    cmd: str


def target(rev: str, hive: str) -> tuple[Target | None, str]:
    """``(target, "")``, or ``(None, why nothing is to be run)``; ``why`` is empty on a hive
    that has no ``rust`` key to carry."""
    entry, _gate, refusal = release._resolve(hive, "")
    if refusal:
        return None, refusal
    cfg = config.load()
    if not (
        config.gate_model(cfg, entry) == "keys" and selective_validation.configured(cfg, entry)
    ):
        return None, ""
    keys = attest_keys(config_work_settings.attest_config(cfg, entry))
    key = next((k for k in keys if k.name == KEY and not k.is_disabled()), None)
    if key is None:
        return None, ""
    if not sys.platform.startswith("linux"):
        return None, (
            f"skipped on {sys.platform}: a result counts only on the host that ran it, and "
            "landings run on the Linux host"
        )
    if validation_bypass.enabled(cfg, entry):
        return None, "skipped: the validation bypass is on"
    main = registry.hive_dir(entry)
    sha = release._commit_of(main, rev)
    if not sha:
        return None, f"skipped: {rev!r} does not name a commit in {main}"
    held = validation_ledger.verdict(entry, sha, key.cmd, cfg=cfg)
    # "none" (interrupted, exit 75, a run still going) is no result: run.
    colour = {"green": "green", "red": "RED"}.get((held or {}).get("verdict", ""))
    if colour:
        return None, f"nothing to run: this tree already has a {colour} local `{key.cmd}`"
    return Target(entry, cfg, main, sha, key.cmd), ""


def _outside_venv(environ) -> dict[str, str]:
    """``environ`` without the virtualenv ``uv run`` put this process in: the key runs with the
    ``PATH`` a ``bh work check`` gives it, not this checkout's ``.venv`` ahead of it."""
    env = dict(environ)
    venv = env.pop("VIRTUAL_ENV", "")
    if venv:
        own = os.path.join(venv, "bin")
        parts = env.get("PATH", "").split(os.pathsep)
        env["PATH"] = os.pathsep.join(part for part in parts if part != own)
    return env


def start(tag: str, hive: str) -> None:
    """Start ``run`` detached and say where its log is."""
    found, why = target(tag, hive)
    if found is None:
        if why:
            print(f"{_PREFIX} {why}")
        return
    quiet = host_quiesce.check("the release rust run")
    if quiet:
        print(f"{_PREFIX} not started\n{quiet}")
        return
    log = private_paths.repo_private_path(
        found.main, "release", "seed-rust", f"{release_label(found.sha)}.log"
    )
    if log is None or private_paths.ensure_repo_private_root(found.main) is None:
        print(f"{_PREFIX} not started: {found.main} has no private release root for its log")
        return
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-u", str(Path(__file__).resolve()), "run", found.sha]
    argv += ["--hive", str(found.entry["prefix"])]
    with open(log, "ab") as out, open(os.devnull, "rb") as devnull:
        proc = subprocess.Popen(
            argv,
            cwd=str(found.main),
            env=_outside_venv(os.environ),
            stdin=devnull,
            stdout=out,
            stderr=out,
            start_new_session=True,
        )
    print(
        f"→ {_PREFIX[2:]} `{found.cmd}` on {found.sha[:12]} in the background (pid {proc.pid}), "
        "so later changes that do not touch rust carry from it\n"
        f"  log: {log}\n"
        f"  stop: kill -TERM -{proc.pid}"
    )


def _stop(signum, _frame) -> None:
    """Take the whole run down and unwind: the clean checkout then records an interrupted run,
    no verdict, and removes its worktree."""
    for stop in _STOP_SIGNALS:
        signal.signal(stop, signal.SIG_IGN)
    if os.getpgrp() == os.getpid():  # ``start`` made us the leader of our own group
        os.killpg(os.getpgrp(), signal.SIGTERM)
    raise KeyboardInterrupt(f"signal {signum}")


def run(sha: str, hive: str) -> int:
    for stop in _STOP_SIGNALS:
        signal.signal(stop, _stop)
    found, why = target(sha, hive)
    if found is None:
        if why:
            print(f"{_PREFIX} {why}")
        return 0
    try:
        rc = worktree.clean_checkout(
            found.entry,
            found.sha,
            found.cmd,
            found.cfg,
            reuse=True,
            bead=release_label(found.sha),  # how `bh host quiesce status` names it
        )
    except KeyboardInterrupt as exc:
        print(f"{_PREFIX} interrupted ({exc}): nothing was recorded")
        return 130
    if rc == 0:
        print(f"✓ {_PREFIX[2:]} `{found.cmd}` is green on {found.sha[:12]}")
    else:
        print(
            f"✗ {_PREFIX[2:]} `{found.cmd}` ended {rc} on {found.sha[:12]}. The release stays "
            "published; no later change carries rust from this tree."
        )
    return rc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release_seed_rust.py")
    verbs = parser.add_subparsers(dest="verb", required=True)
    for verb, arg in (("start", "tag"), ("run", "sha")):
        sub = verbs.add_parser(verb)
        sub.add_argument(arg)
        sub.add_argument("--hive", default="")
    args = parser.parse_args(argv)
    if args.verb == "run":
        with config.process_load_memo():
            return run(args.sha, args.hive)
    try:
        with config.process_load_memo():
            start(args.tag, args.hive)
    except Exception as exc:  # noqa: BLE001 -- the release is published; never make it look failed
        print(f"⚠ release rust run: not started ({type(exc).__name__}: {exc})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
