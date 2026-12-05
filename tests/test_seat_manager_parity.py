"""The seat manager launches what ``LocalRuntime`` launches for the same inputs (bh-gp4mf).

Both go through ``localloop.plan_seat_launch`` and ``spawn_seat``; these tests pin the result
rather than the wiring. For one bead, role, routing decision and set of launch inputs, each path
runs the SAME real seat and the tests compare what each actually did:

- the ``asyncio.create_subprocess_exec`` call (argv with the harness-translated model, cwd, the
  child's full environment including ``BAML_PROFILE_DIR`` and the run-journal child env, its own
  session, the three pipes), recorded by a pass-through wrapper so the real process still runs;
- the run-journal records, byte for byte apart from timestamps and pids;
- the launch checks and workspace validation: the same refusals with the same reason, and
  nothing spawned by either;
- the answer: ``LocalRuntime.observe`` against the manager's recorded result, field by field.

uuid minting is pinned so the minted identities line up and the comparison can be exact.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import signal
import sys
import time
import uuid
from pathlib import Path

import pytest

from beadhive import localloop, role_execution, run_journal, seat_manager
from beadhive.complexity import ComplexityTier
from beadhive.model_routing import ModelBlockedVerdict, ModelSelection
from beadhive.runtime import ScheduleRefused

STUB_SEAT = Path(__file__).parent / "fixtures" / "stub_seat.py"
STUB_COMMAND = f"{sys.executable} {STUB_SEAT}"
BEAD = "bh-mpar1"
HIVE = "github/acme/core"
DIGEST = "sha256:" + "b" * 64
FIXED = uuid.UUID("00000000-0000-4000-8000-0000000000bb")
SESSION = f"provider-{FIXED}"
HANG_GUARD = 30.0


def _selection():
    return ModelSelection(
        required_tier=ComplexityTier.COMPLEX,
        preferred_model=None,
        selected_model="anthropic/claude-sonnet-4-5",
        policy="loose",
        role="developer",
        harness="claude",
        endpoint=None,
        availability_source="explicit_configuration",
        selection_reason="least-overpowered available model covering the required complexity",
    )


def _blocked():
    return ModelBlockedVerdict(
        required_tier=ComplexityTier.REASONING,
        preferred_model="openai/missing",
        policy="strict",
        role="developer",
        harness="claude",
        availability_source="gateway_live",
        reason="preferred model openai/missing is unavailable",
        remediation="configure an available route",
    )


def _context(role: str) -> localloop.SeatLaunchContext:
    return localloop.SeatLaunchContext(
        command=STUB_COMMAND,
        bundle="",
        hive=HIVE,
        driver="baml",
        provider="anthropic",
        manifest_digest=DIGEST,
    )


def _identity(bead, action, role, decision):
    return run_journal.RunIdentity(
        hive=HIVE, bead=bead, driver="baml", provider="anthropic", manifest_digest=DIGEST
    )


@pytest.fixture
def launches(monkeypatch):
    calls: list[dict] = []
    real = asyncio.create_subprocess_exec

    async def recording(*argv, **kwargs):
        calls.append({"argv": tuple(argv), **kwargs})
        return await real(*argv, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", recording)
    monkeypatch.setattr(uuid, "uuid4", lambda: FIXED)
    return calls


@pytest.fixture
def inputs(tmp_path):
    ws = tmp_path / "wt" / BEAD
    ws.mkdir(parents=True)
    brief = tmp_path / "brief.md"
    brief.write_text("STUB_STATUS=done\nSTUB_SUMMARY=parity\n", encoding="utf-8")
    return ws, brief


def _journal_records(base: Path) -> list[dict]:
    files = list(base.rglob("*.jsonl"))
    if not files:
        return []
    (path,) = files
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        record.pop("timestamp_ms")
        process = record["activity"].get("process", {})
        for key in ("pid", "pgid"):
            if key in process:
                process[key] = "<pid>"
        records.append(record)
    return records


def _local(*, ws, brief, decision, model, seam, journal_base, env, bundle=""):
    rt = localloop.LocalRuntime(
        seat_command=STUB_COMMAND,
        seat_bundle=bundle,
        launch_context=_context if seam == "launch" else None,
        run_identity=_identity if seam == "identity" else None,
        journal_base=journal_base,
        env=env,
    )
    try:
        handle = rt.schedule(
            BEAD,
            "developer",
            workspace=str(ws),
            instructions=str(brief),
            session_id=SESSION,
            model=model,
            decision=decision,
        )
        seat = rt.run_for(handle)
        deadline = time.monotonic() + HANG_GUARD
        while not seat.finished:
            assert time.monotonic() < deadline, "hang guard: the LocalRuntime seat never exited"
            time.sleep(0.02)
        return rt.observe(handle)
    finally:
        rt.close()


def _managed(tmp_path, *, ws, brief, decision, model, seam, journal_base, env, bundle=""):
    request = seat_manager.SeatRequest(
        bead_id=BEAD,
        role="developer",
        workspace=str(ws),
        instructions=str(brief),
        session_id=SESSION,
        model=model,
        decision=decision,
        seat_command=STUB_COMMAND,
        seat_bundle=bundle,
    )
    manager = seat_manager.SeatManager(
        request,
        state_dir=tmp_path / "state",
        launch_context=_context if seam == "launch" else None,
        run_identity=_identity if seam == "identity" else None,
        journal_base=journal_base,
        env=env,
        watchdog=False,
        install_signal_handlers=False,
    )
    asyncio.run(asyncio.wait_for(manager.run(), HANG_GUARD))
    return manager


#   name: (seam, decision, bare model, bundle)
CASES = {
    "launch-context-and-decision": ("launch", _selection, None, ""),
    "run-identity-and-bare-model": ("identity", None, "anthropic/claude-opus-4", ""),
    "plain-config-launch": ("plain", None, None, ""),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_manager_launches_journals_and_answers_as_local_runtime_does(
    name, tmp_path, inputs, launches
):
    seam, decision_of, model, bundle = CASES[name]
    decision = decision_of() if decision_of else None
    ws, brief = inputs
    env = dict(os.environ, BH_PARITY_MARKER="manager")

    local = _local(
        ws=ws,
        brief=brief,
        decision=decision,
        model=model,
        seam=seam,
        journal_base=tmp_path / "local-journal",
        env=env,
        bundle=bundle,
    )
    manager = _managed(
        tmp_path,
        ws=ws,
        brief=brief,
        decision=decision,
        model=model,
        seam=seam,
        journal_base=tmp_path / "managed-journal",
        env=env,
        bundle=bundle,
    )

    # 1. The launch: identical in every argument, environment included.
    assert len(launches) == 2
    local_launch, managed_launch = launches
    # The one legitimate difference: each path was given its own journal directory.
    local_env, managed_env = dict(local_launch["env"]), dict(managed_launch["env"])
    for key, base in (("local", "local-journal"), ("managed", "managed-journal")):
        env_of = local_env if key == "local" else managed_env
        path = env_of.pop("BH_RUN_JOURNAL_PATH", None)
        assert path is None or str(tmp_path / base) in path
    assert managed_env == local_env
    assert {**managed_launch, "env": None} == {**local_launch, "env": None}
    assert managed_launch["start_new_session"] is True
    assert managed_launch["env"]["BAML_PROFILE_DIR"] == str(localloop.baml_profile_dir(SESSION))
    argv = list(managed_launch["argv"])
    if decision is not None or model:
        # The harness translation: claude takes the model without the provider prefix.
        canonical = decision.selected_model if decision else model
        assert argv[argv.index("--model") + 1] == canonical.split("/", 1)[1]
    assert argv[argv.index("--session_id") + 1] == SESSION

    # 2. The journal: same records, same order.
    local_records = _journal_records(tmp_path / "local-journal")
    managed_records = _journal_records(tmp_path / "managed-journal")
    assert managed_records == local_records
    if seam == "plain":
        assert local_records == [] and "BH_RUN_ID" not in managed_launch["env"]
    else:
        assert [r["activity"]["kind"] for r in local_records] == [
            "run.created",
            "process.spawned",
            "process.harvested",
        ]

    # 3. The answer, field by field.
    answered = seat_manager.record_outcome(manager.record)
    assert answered == local
    assert answered.status == "done" and answered.summary == "parity"


def _refusal(tmp_path, *, workspace, decision=None, launch_context=None):
    """What each path does with inputs that must be refused: LocalRuntime raises, the manager
    records. Returns ``(the raised error, the manager's record)``."""
    brief = tmp_path / "brief.md"
    brief.write_text("STUB_STATUS=done\n", encoding="utf-8")
    rt = localloop.LocalRuntime(seat_command=STUB_COMMAND, launch_context=launch_context)
    try:
        with pytest.raises(ValueError) as raised:
            rt.schedule(
                BEAD,
                "developer",
                workspace=str(workspace),
                instructions=str(brief),
                session_id=SESSION,
                decision=decision,
            )
    finally:
        rt.close()
    request = seat_manager.SeatRequest(
        bead_id=BEAD,
        role="developer",
        workspace=str(workspace),
        instructions=str(brief),
        session_id=SESSION,
        decision=decision,
        seat_command=STUB_COMMAND,
    )
    manager = seat_manager.SeatManager(
        request,
        state_dir=tmp_path / "state",
        launch_context=launch_context,
        watchdog=False,
        install_signal_handlers=False,
    )
    asyncio.run(asyncio.wait_for(manager.run(), HANG_GUARD))
    assert manager.seat is None
    assert manager.record["ended"] == seat_manager.ENDED_REFUSED
    return raised.value, manager.record


def test_an_invalid_workspace_is_refused_by_both_with_the_same_reason(tmp_path, launches):
    exc, record = _refusal(tmp_path, workspace=tmp_path / "missing")
    assert isinstance(exc, ScheduleRefused) and exc.status == "failed"
    answered = seat_manager.record_outcome(record)
    assert answered.status == "failed"
    assert answered.terminal_reason == f"launch refused: {exc.reason}"
    assert launches == []


def test_a_strict_routing_block_is_refused_by_both_as_blocked(tmp_path, launches):
    ws = tmp_path / "ws"
    ws.mkdir()
    exc, record = _refusal(tmp_path, workspace=ws, decision=_blocked())
    assert isinstance(exc, ScheduleRefused) and exc.status == "blocked"
    answered = seat_manager.record_outcome(record)
    assert (answered.status, answered.summary) == ("blocked", exc.reason)
    assert launches == []


def test_a_refused_launch_context_is_refused_by_both(tmp_path, launches):
    ws = tmp_path / "ws"
    ws.mkdir()

    def refuse(role):
        raise role_execution.RoleLaunchRefused("digest_mismatch", "invalid artifact")

    exc, record = _refusal(tmp_path, workspace=ws, launch_context=refuse)
    assert isinstance(exc, role_execution.RoleLaunchRefused)
    answered = seat_manager.record_outcome(record)
    assert answered.status == "failed"
    assert answered.terminal_reason == "launch refused: digest_mismatch: invalid artifact"
    assert launches == []


LADDER_SEAT = Path(__file__).parent / "fixtures" / "ladder_seat.py"


def _ladder_context(role: str) -> localloop.SeatLaunchContext:
    return dataclasses.replace(_context(role), command=f"{sys.executable} {LADDER_SEAT}")


def _wait_file(path: Path) -> None:
    deadline = time.monotonic() + HANG_GUARD
    while not path.exists():
        assert time.monotonic() < deadline, f"hang guard: {path.name} never appeared"
        time.sleep(0.02)


def test_a_hard_stop_journals_what_local_runtimes_signal_stop_journals(tmp_path, inputs, launches):
    """The stop path's journal (bh-gp4mf review 4c): a SIGTERM-first stop of the manager and
    LocalRuntime's own signal-rung stop (what its close() runs) leave the same records."""
    ws, brief = inputs
    paths = {}
    for side in ("local", "managed"):
        root = tmp_path / side
        root.mkdir()
        paths[side] = root
    common = {"LADDER_MODE": "ignore"}

    local_env = dict(os.environ, **common, LADDER_READY=str(paths["local"] / "ready"))
    rt = localloop.LocalRuntime(
        launch_context=_ladder_context,
        journal_base=tmp_path / "local-journal",
        env=local_env,
        # Graces so long that only the seat's own exit ends each wait, as on the manager side.
        envelope_grace=600.0,
        terminate_grace=600.0,
    )
    try:
        rt.schedule(
            BEAD, "developer", workspace=str(ws), instructions=str(brief), session_id=SESSION
        )
        _wait_file(paths["local"] / "ready")
    finally:
        rt.close()  # cancel(rungs=(signal,)): SIGTERM to the child, envelope, reap

    managed_env = dict(os.environ, **common, LADDER_READY=str(paths["managed"] / "ready"))
    request = seat_manager.SeatRequest(
        bead_id=BEAD,
        role="developer",
        workspace=str(ws),
        instructions=str(brief),
        session_id=SESSION,
    )
    manager = seat_manager.SeatManager(
        request,
        state_dir=tmp_path / "state",
        launch_context=_ladder_context,
        journal_base=tmp_path / "managed-journal",
        env=managed_env,
        ladder=seat_manager.Ladder(envelope_grace=600, terminate_grace=600, soft_linger=0),
        watchdog=False,
        install_signal_handlers=False,
    )

    async def stop_when_ready():
        task = asyncio.create_task(manager.run())
        while not (paths["managed"] / "ready").exists():
            await asyncio.sleep(0.02)
        manager.request_stop(signal.SIGTERM)
        return await task

    asyncio.run(asyncio.wait_for(stop_when_ready(), HANG_GUARD))

    local_records = _journal_records(tmp_path / "local-journal")
    managed_records = _journal_records(tmp_path / "managed-journal")
    assert [r["activity"]["kind"] for r in local_records] == [
        "run.created",
        "process.spawned",
        "process.cancelled",
    ]
    assert managed_records == local_records
    cancelled = managed_records[-1]["activity"]["process"]
    assert (cancelled["cancel_rung"], cancelled["signals"]) == ("signal", ["SIGTERM"])
