"""The half of the live daemon contract scenario that needs no daemon (bh-zy6qll).

``tests/test_daemon_live_contract.py`` runs the scenario as stages, each in a spawned process
under its own parent watchdog. The stage process envelope and the seed stage live here so that
the seed process imports this module and not the test module, whose product, MCP and HTTP
imports cost seconds on a busy host.
"""

from __future__ import annotations

import asyncio
import faulthandler
import json
import os
import signal
import subprocess
import threading
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from beadhive import run as run_mod

LIVE_SCENARIO_HEARTBEAT_SECONDS = 2.0


def _run(
    *argv: str, cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    # No deadline: the exit is the event. The parent watchdog ends a hang, and the death
    # signal keeps a hung child from outliving the terminated scenario process.
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=True,
        preexec_fn=run_mod._die_with_parent,
    )


def _seed_real_hive(workspace: Path, *, on_step: Callable[[str], None]) -> tuple[Path, str]:
    hive = workspace / "github" / "beadhive" / "live-contract"
    hive.mkdir(parents=True)

    def run(*argv: str) -> subprocess.CompletedProcess[str]:
        on_step("seed hive: " + " ".join(argv[:3]))
        return _run(*argv, cwd=hive)

    run("git", "init", "-q")
    run("git", "config", "user.name", "Live Contract")
    run("git", "config", "user.email", "live-contract@example.invalid")
    run(
        "bd",
        "init",
        "--non-interactive",
        "--prefix",
        "lc",
        "--skip-agents",
        "--skip-hooks",
    )
    created = run(
        "bd",
        "create",
        "Live contract seed",
        "--type",
        "task",
        "--priority",
        "1",
        "--json",
    )
    return hive, json.loads(created.stdout)["id"]


async def _seed_real_hive_off_loop(
    workspace: Path, diagnostics: dict[str, Any]
) -> tuple[Path, str]:
    """Seed from a worker thread: heartbeats continue, so a slow child is not a liveness
    failure. The next heartbeat publishes the step the seed is on."""

    return await asyncio.to_thread(
        _seed_real_hive,
        workspace,
        on_step=lambda step: diagnostics.__setitem__("step", step),
    )


def _non_main_threads() -> list[str]:
    return sorted(
        thread.name
        for thread in threading.enumerate()
        if thread is not threading.main_thread() and thread.is_alive()
    )


def _set_scenario_phase(diagnostics: dict[str, Any], phase: str) -> None:
    diagnostics["phase"] = phase
    diagnostics.setdefault("phase_history", []).append(phase)


def _task_states(tasks: dict[str, asyncio.Task[Any]]) -> dict[str, dict[str, Any]]:
    states: dict[str, dict[str, Any]] = {}
    for name, task in tasks.items():
        state: dict[str, Any] = {
            "done": task.done(),
            "cancelled": task.cancelled(),
        }
        if task.done() and not task.cancelled():
            exception = task.exception()
            state["exception"] = None if exception is None else repr(exception)
        states[name] = state
    return states


def _diagnostic_snapshot(
    diagnostics: dict[str, Any], tasks: dict[str, asyncio.Task[Any]] | None = None
) -> dict[str, Any]:
    snapshot = dict(diagnostics)
    if tasks is not None:
        snapshot["task_states"] = _task_states(tasks)
    return snapshot


def _publish_child_diagnostics(
    control: Any,
    diagnostics: dict[str, Any],
    *,
    kind: str,
    tasks: dict[str, asyncio.Task[Any]] | None = None,
) -> None:
    try:
        control.send(
            {
                "kind": kind,
                "diagnostics": _diagnostic_snapshot(diagnostics, tasks),
            }
        )
    except (BrokenPipeError, EOFError, OSError):
        # The parent owns the watchdog and may already be reaping this process.
        pass


async def _publish_live_scenario_heartbeats(
    control: Any,
    diagnostics: dict[str, Any],
    tasks: dict[str, asyncio.Task[Any]],
) -> None:
    while True:
        await asyncio.sleep(LIVE_SCENARIO_HEARTBEAT_SECONDS)
        diagnostics["heartbeat_count"] = int(diagnostics.get("heartbeat_count", 0)) + 1
        diagnostics["heartbeat_phase"] = diagnostics["phase"]
        _publish_child_diagnostics(
            control,
            diagnostics,
            kind="heartbeat",
            tasks=tasks,
        )


def _step_publishers(
    control: Any, diagnostics: dict[str, Any], tasks: dict[str, asyncio.Task[Any]]
) -> tuple[Callable[[str], None], Callable[[str], None]]:
    """``(set_step, set_phase)`` for one stage."""

    def set_step(label: str) -> None:
        """Name the wait about to start, so that a watchdog expiry can report it."""

        diagnostics["step"] = label
        _publish_child_diagnostics(
            control,
            diagnostics,
            kind="progress",
            tasks=tasks,
        )

    def set_phase(phase: str) -> None:
        _set_scenario_phase(diagnostics, phase)
        set_step(phase)

    return set_step, set_phase


def _scenario_environment(tmp_path: Path) -> tuple[Path, Path]:
    """Point this stage process, and all it starts, at the scenario's home and workspace."""

    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    os.environ["BH_HOME"] = str(home)
    os.environ["GIT_WORKSPACE"] = str(workspace)
    os.environ["OTEL_SDK_DISABLED"] = "true"
    return home, workspace


def _scenario_stage_process(
    body: Callable[..., Awaitable[Any]],
    conclude: Callable[[Any], Any],
    tmp_path_text: str,
    inputs: dict[str, Any],
    control: Any,
) -> None:
    """Own one complete async stage of the live scenario and publish one terminal envelope."""

    import traceback

    if hasattr(signal, "SIGUSR1"):
        faulthandler.register(signal.SIGUSR1, all_threads=True)
    diagnostics: dict[str, Any] = {
        "heartbeat_count": 0,
        "phase": "child-bootstrap",
        "phase_history": ["child-bootstrap"],
        "task_states": {},
    }
    _publish_child_diagnostics(control, diagnostics, kind="progress")
    try:
        state = asyncio.run(
            _run_live_contract_scenario(
                body,
                Path(tmp_path_text),
                diagnostics,
                control=control,
                **inputs,
            )
        )
        result = conclude(state)
        control.send(
            {
                "kind": "passed",
                "diagnostics": _diagnostic_snapshot(diagnostics),
                "result": result,
            }
        )
    except BaseException:
        diagnostics.setdefault("failure_phase", diagnostics["phase"])
        try:
            control.send(
                {
                    "kind": "failed",
                    "diagnostics": _diagnostic_snapshot(diagnostics),
                    "traceback": traceback.format_exc(),
                }
            )
        finally:
            control.close()
        raise SystemExit(1) from None
    else:
        control.close()


def _conclude_clientside_stage(result: Any) -> Any:
    """A stage with no daemon in it leaves no thread behind either."""

    assert _non_main_threads() == []
    return result


async def _run_live_contract_scenario(
    body: Callable[..., Awaitable[Any]],
    tmp_path: Path,
    diagnostics: dict[str, Any],
    *,
    control: Any,
    **inputs: Any,
) -> Any:
    tasks: dict[str, asyncio.Task[Any]] = {}
    heartbeat = asyncio.create_task(
        _publish_live_scenario_heartbeats(control, diagnostics, tasks),
        name="live-contract-diagnostics-heartbeat",
    )
    try:
        return await body(
            tmp_path,
            diagnostics,
            control=control,
            tasks=tasks,
            **inputs,
        )
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat


async def _run_seed_stage_body(
    tmp_path: Path,
    diagnostics: dict[str, Any],
    *,
    control: Any,
    tasks: dict[str, asyncio.Task[Any]],
) -> dict[str, str]:
    _set_step, set_phase = _step_publishers(control, diagnostics, tasks)
    set_phase("scenario-setup")
    home, workspace = _scenario_environment(tmp_path)
    home.mkdir()
    hive, bead_id = await _seed_real_hive_off_loop(workspace, diagnostics)
    set_phase("seed-complete")
    return {"hive": str(hive), "bead_id": bead_id}
