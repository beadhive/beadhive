"""check-all-native's attest-* recipes side by side under engine local (bh-qhrl6).

``just check-all-native`` discovers its ``attest-*`` recipes and, only when
``BH_VALIDATION_BROKER_ENGINE`` names an engine other than ``slots``, hands them to
``python -m beadhive.validation_recipes <recipe>...`` instead of running them one by one. (A clean
checkout validation exports ``BH_VALIDATION_BROKER_ENGINE=local`` when the hive's config selects
the local engine, so the config reaches the recipe too.) Under ``slots`` the recipe never calls
this module.

Here the recipes are the gate's keys, submitted as one gate group through the same runner as the
evaluator's (:func:`beadhive.validation_side_by_side.run_group`): one shared checkout (the current
one, which is the gate's clean checkout, or a run directory in the granted execution root), the
per-tree ``work.validation_broker.setup`` commands under the first grant (no verify init rules run
here), those commands and each recipe launched with
:func:`~beadhive.validation_key_runner.key_environ` (the isolation port's ``gate`` allow-list from
the checkout's own profile file, plus ``BH_GRANT_CPUS`` and friends), the same failure policy (the
group finishes; ``BH_VALIDATION_FAIL_FAST`` stops further recipes starting) and the same per-key
and group wall report. Each recipe's output lines are prefixed with ``[<key>]``.

If the local engine is not selected, is unavailable, or fails, the recipes it did not run go
through ``just <recipe>`` one at a time in declaration order, stopping at the first failure, as
the recipe's own loop does; that is announced on stderr. Exit status: the first failing recipe's
(in declaration order), else 0.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from beadhive_validation_broker import BrokerPort, Grant, current_owner

from . import validation_broker_engine, validation_reservations, validation_run_root
from .adapters import process_tree
from .validation_key_runner import (
    EnvAllowList,
    SetupRunner,
    gate_allow_list,
    key_environ,
    run_setup,
    subprocess_setup,
)
from .validation_side_by_side import (
    GroupKey,
    KeyOutcome,
    group_priority,
    run_group,
    summary_lines,
)

__all__ = ["RecipeExec", "RecipeGroups", "main", "run_recipes", "subprocess_recipe"]

RECIPE_PREFIX = "attest-"

#: Runs ``just <recipe>`` in a checkout with an environment, labelling output; its exit code.
RecipeExec = Callable[[str, Path, Mapping[str, str] | None, str], int]

_PRINT = threading.Lock()


def _say(line: str, *, err: bool = False) -> None:
    with _PRINT:
        print(line, file=sys.stderr if err else sys.stdout, flush=True)


#: Seconds a recipe group gets after SIGTERM before SIGKILL (env override below).
GRACE_ENV = "BH_RECIPE_TERM_GRACE_SECONDS"
DEFAULT_GRACE_SECONDS = 10.0
#: Signals that stop the runner: forwarded to every live recipe's process group (bh-s0j7va).
FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGINT)


def _just(recipe: str) -> list[str]:
    return ["just", recipe]


def _grace_from_env() -> float:
    try:
        return max(0.0, float(os.environ.get(GRACE_ENV, DEFAULT_GRACE_SECONDS)))
    except ValueError:
        return DEFAULT_GRACE_SECONDS


class RecipeGroups:
    """Runs recipes each in its own process group and stops them when the runner is signalled.

    Recipes run in broker worker threads, so the signal handling is runner level: :meth:`installed`
    puts SIGTERM/SIGINT handlers on the main thread (restoring the previous ones) that call
    :meth:`deliver`, which SIGTERMs every live recipe group, waits up to ``grace`` on ``clock``,
    then SIGKILLs what is left, through the one tree-kill shared with the test watchdog
    (:func:`~beadhive.adapters.process_tree.terminate`). Each recipe thread then sees its child and
    returns ``128 + signal``, so the broker grant is released by the normal report path; a recipe
    that has not started when the signal lands is not started and returns the same code.
    """

    def __init__(
        self,
        *,
        grace: float | None = None,
        clock: process_tree.Clock | None = None,
        argv: Callable[[str], list[str]] = _just,
    ) -> None:
        self.grace = _grace_from_env() if grace is None else grace
        self.clock = clock or process_tree.SystemClock()
        self.argv = argv
        self.signum: int | None = None
        self._lock = threading.RLock()  # a handler may run while this thread holds it
        self._groups: set[int] = set()

    def run(self, recipe: str, cwd: Path, env: Mapping[str, str] | None, label: str) -> int:
        """:data:`RecipeExec` over ``just``; ``env=None`` inherits this process's environment and
        output, exactly as the recipe's own loop runs a recipe."""
        if self.signum is not None:
            return 128 + self.signum
        piped = env is not None
        child = subprocess.Popen(
            self.argv(recipe),
            cwd=cwd,
            env=dict(env) if env is not None else None,
            start_new_session=True,  # its own process group: pgid == child.pid
            stdout=subprocess.PIPE if piped else None,
            stderr=subprocess.STDOUT if piped else None,
            text=piped or None,
            errors="replace" if piped else None,
        )
        with self._lock:
            self._groups.add(child.pid)
            late = self.signum is not None
        try:
            if late:  # the signal landed between the check above and the registration
                self._stop([child.pid])
            if piped:
                assert child.stdout is not None
                for line in child.stdout:
                    _say(f"[{label}] {line.rstrip()}")
            rc = child.wait()
        finally:
            with self._lock:
                self._groups.discard(child.pid)
            if child.stdout is not None:
                child.stdout.close()
        return 128 + self.signum if self.signum is not None else rc

    def deliver(self, signum: int) -> None:
        """Stop every live recipe group for ``signum``; later signals are ignored."""
        with self._lock:
            if self.signum is not None:
                return
            self.signum = int(signum)
            groups = sorted(self._groups)
        self._stop(groups)

    def _stop(self, groups: Sequence[int]) -> None:
        wanted = set(groups)

        def select() -> list[process_tree.Proc]:
            rows = process_tree.snapshot()
            tree = {row.pid for row in process_tree.subtree(wanted, rows)}
            return [
                row
                for row in rows
                if process_tree.alive(row) and (row.pid in tree or row.pgrp in wanted)
            ]

        def group_signal(sig: signal.Signals) -> None:
            for group in wanted:
                process_tree.signal_process_group(group, sig)

        process_tree.terminate(select, grace=self.grace, clock=self.clock, also=group_signal)

    @contextmanager
    def installed(self) -> Iterator[None]:
        """Forward SIGTERM/SIGINT to the live recipe groups; the previous handlers come back on
        exit. Handlers can only be set from the main thread: elsewhere this is a no-op."""
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        previous = {
            sig: signal.signal(sig, lambda signum, _frame: self.deliver(signum))
            for sig in FORWARDED_SIGNALS
        }
        try:
            yield
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


_GROUPS = RecipeGroups()


def subprocess_recipe(recipe: str, cwd: Path, env: Mapping[str, str] | None, label: str) -> int:
    """:data:`RecipeExec` over ``just`` in its own process group, stopped when the runner is
    signalled (:class:`RecipeGroups`)."""
    return _GROUPS.run(recipe, cwd, env, label)


@dataclass
class _RecipeWorkspace:
    root: str | None
    checkout: Path
    run: RecipeExec
    allow_list: EnvAllowList
    overlay: Mapping[str, str] = field(default_factory=dict)

    def execute(self, key: GroupKey, grant: Grant, admission: object = None) -> int:
        env = key_environ(grant, self.allow_list, self.overlay)
        return self.run(key.command, self.checkout, env, key.name)


def _sequential(recipes: Sequence[str], cwd: Path, run: RecipeExec) -> int:
    for recipe in recipes:
        rc = run(recipe, cwd, None, recipe.removeprefix(RECIPE_PREFIX))
        if rc != 0:
            return rc
    return 0


def run_recipes(
    recipes: Sequence[str],
    *,
    cfg: dict,
    entry=None,
    cwd: Path,
    engine: BrokerPort | None,
    run: RecipeExec = subprocess_recipe,
    setup_runner: SetupRunner = subprocess_setup,
    fail_fast: bool = False,
    subject: str | None = None,
) -> int:
    """Run ``recipes`` side by side through ``engine``, or one by one when it is ``None``.

    A recipe still waiting for its grant says so (``validation_broker_engine.wait_progress``);
    ``subject`` (the bead under validation) labels the gate's jobs in the broker's queue view.
    """
    if engine is None:
        return _sequential(recipes, cwd, run)
    settings = validation_broker_engine.broker_settings(cfg, entry)
    setup = settings.setup
    keys = []
    for recipe in recipes:
        name = recipe.removeprefix(RECIPE_PREFIX)
        keys.append(
            GroupKey(
                name=name,
                command=recipe,
                reservation=validation_reservations.resolve_reservation(name, cfg, entry),
                expected_seconds=validation_reservations.expected_seconds(name, cfg, entry),
            )
        )
    group = f"check-all-native:{os.getpid()}"

    @contextmanager
    def workspace(grant: Grant) -> Iterator[_RecipeWorkspace]:
        if grant.root is None:
            allow_list = gate_allow_list(cwd)  # fails closed before the setup job starts
            run_setup(setup, cwd, key_environ(grant, allow_list), setup_runner)
            yield _RecipeWorkspace(None, cwd, run, allow_list)
            return
        with validation_run_root.run_directory(
            grant.root, source=cwd, commit="HEAD", job_id=group
        ) as space:
            overlay = {"TMPDIR": str(space.tmp)}
            allow_list = gate_allow_list(space.checkout)
            run_setup(setup, space.checkout, key_environ(grant, allow_list, overlay), setup_runner)
            yield _RecipeWorkspace(grant.root, space.checkout, run, allow_list, overlay)

    def report(outcome: KeyOutcome) -> None:
        if outcome.rc is None:
            _say(f"  · {outcome.name}: not run — fail-fast")
            return
        mark = "✓" if outcome.rc == 0 else "✗"
        state = "green" if outcome.rc == 0 else f"red (exit {outcome.rc})"
        _say(f"  {mark} {outcome.name}: {state} ({outcome.wall_s:.3f}s)")

    _say(f"check-all-native: {len(keys)} attest recipe(s) side by side (local validation broker)")
    result = run_group(
        engine,
        keys,
        group=group,
        priority=group_priority("check-all-native", os.environ),
        owner=current_owner(),
        workspace=workspace,
        report=report,
        fail_fast=fail_fast,
        warn=lambda line: _say(line, err=True),
        laggard_first=settings.packer.laggard_first,
        progress=validation_broker_engine.wait_progress(engine),
        subject=subject,
    )
    for line in summary_lines(result):
        _say(line)
    by_recipe = {key.command: key.name for key in keys}
    failed = [
        recipe
        for recipe in recipes
        if (outcome := result.outcomes.get(by_recipe[recipe])) is not None and outcome.rc
    ]
    if failed:
        return result.outcomes[by_recipe[failed[0]]].rc or 1
    if result.stopped_after:
        return 1
    fallback = [recipe for recipe in recipes if by_recipe[recipe] in result.fallback]
    if fallback:
        _say(
            f"! check-all-native: {len(fallback)} recipe(s) fall back to one-by-one runs: "
            f"{', '.join(fallback)}",
            err=True,
        )
    return _sequential(fallback, cwd, run)


def _context() -> tuple[dict, object]:
    """The host config and the hive owning the current directory; ``({}, None)`` when unknown."""
    try:
        from . import registry
        from .config_work_settings import load

        cfg = load()
    except Exception:  # noqa: BLE001 - no readable config: defaults, env override only
        return {}, None
    try:
        return cfg, registry.current_hive(cfg)
    except Exception:  # noqa: BLE001 - no hive: default reservations, no per-key override
        return cfg, None


def _subject(cwd: Path) -> str | None:
    """The bead under validation: ``BH_BEAD_ID``, else the bead branch checked out in ``cwd``."""
    bead = os.environ.get("BH_BEAD_ID", "").strip()
    if bead:
        return bead
    try:
        branch = subprocess.run(
            ["git", "symbolic-ref", "--short", "-q", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:
        return None
    return validation_broker_engine.subject_of(branch)


def main(argv: Sequence[str] | None = None) -> int:
    recipes = list(sys.argv[1:] if argv is None else argv)
    if not recipes:
        _say("check-all-native: no attest-* recipes given", err=True)
        return 1
    cfg, entry = _context()
    engine = validation_broker_engine.local_engine(
        cfg, entry=entry, warn=lambda line: _say(line, err=True)
    )
    if engine is None:
        _say("check-all-native: running the attest recipes one by one (slots engine)", err=True)
    from .selective_validation import fail_fast_enabled

    with _GROUPS.installed():
        return run_recipes(
            recipes,
            cfg=cfg,
            entry=entry,
            cwd=Path.cwd(),
            engine=engine,
            fail_fast=fail_fast_enabled(cfg, entry),
            subject=_subject(Path.cwd()) if engine is not None else None,
        )


if __name__ == "__main__":
    raise SystemExit(main())
