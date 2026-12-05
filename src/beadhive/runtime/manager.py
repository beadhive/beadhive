"""The seat manager, as an outside runtime uses it (bh-gp4mf): the public way to hand the loop's
``schedule()`` inputs to one supported command, and to read the result back in ``observe()``.

A runtime whose sessions are not child processes of the loop (Gas City, for one) implements
``schedule()`` by starting :func:`command`'s argv as its session program, and ``observe()`` as
:func:`observe`. That is the whole adapter::

    from beadhive.runtime import RoleHandle, manager

    class MyRuntime:
        name = "mine"

        def schedule(self, bead_id, role, *, workspace, instructions, session_id,
                     model=None, decision=None):
            argv = manager.command(bead_id, role, workspace=workspace,
                                   instructions=instructions, session_id=session_id,
                                   model=model, decision=decision)
            my_host.start_session(argv, key=session_id)  # e.g. a gc session's start_command
            return RoleHandle(bead_id=bead_id, session_id=session_id)

        def observe(self, handle):
            return manager.observe(handle, hive_dir=self.hive_dir)

        def on_gate_resolved(self, resolution):
            pass

The command is ``<python> -m beadhive.runtime.manager <flags>`` (:func:`main`). It never claims,
assigns or changes status: the loop has done that. It launches the seat exactly as
``LocalRuntime.schedule`` would for the same inputs (``beadhive.localloop.plan_seat_launch`` and
``spawn_seat``), holds its pipes, turns a stop signal into the stop ladder, and records the
result once: a local record first, then the bead's ``bh.outcome.<session_id>``. The
process-owner details, the ladder and the limits are in :mod:`beadhive.seat_manager` and
docs/RUNTIME-INTEGRATION.md.

Host requirements: start the command so it is the host's tracked process (``exec`` it, with no
``sh -c`` wrapper left as the parent), and give it the same ``BH_HOME`` as the runtime's
``observe()``, since the local records live under it. It writes nothing to stdout or stderr: its
log is ``<state dir>/<session>.log``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from .protocol import RoleHandle, RoleOutcome

#: The module a host runs: ``<python> -m beadhive.runtime.manager``.
MODULE = "beadhive.runtime.manager"

PUBLISH_BEAD = "bead"
PUBLISH_NONE = "none"
PUBLISH_CHOICES = (PUBLISH_BEAD, PUBLISH_NONE)


def default_state_dir() -> Path:
    """``$BH_HOME/seat-manager``: where every manager on this host keeps its session files."""
    from ..config_consumer_ports import work_settings

    return work_settings.home() / "seat-manager"


def hive_dir(entry) -> Path:
    """The directory of the hive *entry* (the ``entry`` a runtime factory is given): where the
    manager publishes a result for that hive, and the ``hive_dir`` to pass to :func:`observe`
    and :func:`check_launch`."""
    from .. import registry

    return Path(registry.hive_dir(entry))


# ---- the routing decision, across the process boundary ------------------------------------------


def decision_document(decision) -> dict | None:
    """A routing decision (``ModelSelection`` or ``ModelBlockedVerdict``) as a JSON document
    :func:`decision_from_document` reads back unchanged. ``None`` for no decision."""
    if decision is None:
        return None
    return {
        "kind": "blocked" if decision.blocked else "selection",
        "role": decision.role,
        "harness": decision.harness,
        **decision.as_dict(),
    }


def decision_from_document(doc: dict | None):
    """The routing decision :func:`decision_document` wrote, or ``None``."""
    if not doc:
        return None
    from .. import model_routing
    from ..complexity import ComplexityTier

    common = {
        "required_tier": ComplexityTier[doc["complexity"]],
        "preferred_model": doc.get("preferred_model"),
        "policy": doc["policy"],
        "role": doc["role"],
        "harness": doc["harness"],
        "availability_source": doc["availability_source"],
        "warnings": tuple(doc.get("warnings") or ()),
    }
    if doc.get("kind") == "blocked":
        return model_routing.ModelBlockedVerdict(
            **common, reason=doc["selection_reason"], remediation=doc.get("remediation", "")
        )
    return model_routing.ModelSelection(
        **common,
        selected_model=doc["selected_model"],
        endpoint=doc.get("endpoint"),
        selection_reason=doc["selection_reason"],
    )


# ---- the command a host starts -------------------------------------------------------------------


def command(
    bead_id: str,
    role: str,
    *,
    workspace,
    instructions,
    session_id: str,
    model: str | None = None,
    decision=None,
    action: str | None = None,
    seat_command: str | None = None,
    bundle: str | None = None,
    harness: str | None = None,
    baml_required: bool = False,
    hive_dir=None,
    publish: str = PUBLISH_BEAD,
    actor: str | None = None,
    state_dir=None,
    soft_grace: float | None = None,
    envelope_grace: float | None = None,
    terminate_grace: float | None = None,
    soft_linger: float | None = None,
    hold_after_result: float | None = None,
    python: str | None = None,
) -> list[str]:
    """The argv that runs one managed seat turn for the loop's ``schedule()`` inputs.

    The first six arguments are ``schedule()``'s own, passed straight through. Everything else
    is optional and defaults the way ``LocalRuntime`` does (``work.dispatch.seat_command``,
    ``seat_bundle`` and the harness from config for the workspace's hive); pass them only to
    override. *baml_required* gives the manager the same per-role launch checks as
    ``bh work loop --baml-required``. *publish* ``none`` keeps the result local, for a runtime
    whose ``observe()`` publishes it (:func:`observe` with a *publisher*)."""
    if publish not in PUBLISH_CHOICES:
        raise ValueError(f"publish must be one of {PUBLISH_CHOICES}, got {publish!r}")
    argv = [python or sys.executable, "-m", MODULE]
    argv += ["--bead", bead_id, "--role", role, "--workspace", str(workspace)]
    argv += ["--instructions", str(instructions), "--session-id", session_id]
    doc = decision_document(decision)
    optional = {
        "--model": model,
        "--decision": json.dumps(doc, sort_keys=True) if doc else None,
        "--action": action,
        "--seat-command": seat_command,
        "--bundle": bundle,
        "--harness": harness,
        "--hive-dir": str(hive_dir) if hive_dir is not None else None,
        "--actor": actor,
        "--state-dir": str(state_dir) if state_dir is not None else None,
        "--soft-grace": soft_grace,
        "--envelope-grace": envelope_grace,
        "--terminate-grace": terminate_grace,
        "--soft-linger": soft_linger,
        "--hold-after-result": hold_after_result,
    }
    for flag, value in optional.items():
        if value is not None:
            argv += [flag, str(value)]
    if baml_required:
        argv.append("--baml-required")
    if publish != PUBLISH_BEAD:
        argv += ["--publish", publish]
    return argv


# ---- the check a runtime's check_launch() makes ------------------------------------------------


def check_launch(
    role: str,
    *,
    hive_dir,
    seat_command: str | None = None,
    env: dict | None = None,
) -> str | None:
    """``check_launch(role)`` for a runtime whose managers start on THIS host with *env* (``None``:
    this process's environment): a refusal naming the seat program when the manager's launch
    for *role* would not find it, else ``None`` (bh-hywm7). The loop calls a runtime's
    ``check_launch`` before each claim, so a missing program refuses with no bead written.

    *seat_command* is what you pass to :func:`command`; ``None`` reads
    ``work.dispatch.seat_command`` for *hive_dir*'s hive, as the manager does. The working
    directory is the bead's worktree, not known before the claim, so a relative program path is
    not judged. A runtime whose sessions start on another host, or with an environment this
    process cannot see, should not offer ``check_launch`` at all: nothing here can know. Never
    runs the seat program."""
    from .. import registry, seat_program
    from ..config_consumer_ports import work_settings as config

    if seat_command is None:
        try:
            cfg = config.load()
        except FileNotFoundError:
            cfg = None
        entry = registry.entry_for_dir(cfg, Path(hive_dir)) if cfg is not None else None
        seat_command = config.dispatch_seat_command(cfg if cfg is not None else {}, entry)
    return seat_program.refusal(seat_command, role, env=env, source=seat_program.MANAGER_SOURCE)


# ---- the read a runtime's observe() makes ------------------------------------------------------


def observe(
    handle: RoleHandle,
    *,
    state_dir=None,
    hive_dir=None,
    actor: str = "",
    publisher: Callable[[dict], bool] | None = None,
    read_bead: Callable[[str, str], RoleOutcome | None] | None = None,
) -> RoleOutcome:
    """``observe()`` for a managed session: the recorded result (``done``, ``blocked``,
    ``handoff`` or ``failed``) once there is one, else ``running``. A status read, never a wait.

    With *hive_dir*, a result recorded locally but not yet on the bead (the manager was killed
    during the bead write) is published here, as *actor*, and a manager on another host is read
    from the bead. A session whose manager started the seat and died without recording answers
    ``failed`` (and gets a crash record), never ``running`` for ever. *publisher* and
    *read_bead* replace the bead write and read (the conformance kit's sink, for one)."""
    from .. import outcome, seat_manager

    if publisher is None and hive_dir is not None:
        publisher = seat_manager.BeadPublisher(hive_dir, actor)
    if read_bead is None and hive_dir is not None:

        def read_bead(bead_id: str, session_id: str) -> RoleOutcome | None:
            return outcome.read(bead_id, session_id, cwd=hive_dir)

    return seat_manager.observe_session(
        handle.bead_id,
        handle.session_id,
        state_dir=state_dir if state_dir is not None else default_state_dir(),
        publisher=publisher,
        read_bead=read_bead,
    )


def manager_running(session_id: str, *, state_dir=None) -> bool:
    """Is a seat manager for *session_id* running on this host right now (it holds the
    session's lock)? ``False`` before any manager started and after the last one ended. A read
    a runtime uses to tell "the host lost track of the session" from "the seat is still running"
    (bh-1kvun). Raises ``OSError`` when the lock cannot be checked, never guesses."""
    from .. import seat_manager

    files = seat_manager.SessionFiles(
        state_dir if state_dir is not None else default_state_dir(), session_id
    )
    if not files.lock_path.exists():
        return False
    fd = files.try_lock()
    if fd is None:
        return True
    seat_manager.SessionFiles.unlock(fd)
    return False


def manager_left_records(session_id: str, *, state_dir=None) -> bool:
    """Did a seat manager for *session_id* record anything on this host: a result, or the marker
    it writes before it spawns a seat? ``False`` means no seat was ever started here. A read
    only; raises ``OSError`` when the state directory cannot be read."""
    from .. import seat_manager

    files = seat_manager.SessionFiles(
        state_dir if state_dir is not None else default_state_dir(), session_id
    )
    return files.record_path.exists() or files.started_path.exists()


# ---- the process -------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=f"python -m {MODULE}",
        description="Run one loop-scheduled seat turn for an outside runtime (bh-gp4mf).",
    )
    p.add_argument("--bead", required=True)
    p.add_argument("--role", required=True)
    p.add_argument("--workspace", required=True)
    p.add_argument("--instructions", required=True)
    p.add_argument("--session-id", required=True, help="the loop's session id")
    p.add_argument("--model", default=None)
    p.add_argument("--decision", default=None, help="a decision_document() JSON object")
    p.add_argument("--action", default="schedule")
    p.add_argument("--seat-command", default=None)
    p.add_argument("--bundle", default=None)
    p.add_argument("--harness", default=None)
    p.add_argument("--baml-required", action="store_true")
    p.add_argument("--hive-dir", default=None)
    p.add_argument("--publish", choices=PUBLISH_CHOICES, default=PUBLISH_BEAD)
    p.add_argument("--actor", default=None)
    p.add_argument("--state-dir", default=None)
    p.add_argument("--soft-grace", type=float, default=None)
    p.add_argument("--envelope-grace", type=float, default=None)
    p.add_argument("--terminate-grace", type=float, default=None)
    p.add_argument("--soft-linger", type=float, default=None)
    p.add_argument("--hold-after-result", type=float, default=None)
    return p


#: Duplicates of the stdio the manager was started with, held open for its whole life and never
#: used. See :func:`_detach_stdio`.
_KEPT_STDIO: list[int] = []


def _detach_stdio(log_path: Path) -> None:
    """stdin from /dev/null, stdout and stderr to the session log. A host's terminal may hang up
    mid-stop (writes then fail with EIO) and typed text is not a channel, so the manager never
    reads or writes the stdio it was started with.

    It does keep that stdio OPEN (a close-on-exec duplicate, so the seat does not inherit it).
    Measured in the Gas City sandbox (bh-gp4mf): when the last descriptor on a tmux pane's
    terminal is closed, tmux takes the pane for dead and the kernel hangs it up, which sent the
    manager SIGHUP 0.2 s after it detached and stopped the turn before the seat started."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    for fd in (0, 1, 2):
        try:
            _KEPT_STDIO.append(os.dup(fd))
        except OSError:
            continue
    null = os.open(os.devnull, os.O_RDONLY)
    out = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.dup2(null, 0)
    os.dup2(out, 1)
    os.dup2(out, 2)
    os.close(null)
    os.close(out)


def main(argv: Sequence[str] | None = None) -> int:
    # Stop signals first, before config is read: a stop before the seat exists must be seen.
    early: list[int] = []
    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, lambda s, _f: early.append(s))
    # An argument error exits 2 here with nothing recorded: without a session id and a bead
    # there is nowhere to record it (docs/RUNTIME-INTEGRATION.md, Limits).
    args = _parser().parse_args(argv)

    from .. import seat_manager

    state_dir = Path(args.state_dir) if args.state_dir else default_state_dir()
    files = seat_manager.SessionFiles(state_dir, args.session_id)
    try:
        _detach_stdio(files.log_path)
        manager = _build_manager(args, state_dir)
    except Exception as exc:  # noqa: BLE001 - a failed setup is recorded, never left "running"
        hive_dir, actor = _publish_target(args)
        publisher = None
        if args.publish == PUBLISH_BEAD:
            publisher = seat_manager.BeadPublisher(hive_dir, actor)
        recorded = seat_manager.record_setup_failure(
            state_dir,
            args.bead,
            args.session_id,
            f"{type(exc).__name__}: {exc}",
            actor=actor,
            publisher=publisher,
        )
        return seat_manager.EXIT_RECORDED if recorded else seat_manager.EXIT_UNRECORDED
    for sig in early:
        manager.request_stop(sig)
    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, lambda s, _f: manager.request_stop(s))
    return asyncio.run(manager.run())


def _publish_target(args) -> tuple[str, str]:
    """Where and as whom a failed setup's record is published: what a normal run would use (the
    registry's hive directory, the workspace's resolved actor) as far as each still resolves,
    else ``--hive-dir`` or the workspace, and a resolved actor, never an empty one."""
    from .. import identity, registry
    from ..config_consumer_ports import work_settings as config

    hive_dir = args.hive_dir
    if not hive_dir:
        try:
            entry = registry.entry_for_dir(config.load(), Path(args.workspace))
            hive_dir = str(registry.hive_dir(entry)) if entry else ""
        except Exception:  # noqa: BLE001 - config is what may have failed: fall back
            hive_dir = ""
    actor = args.actor
    if not actor:
        try:
            actor = identity.resolve_actor(cwd=args.workspace)
        except Exception:  # noqa: BLE001
            actor = identity.resolve_actor()
    return hive_dir or args.workspace, actor


def _build_manager(args, state_dir: Path):
    """The :class:`beadhive.seat_manager.SeatManager` for *args*, defaults filled from config."""
    from .. import identity, registry, seat_manager
    from ..config_consumer_ports import work_settings as config

    try:
        cfg = config.load()
    except FileNotFoundError:
        cfg = None
    entry = registry.entry_for_dir(cfg, Path(args.workspace)) if cfg is not None else None
    defaults = cfg if cfg is not None else {}
    harness = args.harness or config.harness_name(defaults, entry)
    launch_context = None
    if args.baml_required:
        launch_context = _baml_launch_context(cfg, entry, harness, registry)
    request = seat_manager.SeatRequest(
        bead_id=args.bead,
        role=args.role,
        workspace=args.workspace,
        instructions=args.instructions,
        session_id=args.session_id,
        model=args.model,
        decision=decision_from_document(json.loads(args.decision)) if args.decision else None,
        action=args.action,
        seat_command=args.seat_command or config.dispatch_seat_command(defaults, entry),
        seat_bundle=(
            args.bundle if args.bundle is not None else config.dispatch_seat_bundle(defaults, entry)
        ),
        harness=harness,
    )
    actor = args.actor or identity.resolve_actor(cwd=args.workspace)
    publisher = None
    if args.publish == PUBLISH_BEAD:
        hive_dir = args.hive_dir or (registry.hive_dir(entry) if entry else args.workspace)
        publisher = seat_manager.BeadPublisher(hive_dir, actor)
    base = seat_manager.Ladder()

    def pick(name: str) -> float:
        value = getattr(args, name)
        return getattr(base, name) if value is None else value

    ladder = seat_manager.Ladder(
        **{
            name: pick(name)
            for name in (
                "soft_grace",
                "envelope_grace",
                "terminate_grace",
                "soft_linger",
                "hold_after_result",
            )
        }
    )
    return seat_manager.SeatManager(
        request,
        state_dir=state_dir,
        publisher=publisher,
        actor=actor,
        ladder=ladder,
        launch_context=launch_context,
    )


def _baml_launch_context(cfg, entry, harness, registry):
    """A launch context that resolves ``bh work loop --baml-required``'s per-role contexts on
    first use. A refusal raises ``RoleLaunchRefused`` from inside the launch plan, so the manager
    records it as the turn's result instead of dying before it has one."""
    from .. import role_execution, work_dispatch

    cache: dict = {}

    def context(role: str):
        if "contexts" not in cache:
            if cfg is None or entry is None:
                raise role_execution.RoleLaunchRefused(
                    "launch_context_unavailable", "the workspace is not in a registered hive"
                )
            cache["contexts"] = work_dispatch.baml_launch_contexts(
                cfg, hive_identity=registry.hive_key(entry), harness=harness
            )
        contexts = cache["contexts"]
        if role not in contexts:
            raise role_execution.RoleLaunchRefused(
                "role_not_dispatchable", f"no qualified launch for role {role!r}"
            )
        return contexts[role]

    return context


if __name__ == "__main__":
    raise SystemExit(main())
