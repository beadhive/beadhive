"""Closing live-contract handoff for the authenticated unified host daemon."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import functools
import inspect
import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

from beadhive import (
    config,
    daemon_auth,
    daemon_state_broker,
    host_daemon,
    operator_sources,
    run_journal,
)
from beadhive import run as run_mod
from beadhive.daemon_config import HostDaemonConfig
from beadhive.daemon_contract import AuthScope
from harness import live_contract_stage
from harness.live_contract_stage import (
    _assert_environment_unchanged,
    _conclude_clientside_stage,
    _environment_view,
    _hold_for_parent,
    _non_main_threads,
    _run,
    _run_seed_stage_body,
    _scenario_environment,
    _scenario_stage_process,
    _seed_real_hive_off_loop,
    _step_publishers,
    _task_states,
)
from harness.processes import process_context, wait_all_exited

_raw_build_product_application = host_daemon.build_product_application


def _build_product_application(
    *, state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host, **kwargs
):
    return _raw_build_product_application(state_broker_factory=state_broker_factory, **kwargs)


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "host_daemon" / "v1" / "live-contract.json"
DOC = ROOT / "docs" / "HOST-DAEMON.md"
HIVE = "github/beadhive/live-contract"
# A daemon closes a connection that has been idle for its keep-alive period, and a request already
# being written to that connection then dies with ReadError before the daemon sees it (bh-zvpc8).
# The live clients idle for seconds between requests, so none of them reuses an idle connection.
NO_IDLE_REUSE = httpx.Limits(max_keepalive_connections=0)
LIVE_SCENARIO_LIVENESS_SECONDS = 30.0
LIVE_SCENARIO_WATCHDOG_SECONDS = 90.0
assert LIVE_SCENARIO_LIVENESS_SECONDS < LIVE_SCENARIO_WATCHDOG_SECONDS
EVIDENCE_CELLS = {
    "liveConcurrentComposition",
    "schemaResultErrorParity",
    "httpSessionModesAndExhaustion",
    "exactIdentityAttacks",
    "scopesExpiryRevocationRotation",
    "tlsCorsHostOriginProxyTrust",
    "concurrentGuardedMutations",
    "snapshotAtomicity",
    "sseReplayResetBackpressure",
    "activityAfterDurableAck",
    "activityDedupeRetryAndSources",
    "daemonRestartAndSessionInvalidation",
    "landedSupervisorContracts",
    "landedContainerContract",
    "boundedTelemetry",
    "redaction",
    "directCliAndStdioDuringOutage",
    "openapiAndTypedTerminalUnavailable",
}

ResultT = TypeVar("ResultT")


def _raise_if_ended(peers: Mapping[str, asyncio.Task[Any]], *, label: str) -> None:
    """Fail with the real outcome of a task whose end makes the awaited step impossible."""

    for name, task in peers.items():
        if not task.done():
            continue
        if task.cancelled():
            raise AssertionError(f"{name} was cancelled before: {label}")
        cause = task.exception()
        outcome = repr(task.result()) if cause is None else repr(cause)
        raise AssertionError(f"{name} ended before: {label}: {outcome}") from cause


async def _wait_for_rendezvous(
    event: threading.Event, *, label: str, peers: Mapping[str, asyncio.Task[Any]]
) -> None:
    """Wait for ``event``, or fail as soon as a task that must still be running has ended.

    There is no deadline of its own: a slow host only makes the rendezvous late. A scenario
    where neither happens is a hang, and the parent process watchdog ends it.
    """

    while not event.is_set():
        _raise_if_ended(peers, label=label)
        await asyncio.sleep(0.02)


async def _await_harness(
    awaitable: Awaitable[ResultT],
    *,
    label: str,
    peers: Mapping[str, asyncio.Task[Any]] | None = None,
) -> ResultT:
    """Await one harness operation under the same rule as :func:`_wait_for_rendezvous`."""

    peers = peers or {}
    operation = asyncio.ensure_future(awaitable)
    try:
        await asyncio.wait({operation, *peers.values()}, return_when=asyncio.FIRST_COMPLETED)
        if not operation.done():
            _raise_if_ended(peers, label=label)
        return await operation
    finally:
        operation.cancel()


def _connection_per_request_client(**kwargs: Any) -> httpx.AsyncClient:
    """An HTTP client with no deadline of its own, whatever the caller (or MCP) asks for.

    A response, a refused connection and a daemon exit are all observed events; a request that
    gets none of them is a hang, and the parent process watchdog ends it.
    """

    kwargs["timeout"] = None
    return httpx.AsyncClient(limits=NO_IDLE_REUSE, **kwargs)


def _live_mcp_client(transport: Any) -> Client:
    """An MCP client with no request deadline, under the same rule."""

    return Client(transport)


def _broker_without_read_deadline(
    composed: dict[str, float], **kwargs: Any
) -> daemon_state_broker.DaemonStateBroker:
    """The production broker, except that its ``bd`` reads wait for the process to exit.

    The product gives each read 60% of the shutdown budget, which is 1.8 s under the strict
    3 s budget this scenario asserts: a slow host then answers 503 to a healthy daemon. The
    product limits are recorded in ``composed`` before the one read deadline is removed.
    Shutdown budget, termination grace and drain limits stay the product's; closing the
    sources still terminates an in-flight read.
    """

    broker = daemon_state_broker.DaemonStateBroker.for_host(**kwargs)
    scope = broker.sources._process_scope
    composed["timeout"] = scope.timeout
    composed["term_grace"] = scope.term_grace
    scope.timeout = None
    return broker


def _snapshot_cursor(snapshot: httpx.Response) -> dict[str, Any]:
    """Return the snapshot cursor, or fail with the real status and body, never a KeyError."""

    assert snapshot.status_code == 200, (
        f"hive snapshot answered {snapshot.status_code}, expected 200: {snapshot.text[:1000]}"
    )
    body = snapshot.json()
    assert isinstance(body, dict) and "cursor" in body, (
        f"hive snapshot 200 body has no cursor: {snapshot.text[:1000]}"
    )
    return body["cursor"]


async def _wait_for_child_heartbeat(diagnostics: dict[str, Any], *, after: int) -> int:
    """Wait until the child event loop proves progress beyond one observed heartbeat."""

    while int(diagnostics.get("heartbeat_count", 0)) <= after:
        await asyncio.sleep(0.02)
    return int(diagnostics["heartbeat_count"])


def _control_record(home: Path, port: int) -> host_daemon.ControlRecord:
    return host_daemon.ControlRecord(
        contract=host_daemon.CONTRACT_VERSION,
        account_id="uid:live-contract",
        bh_home=str(home),
        host_id="host-live-contract",
        instance_id="instance-live-contract",
        pid=os.getpid(),
        process_start="test:1",
        listener_host="127.0.0.1",
        listener_port=port,
        started_at="2026-09-04T00:00:00+00:00",
    )


def _live_server_cleanup_report(
    *,
    runtime: host_daemon.DaemonRuntime,
    app: Any,
    settings: HostDaemonConfig,
    server: uvicorn.Server,
    listener: socket.socket,
    proof_order: list[str],
    product_read_limits: dict[str, float],
) -> dict[str, Any]:
    """Return only serializable shutdown evidence to the parent pytest worker."""

    manager = app.state.mcp_sessions._manager
    broker = app.state.state_broker.retained_state()
    telemetry = app.state.daemon_telemetry
    return {
        "proof_order": proof_order,
        "product_read_limits": product_read_limits,
        "runtime": {
            "shutdown_started": runtime.shutdown_started,
            "ready": runtime.ready,
            "accepting": runtime.accepting,
            "shutdown_budget": runtime.shutdown_budget,
            "shutdown_results": sorted(
                (result.name, result.status) for result in runtime.shutdown_results
            ),
        },
        "settings": {
            "graceful_seconds": settings.shutdown.graceful_seconds,
            "request_drain_seconds": settings.shutdown.request_drain_seconds,
            "telemetry_flush_seconds": settings.shutdown.telemetry_flush_seconds,
        },
        "mcp_sessions": {
            "active": app.state.mcp_sessions.active_session_count,
            "stopping": app.state.mcp_sessions._stopping,
            "task_group_none": manager._task_group is None,
            "server_instances": len(manager._server_instances),
            "session_owners": len(manager._session_owners),
        },
        "credential_sessions": {
            "active": app.state.credential_sessions.active_session_count,
            "stopping": app.state.credential_sessions._stopping,
            "callback_supervisors": len(app.state.credential_sessions._callback_supervisors),
        },
        "network_admission": {
            "active_mcp_sessions": app.state.network_admission.active_mcp_session_count,
        },
        "broker": {
            "brokerClosing": broker["brokerClosing"],
            "brokerClosed": broker["brokerClosed"],
            "closing": broker["closing"],
            "clients": broker["clients"],
            "events": broker["events"],
            "inFlightFeedCalls": broker["inFlightFeedCalls"],
            "ownedFeedCalls": broker["ownedFeedCalls"],
            "hives": broker["hives"],
            "registryReconcilerRunning": broker["registryReconciler"]["running"],
        },
        "operator_sse": {
            "closed": app.state.operator_sse._closed,
            "pumps": len(app.state.operator_sse._pumps),
        },
        "telemetry": {
            "started": telemetry._started,
            "stopped": telemetry._stopped,
            "active_requests": len(telemetry._active_requests),
            "active_connections": len(telemetry._active_connections),
            "queue_depths": tuple(telemetry._queue_depths.values()),
        },
        "server": {
            "started": server.started,
            "should_exit": server.should_exit,
            "force_exit": server.force_exit,
            "listener_closed": listener.fileno() == -1,
        },
        "non_main_threads": _non_main_threads(),
    }


def _conclude_live_stage(state: dict[str, Any]) -> dict[str, Any]:
    """Assert the daemon process quiescent, after the outage stage has run beside it."""

    report = _live_server_cleanup_report(**state)
    _assert_live_server_cleanup(report)
    return {"report": report}


def _parent_pid(pid: int) -> int:
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])


def _watch_descendants(root: int) -> dict[str, int]:
    """A pidfd for every process below ``root``, found by parent pid (Linux only).

    Call it while ``root`` lives: its exit re-parents the children and the chain is lost. A
    session of their own, which the MCP client gives a stdio server, does not hide them.
    """

    if not hasattr(os, "pidfd_open"):
        return {}
    children: dict[int, list[int]] = {}
    for entry in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError):
            children.setdefault(_parent_pid(int(entry.name)), []).append(int(entry.name))
    watched: dict[str, int] = {}
    parents = [root]
    while parents:
        parent = parents.pop()
        for pid in children.get(parent, []):
            with contextlib.suppress(OSError):
                descriptor = os.pidfd_open(pid)
                # Checked again with the pidfd held, so that a recycled pid is never signalled.
                if _parent_pid(pid) != parent:
                    os.close(descriptor)
                    continue
                watched[str(pid)] = descriptor
                parents.append(pid)
    return watched


def _end_watched(watched: dict[str, int]) -> None:
    for descriptor in watched.values():
        with contextlib.suppress(ProcessLookupError):
            signal.pidfd_send_signal(descriptor, signal.SIGKILL)
    wait_all_exited(watched)


def _wait_for_live_scenario_process(
    process: Any,
    *,
    control: Any,
    watchdog_seconds: float = LIVE_SCENARIO_WATCHDOG_SECONDS,
    liveness_seconds: float = LIVE_SCENARIO_LIVENESS_SECONDS,
    monotonic: Callable[[], float] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Drain child progress until one terminal result, then reap with bounded fallbacks."""

    forced = False
    clock = monotonic or time.monotonic
    started_at = clock()
    absolute_deadline = started_at + watchdog_seconds
    liveness_deadline = started_at + liveness_seconds
    latest_diagnostics: dict[str, Any] = {
        "phase": "child-bootstrap",
        "phase_history": ["child-bootstrap"],
        "task_states": {},
    }
    message = None
    expiry_kind = None
    descendants: dict[str, int] = {}
    try:
        while message is None:
            now = clock()
            if now >= absolute_deadline:
                expiry_kind = "absolute"
                break
            if now >= liveness_deadline:
                expiry_kind = "liveness"
                break
            poll_seconds = min(1.0, absolute_deadline - now, liveness_deadline - now)
            if not control.poll(poll_seconds):
                continue
            candidate = control.recv()
            if candidate.get("kind") in {"progress", "heartbeat"}:
                latest_diagnostics = dict(candidate["diagnostics"])
                liveness_deadline = clock() + liveness_seconds
                continue
            message = candidate
            if message.get("kind") == "held":
                # The child lives on until released, so there is nothing to reap yet.
                message["watched_seconds"] = clock() - started_at
                return message, forced
    except (EOFError, OSError) as exc:
        message = {
            "kind": "failed",
            "diagnostics": {
                "phase": "parent-terminal-receive",
                "phase_history": ["parent-terminal-receive"],
                "task_states": {},
            },
            "traceback": f"live-contract child terminal pipe failed: {exc!r}",
        }
    if message is None:
        latest_diagnostics["parent_watchdog"] = {
            "kind": expiry_kind,
            "seconds": watchdog_seconds if expiry_kind == "absolute" else liveness_seconds,
        }
        stuck_on = latest_diagnostics.get("step", latest_diagnostics["phase"])
        message = {
            "kind": "failed",
            "diagnostics": latest_diagnostics,
            "traceback": (
                "live-contract child did not publish one terminal result before the "
                f"{expiry_kind} watchdog expired while waiting on: {stuck_on}"
            ),
        }
        process_id = getattr(process, "pid", None)
        if process_id is not None:
            descendants = _watch_descendants(process_id)
        if process_id is not None and hasattr(signal, "SIGUSR1"):
            os.kill(process_id, signal.SIGUSR1)
            process.join(0.2)
    process.join(5)
    if process.is_alive():
        forced = True
        process.terminate()
        process.join(5)
    if process.is_alive():
        process.kill()
        process.join(5)
    # What the hung scenario started does not end with it: a hung stdio server never reads the
    # end of its input.
    _end_watched(descendants)
    return message, forced


class _ControlledClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


class _ScriptedControl:
    def __init__(self, clock: _ControlledClock, messages: list[dict[str, Any]]) -> None:
        self.clock = clock
        self.messages = list(messages)

    def poll(self, timeout: float) -> bool:
        self.clock.value += min(1.0, timeout)
        return bool(self.messages)

    def recv(self) -> dict[str, Any]:
        return self.messages.pop(0)


class _ExitedProcess:
    def join(self, _timeout: float) -> None:
        pass

    def is_alive(self) -> bool:
        return False

    def terminate(self) -> None:
        raise AssertionError("an exited diagnostic probe must not be terminated")

    def kill(self) -> None:
        raise AssertionError("an exited diagnostic probe must not be killed")


def test_parent_watchdog_preserves_latest_child_progress_on_liveness_expiry() -> None:
    clock = _ControlledClock()
    control = _ScriptedControl(
        clock,
        [
            {
                "kind": "progress",
                "diagnostics": {
                    "phase": "activity-stream",
                    "phase_history": ["child-bootstrap", "activity-stream"],
                    "task_states": {},
                },
            },
            {
                "kind": "heartbeat",
                "diagnostics": {
                    "phase": "overlap-operations",
                    "phase_history": [
                        "child-bootstrap",
                        "activity-stream",
                        "overlap-operations",
                    ],
                    "task_states": {
                        "overlap-direct-cli": {"done": False, "cancelled": False},
                    },
                },
            },
        ],
    )

    terminal, forced = _wait_for_live_scenario_process(
        _ExitedProcess(),
        control=control,
        watchdog_seconds=10.0,
        liveness_seconds=2.0,
        monotonic=clock,
    )

    assert forced is False
    assert terminal["kind"] == "failed"
    assert terminal["diagnostics"]["phase"] == "overlap-operations"
    assert terminal["diagnostics"]["task_states"] == {
        "overlap-direct-cli": {"done": False, "cancelled": False}
    }
    assert terminal["diagnostics"]["parent_watchdog"] == {
        "kind": "liveness",
        "seconds": 2.0,
    }


def test_parent_watchdog_keeps_absolute_deadline_despite_fresh_heartbeats() -> None:
    clock = _ControlledClock()
    heartbeat = {
        "kind": "heartbeat",
        "diagnostics": {
            "phase": "server-shutdown",
            "phase_history": ["child-bootstrap", "server-shutdown"],
            "task_states": {"uvicorn": {"done": False, "cancelled": False}},
        },
    }
    control = _ScriptedControl(clock, [heartbeat] * 10)

    terminal, forced = _wait_for_live_scenario_process(
        _ExitedProcess(),
        control=control,
        watchdog_seconds=3.0,
        liveness_seconds=10.0,
        monotonic=clock,
    )

    assert forced is False
    assert terminal["kind"] == "failed"
    assert terminal["diagnostics"]["phase"] == "server-shutdown"
    assert terminal["diagnostics"]["parent_watchdog"] == {
        "kind": "absolute",
        "seconds": 3.0,
    }


async def _ended_task(result: Any = None, error: BaseException | None = None) -> asyncio.Task[Any]:
    async def finish() -> Any:
        if error is not None:
            raise error
        return result

    task = asyncio.ensure_future(finish())
    await asyncio.wait({task})
    return task


def test_rendezvous_waits_have_no_deadline_on_a_stalled_host() -> None:
    async def scenario() -> str:
        loop = asyncio.get_running_loop()
        real_time = loop.time
        stalled = 0.0

        def stalled_time() -> float:
            # Every look at the clock finds that the host lost another two hours.
            nonlocal stalled
            stalled += 7_200.0
            return real_time() + stalled

        async def hours_late() -> str:
            for _ in range(5):
                hour = loop.create_future()
                loop.call_later(3_600, hour.set_result, None)
                await hour
            entered.set()
            return "late result"

        loop.time = stalled_time  # type: ignore[method-assign]
        alive = {"daemon": asyncio.ensure_future(loop.create_future())}
        entered = threading.Event()
        late = asyncio.ensure_future(hours_late())
        await _wait_for_rendezvous(entered, label="late", peers=alive)
        assert await late == "late result"
        return await _await_harness(hours_late(), label="late", peers=alive)

    assert asyncio.run(scenario()) == "late result"


async def _ends_promptly(wait: Awaitable[Any]) -> Any:
    """Return the outcome of ``wait``, or fail if some event-loop passes leave it pending.

    The bound counts passes, not time, so a wait that ignores its ended peer fails, not hangs.
    """

    task = asyncio.ensure_future(wait)
    for _ in range(10):
        await asyncio.sleep(0)
    if not task.done():
        task.cancel()
        pytest.fail("still waiting although a task it depends on has ended")
    return await task


def test_rendezvous_reports_the_real_outcome_of_a_task_that_ended_first() -> None:
    async def scenario() -> None:
        label = "durable append entered"
        never = threading.Event()
        dead = {"activity-publication": await _ended_task(error=httpx.ReadError("closed"))}
        with pytest.raises(AssertionError, match=r"publication ended before: .*ReadError") as died:
            await _ends_promptly(_wait_for_rendezvous(never, label=label, peers=dead))
        assert isinstance(died.value.__cause__, httpx.ReadError)

        refused = {"activity-publication": await _ended_task(httpx.Response(503))}
        with pytest.raises(AssertionError, match=r"ended before: .*503"):
            await _ends_promptly(_wait_for_rendezvous(never, label=label, peers=refused))

        operation = asyncio.get_running_loop().create_future()
        with pytest.raises(AssertionError, match=r"ended before: overlap.*ReadError"):
            await _ends_promptly(_await_harness(operation, label="overlap", peers=dead))
        assert operation.cancelled()

    asyncio.run(scenario())


def test_live_clients_open_one_connection_per_request() -> None:
    connections = 0

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal connections
        connections += 1
        with suppress(asyncio.IncompleteReadError):
            while await reader.readuntil(b"\r\n\r\n"):
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 0\r\n\r\n")
        writer.close()

    async def scenario() -> None:
        async with await asyncio.start_server(answer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with _connection_per_request_client(
                base_url=f"http://127.0.0.1:{port}"
            ) as client:
                for _ in range(3):
                    assert (await client.get("/")).status_code == 200

    asyncio.run(scenario())
    assert connections == 3


def test_live_clients_set_no_request_deadline() -> None:
    async def scenario() -> None:
        # MCP's HTTP transport passes its own timeout to the factory; it must not apply.
        async with _connection_per_request_client(timeout=httpx.Timeout(30.0)) as client:
            assert client.timeout == httpx.Timeout(None)
        async with _connection_per_request_client() as client:
            assert client.timeout == httpx.Timeout(None)

    asyncio.run(scenario())
    mcp = _live_mcp_client(StreamableHttpTransport("http://127.0.0.1:1/mcp"))
    assert mcp._session_kwargs["read_timeout_seconds"] is None
    assert mcp._init_timeout is None


def test_live_scenario_builds_every_client_without_a_deadline() -> None:
    """The stopped-daemon probes included: a timeout there can beat the refused connection."""

    calls = [
        node
        for function in (
            _run_seed_stage_body,
            _run_live_contract_scenario_body,
            _run_outage_stage_body,
            _assert_daemon_refuses,
            _stdio_transport,
            _step_publishers,
            _scenario_environment,
            _environment_view,
            _hold_for_parent,
        )
        for node in ast.walk(ast.parse(inspect.getsource(function)))
        if isinstance(node, ast.Call)
    ]
    assert not {ast.unparse(call.func) for call in calls} & {"Client", "httpx.AsyncClient"}
    assert not [call.lineno for call in calls for kw in call.keywords if kw.arg == "timeout"]


def test_scenario_child_processes_wait_for_exit_and_die_with_the_scenario(
    tmp_path: Path, monkeypatch
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: seen.update(kwargs))

    _run("bd", "init", cwd=tmp_path)

    assert seen.get("timeout") is None
    assert seen["preexec_fn"] is run_mod._die_with_parent


def test_daemon_environment_changes_are_reported_by_name_and_never_by_value(monkeypatch) -> None:
    monkeypatch.setenv("LC_PLANTED_CHANGED", "planted-old-value")
    monkeypatch.setenv("LC_PLANTED_REMOVED", "planted-removed-value")
    monkeypatch.delenv("LC_PLANTED_ADDED", raising=False)
    before = _environment_view()
    _assert_environment_unchanged(before)
    holds_a_value = "planted-" in repr(before)
    assert not holds_a_value  # a bare bool: a rewritten assert would print the view

    monkeypatch.setenv("LC_PLANTED_CHANGED", "planted-new-value")
    monkeypatch.delenv("LC_PLANTED_REMOVED")
    monkeypatch.setenv("LC_PLANTED_ADDED", "planted-added-value")
    with pytest.raises(AssertionError) as failure:
        _assert_environment_unchanged(before)

    assert str(failure.value).endswith(
        "['added LC_PLANTED_ADDED', 'changed LC_PLANTED_CHANGED', 'removed LC_PLANTED_REMOVED']"
    )


def test_hive_seed_leaves_the_event_loop_free_and_names_each_child(
    tmp_path: Path, monkeypatch
) -> None:
    diagnostics: dict[str, Any] = {}
    children: list[tuple[int, str]] = []

    def record(*argv: str, cwd: Path, env=None) -> subprocess.CompletedProcess[str]:
        children.append((threading.get_ident(), diagnostics["step"]))
        return subprocess.CompletedProcess(argv, 0, '{"id": "lc-1"}', "")

    monkeypatch.setattr(live_contract_stage, "_run", record)

    async def scenario() -> int:
        await _seed_real_hive_off_loop(tmp_path, diagnostics)
        return threading.get_ident()

    loop_thread = asyncio.run(scenario())

    assert loop_thread not in {thread for thread, _ in children}
    assert [step for _, step in children][-2:] == [
        "seed hive: bd init --non-interactive",
        "seed hive: bd create Live contract seed",
    ]


def test_scenario_broker_waits_for_bd_reads_and_records_the_product_limits() -> None:
    composed: dict[str, float] = {}
    broker = _broker_without_read_deadline(
        composed,
        runtime=host_daemon.DaemonRuntime(shutdown_budget=3),
        host_id="host-live-contract",
        cfg={"managed_repos": []},
        relay_factory=lambda *_args, **_kwargs: None,
    )
    try:
        timeout, term_grace = operator_sources.process_limits_for_shutdown(3)
        assert composed == {"timeout": timeout, "term_grace": term_grace}
        assert broker.sources._process_scope.timeout is None
        assert broker.sources._process_scope.term_grace == term_grace
    finally:
        broker.sources.close()


def test_parent_watchdog_names_the_wait_it_expired_on() -> None:
    clock = _ControlledClock()
    progress = {
        "kind": "progress",
        "diagnostics": {"phase": "transport-connect", "step": "GET hive snapshot"},
    }

    terminal, _forced = _wait_for_live_scenario_process(
        _ExitedProcess(),
        control=_ScriptedControl(clock, [progress]),
        watchdog_seconds=10.0,
        liveness_seconds=2.0,
        monotonic=clock,
    )

    assert terminal["traceback"].endswith("watchdog expired while waiting on: GET hive snapshot")


_WAIT_FOREVER = "import signal; signal.pause()"
_HUNG_SERVER = f"""
import signal, subprocess, sys
child = subprocess.Popen([sys.executable, "-c", {_WAIT_FOREVER!r}], start_new_session=True)
print(child.pid, flush=True)
signal.pause()
"""


def _hung_scenario_with_servers(control: Any) -> None:
    """A scenario stuck behind a server, and that server's child, each in its own session."""

    server = subprocess.Popen(
        [sys.executable, "-c", _HUNG_SERVER],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    pids = [server.pid, int(server.stdout.readline())]
    control.send({"kind": "progress", "diagnostics": {"phase": "hung", "pids": pids}})
    signal.pause()


class _ExpireAfterFirstMessage:
    """The real pipe under a clock that passes the watchdog once the child has reported."""

    def __init__(self, control: Any, clock: _ControlledClock) -> None:
        self.control = control
        self.clock = clock
        self.watched: list[int] = []

    def poll(self, _timeout: float) -> bool:
        return self.control.poll(None)

    def recv(self) -> dict[str, Any]:
        message = self.control.recv()
        self.watched = [os.pidfd_open(pid) for pid in message["diagnostics"]["pids"]]
        self.clock.value = float("inf")
        return message


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="descendants are read from /proc")
def test_parent_watchdog_ends_the_processes_the_hung_scenario_started() -> None:
    ctx = process_context()
    parent_control, child_control = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_hung_scenario_with_servers, args=(child_control,))
    process.start()
    child_control.close()
    clock = _ControlledClock()
    control = _ExpireAfterFirstMessage(parent_control, clock)
    try:
        terminal, _forced = _wait_for_live_scenario_process(
            process, control=control, monotonic=clock
        )

        assert "watchdog expired" in terminal["traceback"]
        assert not process.is_alive()
        assert len(control.watched) == 2
        exited, _, _ = select.select(control.watched, [], [], 0)
        assert sorted(exited) == sorted(control.watched), "a process outlived the watchdog"
    finally:
        parent_control.close()
        for descriptor in control.watched:
            with contextlib.suppress(ProcessLookupError):
                signal.pidfd_send_signal(descriptor, signal.SIGKILL)
            os.close(descriptor)
        if process.is_alive():
            process.kill()
            process.join()


def test_checked_handoff_pins_the_exact_ui_endpoint_recipe_and_release_boundary() -> None:
    contract = json.loads(FIXTURE.read_text())

    assert contract["schemaVersion"] == 1
    assert contract["contractVersion"] == "beadhive.host-daemon/v1"
    assert contract["consumerGate"] == "bhui-unkw"
    assert contract["consumerMatrix"] == "bhui-61s9.11"
    assert contract["profile"] == "authenticated-opt-in"
    assert contract["baseUrl"] == "http://127.0.0.1:8420"
    assert contract["mcp"] == {
        "route": "/mcp",
        "defaultMode": "sessionful",
        "supportedModes": ["sessionful", "stateless"],
        "fallback": "stdio",
    }
    assert contract["operator"] == {
        "factory": "/api/v1/factory",
        "factoryHives": "/api/v1/factory/hives",
        "snapshot": "/api/v1/hives/{encodedHiveId}/snapshot",
        "events": "/api/v1/hives/{encodedHiveId}/events",
        "activity": "/api/v1/runs/{encodedRunId}/activity",
        "openapi": "/openapi.json",
        "health": "/health",
    }
    assert contract["cursor"] == {
        "snapshotField": "cursor",
        "resumeHeader": "Last-Event-ID",
        "resumeQuery": "after",
        "eventId": "{producerEpoch}:{sequence}",
        "onConflictOrReset": "discard-live-state-and-resnapshot",
    }
    assert contract["sources"] == ["baml", "hitch", "beadhive"]
    assert contract["terminal"] == {
        "available": False,
        "type": "terminal.unavailable",
        "code": "pty_verdict_pending",
        "verdictBead": "bh-lx6e.3",
    }
    assert contract["remoteHq"] == {
        "available": False,
        "limitationBead": "bh-pc2a.30",
        "reason": "hq-remote-is-ssh-only",
    }
    assert contract["nodeRelay"] == {
        "role": "test-oracle-and-rollback",
        "retireAfter": "bhui-61s9",
    }
    assert contract["liveProof"] == {
        "transport": "uvicorn-tcp",
        "source": "real-bd",
        "overlapBarrier": "durable-append-held",
        "deliveryBoundary": "durable-ack-before-sse",
        "outageSequence": "refusal-cli-stdio-refusal",
        "teardown": [
            "fastmcp",
            "credential-sessions",
            "operator-sse",
            "state-broker",
            "telemetry",
            "uvicorn",
        ],
        "evidenceNode": (
            "tests/test_daemon_live_contract.py::"
            "test_real_product_app_composes_concurrent_cli_stdio_http_operator_and_activity"
        ),
    }
    assert contract["finalPlatformEvidenceOwner"] == "bh-q0lol"
    assert contract["finalPlatformEvidence"] == {
        "owner": "bh-q0lol",
        "stage": "integration",
        "sourceRevision": "exact-final-tip",
        "containerCells": "7/7",
    }
    assert contract["releaseCertification"] == {
        "owner": "bh-hxbln",
        "matrix": "bh-hxbln.1",
        "stage": "release",
        "status": "deferred",
        "platforms": [
            "darwin-launchagent",
            "persistent-linux-systemd-user",
        ],
        "requiredContainerMatrix": {
            "cells": "all-7",
            "sourceRevision": "same-exact-release-candidate",
            "freshnessWindowDays": 7,
            "purpose": "release-matrix-coherence",
        },
    }
    assert "containerMatrixMayRerun" not in contract["releaseCertification"]
    assert contract["finalPlatformEvidence"]["owner"] != contract["releaseCertification"]["owner"]


@pytest.mark.reads_repo(paths=["pyproject.toml", "tests/harness/test_durations.json"])
def test_every_live_contract_cell_links_to_an_exact_collected_test() -> None:
    contract = json.loads(FIXTURE.read_text())
    evidence = contract["executableEvidence"]

    assert set(evidence) == EVIDENCE_CELLS
    nodes = sorted({node for cell in evidence.values() for node in cell})
    assert all(evidence.values())
    collected = _collect_node_ids(nodes)
    for node in nodes:
        assert any(actual == node or actual.startswith(f"{node}[") for actual in collected), node


def _collect(nodes: list[str]) -> subprocess.CompletedProcess[str]:
    """Real pytest collection of ``nodes``, one call, in a fresh interpreter. An in-process run
    (``pytester.inline_run``) restores ``sys.modules`` but not the submodule attributes it sets on
    packages that stay loaded, so a later ``import beadhive.cli`` got stale modules (bh-n294mv)."""
    env = {name: value for name, value in os.environ.items() if name != "PYTEST_ADDOPTS"}
    return subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *nodes],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _collect_node_ids(nodes: list[str]) -> list[str]:
    """The collected node ids; a collection error or an unknown node fails the run."""
    run = _collect(nodes)
    assert run.returncode == 0, run.stdout + run.stderr
    return [line for line in run.stdout.splitlines() if line.startswith("tests/") and "::" in line]


@pytest.mark.reads_repo(paths=["pyproject.toml", "tests/harness/test_durations.json"])
def test_the_collection_fails_on_what_collection_would_not_find(tmp_path: Path) -> None:
    here = "tests/test_daemon_live_contract.py"
    ok = f"{here}::test_the_collection_fails_on_what_collection_would_not_find"
    assert _collect_node_ids([ok]) == [ok]
    broken = tmp_path / "test_broken.py"
    broken.write_text("import no_such_module_bh_n294mv\n")
    for bad, reason in (
        (f"{here}::test_no_such_test", "not found"),
        ("tests/test_no_such_file.py::test_x", "not found"),
        (str(broken), "No module named 'no_such_module_bh_n294mv'"),
    ):
        run = _collect([bad])
        assert run.returncode != 0, bad
        assert reason in run.stdout + run.stderr, run.stdout + run.stderr


# Loaded with ``-p`` into the child session of the test below, around its one test.
_LATER_IMPORT_PROBE = """
import importlib
import sys

import pytest


def _beadhive_state():
    return {
        (name, attr): id(value)
        for name, module in list(sys.modules.items())
        if name.split(".")[0] == "beadhive"
        for attr, value in list(vars(module).items())
    }


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    assert "beadhive.cli" not in sys.modules, "the not-loaded case needs beadhive.cli unloaded"
    before = _beadhive_state()
    result = yield
    after = _beadhive_state()
    importlib.import_module("beadhive.cli")
    keys = before.keys() | after.keys()
    changed = sorted(key for key in keys if before.get(key) != after.get(key))
    assert not changed, f"the collection changed beadhive module state: {changed[:20]}"
    return result
"""


@pytest.mark.reads_repo(paths=["pyproject.toml", "tests/harness/test_durations.json"])
def test_the_collection_leaves_no_beadhive_module_state_behind(tmp_path: Path) -> None:
    """The case where nothing has loaded ``beadhive.cli`` yet needs its own interpreter."""
    (tmp_path / "later_import_probe.py").write_text(_LATER_IMPORT_PROBE)
    node = (
        "tests/test_daemon_live_contract.py"
        f"::{test_every_live_contract_cell_links_to_an_exact_collected_test.__name__}"
    )
    path = os.pathsep.join(filter(None, [str(tmp_path), os.environ.get("PYTHONPATH")]))
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-n0", "-q", "-p", "no:cacheprovider"]
        + ["-p", "later_import_probe", node],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": path},
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.reads_repo(paths=["docs/HOST-DAEMON.md"])
def test_operator_runbook_checks_install_credentials_migration_outage_and_rollback() -> None:
    text = DOC.read_text()

    for required in (
        "# Authenticated host daemon",
        "## Install and credentials",
        "## Opt-in migration",
        "## Exact UI endpoint recipe",
        "## Daemon-down behavior",
        "## Rollback",
        "terminal.unavailable",
        "bh-lx6e.3",
        "bh-pc2a.30",
        "bhui-unkw",
        "bhui-61s9.11",
        "Node relay",
        "test oracle and rollback",
        "durable-append-held",
        "durable-ack-before-sse",
        "refusal-cli-stdio-refusal",
        "MCP stdio",
        "Last-Event-ID",
        "producerEpoch",
        "activity:publish",
        "operator:read",
        "mcp:control",
        "exact-final-tip",
        "container 7/7",
        "bh-hxbln",
        "bh-hxbln.1",
        "must rerun all seven",
        "same exact release-candidate revision",
        "seven-day freshness window",
        "release-matrix coherence",
    ):
        assert required in text


def _stdio_transport(tmp_path: Path, hive: str, log_name: str) -> StdioTransport:
    home, workspace = tmp_path / "home", tmp_path / "workspace"
    return StdioTransport(
        command=sys.executable,
        args=["-m", "beadhive.mcp"],
        cwd=hive,
        env={
            **os.environ,
            "BH_HOME": str(home),
            "GIT_WORKSPACE": str(workspace),
            "OTEL_SDK_DISABLED": "true",
        },
        keep_alive=False,
        log_file=tmp_path / log_name,
    )


async def _assert_daemon_refuses(base_url: str) -> None:
    async with _connection_per_request_client(base_url=base_url) as stopped_client:
        with pytest.raises(httpx.ConnectError):
            await stopped_client.get("/health")


async def _run_outage_stage_body(
    tmp_path: Path,
    diagnostics: dict[str, Any],
    *,
    control: Any,
    tasks: dict[str, asyncio.Task[Any]],
    hive: str,
    bead_id: str,
    port: int,
    stdio_names: list[str],
) -> None:
    """Direct CLI and stdio MCP while the daemon is gone and its process only holds on."""

    set_step, set_phase = _step_publishers(control, diagnostics, tasks)
    set_phase("daemon-outage")
    _scenario_environment(tmp_path)
    base_url = f"http://127.0.0.1:{port}"
    # The real TCP listener is now gone. Neither fresh direct CLI nor fresh stdio MCP
    # consults it, auto-starts it, or silently substitutes an embedded HTTP application.
    set_step("outage: GET /health before direct access")
    await _assert_daemon_refuses(base_url)
    set_step("outage: MCP stdio connect")
    async with _live_mcp_client(_stdio_transport(tmp_path, hive, "stdio-outage.log")) as mcp:
        set_step("outage: MCP stdio list_tools")
        outage_stdio_names = sorted(tool.name for tool in await mcp.list_tools())
        set_step("outage: MCP stdio disconnect")
    set_step("outage: bh work list")
    outage_direct = await asyncio.to_thread(_run, "bh", "work", "list", "--json", cwd=Path(hive))
    set_step("outage: GET /health after direct access")
    await _assert_daemon_refuses(base_url)
    assert outage_stdio_names == stdio_names
    assert any(item["id"] == bead_id for item in json.loads(outage_direct.stdout))
    set_phase("scenario-complete")


async def _run_live_contract_scenario_body(
    tmp_path: Path,
    diagnostics: dict[str, Any],
    *,
    control: Any,
    tasks: dict[str, asyncio.Task[Any]],
    hive: str,
    bead_id: str,
    release: Any,
) -> dict[str, Any]:
    """Run server, clients, overlap proof, and shutdown in one event loop, then hold the
    stopped daemon's process while the parent runs the outage stage."""

    set_step, set_phase = _step_publishers(control, diagnostics, tasks)

    async def step(
        label: str, awaitable: Awaitable[ResultT], peers: Mapping[str, asyncio.Task[Any]]
    ) -> ResultT:
        set_step(label)
        return await _await_harness(awaitable, label=label, peers=peers)

    set_phase("daemon-composition")
    home, _workspace = _scenario_environment(tmp_path)
    environment = _environment_view()
    cfg = {
        "schema_version": 1,
        "providers": ["github"],
        "managed_repos": [
            {
                "provider": "github",
                "org": "beadhive",
                "repo": "live-contract",
                "prefix": "lc",
                "kind": "org-native",
            }
        ],
        "exclude": {"orgs": [], "repos": []},
        "otel": {"enabled": False, "protocol": "grpc"},
    }
    (home / "config.yaml").write_text(json.dumps(cfg))

    credential_path = (home / "daemon-credentials.json").absolute()
    credential = daemon_auth.provision_credential_file(
        credential_path,
        credential_id="live-contract",
        audience="beadhive-host",
        principal="service:baml:developer",
        scopes=(
            AuthScope.MCP_CONTROL,
            AuthScope.OPERATOR_READ,
            AuthScope.ACTIVITY_PUBLISH,
        ),
        expires_at=int(time.time()) + 3_600,
    )
    bearer = credential.bearer.reveal_for_authority()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = int(listener.getsockname()[1])
    settings = HostDaemonConfig(
        enabled=True,
        port=port,
        auth={"credential_file": credential_path},
        http={"allowed_hosts": ["127.0.0.1"]},
        cors={"allowed_origins": ["http://127.0.0.1:3000"]},
        mcp={"mode": "sessionful", "max_sessions": 4},
        shutdown={
            "graceful_seconds": 3,
            "request_drain_seconds": 2,
            "telemetry_flush_seconds": 1,
        },
    )
    identity = run_journal.RunIdentity(
        hive=HIVE,
        bead=bead_id,
        driver="baml",
        provider="codex",
        manifest_digest="sha256:" + "a" * 64,
    )
    journal = run_journal.RunJournal.create(
        identity,
        run_id="run-live-contract",
        writer=run_journal.WRITER_BAML,
    )
    runtime = host_daemon.DaemonRuntime(shutdown_budget=3)
    # The daemon's own readiness signal (published after startup callbacks), not wall time.
    daemon_ready = threading.Event()
    runtime.add_ready_listener(daemon_ready.set)
    product_read_limits: dict[str, float] = {}
    app = _build_product_application(
        state_broker_factory=functools.partial(_broker_without_read_deadline, product_read_limits),
        runtime=runtime,
        control_record=_control_record(home, port),
        cfg=cfg,
        settings=settings,
    )
    append_entered = threading.Event()
    allow_append = threading.Event()
    durable_ack = threading.Event()
    proof_order: list[str] = []
    actual_append = app.state.activity_store.append

    def gated_append(*args, **kwargs):
        append_entered.set()
        # Released by the scenario on every path, including its failure path.
        allow_append.wait()
        result = actual_append(*args, **kwargs)
        proof_order.append("durable-ack")
        durable_ack.set()
        return result

    app.state.activity_store.append = gated_append
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="on",
            timeout_graceful_shutdown=3,
        )
    )

    async def exercise_live() -> tuple[str, ...]:
        set_phase("live-clients")
        auth = {"Authorization": f"Bearer {bearer}"}
        base_url = f"http://127.0.0.1:{port}"
        http_mcp = StreamableHttpTransport(
            f"{base_url}/mcp",
            headers=auth,
            httpx_client_factory=_connection_per_request_client,
        )

        stdio_mcp = _stdio_transport(tmp_path, hive, "stdio-concurrent.log")
        activity = {
            "schemaVersion": 1,
            "runId": journal.run_id,
            "idempotencyKey": "baml:live-contract-1",
            "source": "baml",
            "kind": "provider.progress",
            "occurredAt": int(time.time() * 1_000),
            "expiresAt": int(time.time() * 1_000) + 60_000,
            "payload": {"phase": "running", "seat": "developer", "writer": "baml.provider"},
        }
        set_phase("transport-connect")
        daemon = {"uvicorn": server_task}
        async with _connection_per_request_client(base_url=base_url) as client:
            set_step("daemon readiness published")
            await _wait_for_rendezvous(
                daemon_ready, label="daemon readiness published", peers=daemon
            )
            health = await step("GET /health", client.get("/health"), daemon)
            assert health.status_code == 200
            snapshot = await step(
                "GET hive snapshot",
                client.get(
                    "/api/v1/hives/github%2Fbeadhive%2Flive-contract/snapshot",
                    headers=auth,
                ),
                daemon,
            )
            cursor = _snapshot_cursor(snapshot)
            events_path = "/api/v1/hives/github%2Fbeadhive%2Flive-contract/events"
            # A client context must be entered and left by one task, so these two connects
            # are named but awaited here rather than raced against the daemon task.
            set_step("MCP stdio connect")
            async with _live_mcp_client(stdio_mcp) as stdio_client:
                set_step("MCP HTTP connect")
                async with (
                    _live_mcp_client(http_mcp) as http_client,
                    _connection_per_request_client(base_url=base_url) as sse_client,
                ):
                    stdio_names = sorted(
                        tool.name
                        for tool in await step(
                            "MCP stdio list_tools", stdio_client.list_tools(), daemon
                        )
                    )
                    http_names = sorted(
                        tool.name
                        for tool in await step(
                            "MCP HTTP list_tools", http_client.list_tools(), daemon
                        )
                    )
                    set_phase("activity-stream")
                    set_step("open hive event stream")
                    async with sse_client.stream(
                        "GET",
                        events_path,
                        headers=auth,
                        params={
                            "subscription": cursor["subscriptionId"],
                            "after": f"{cursor['producerEpoch']}:{cursor['sequence']}",
                        },
                    ) as stream:
                        assert stream.status_code == 200
                        tasks["sse-delivery"] = asyncio.create_task(
                            _read_sse_events(
                                stream,
                                idempotency_key=activity["idempotencyKey"],
                                durable_ack=durable_ack,
                            ),
                            name="live-contract-sse-delivery",
                        )
                        tasks["activity-publication"] = asyncio.create_task(
                            client.post(
                                f"/api/v1/runs/{journal.run_id}/activity",
                                headers=auth,
                                json=activity,
                            ),
                            name="live-contract-activity-publication",
                        )
                        publication = tasks["activity-publication"]
                        sse_delivery = tasks["sse-delivery"]
                        # Until the append is released, none of these may end.
                        held = {
                            **daemon,
                            "activity-publication": publication,
                            "sse-delivery": sse_delivery,
                        }
                        set_step("durable append entered")
                        await _wait_for_rendezvous(
                            append_entered, label="durable append entered", peers=held
                        )
                        assert not durable_ack.is_set()
                        assert not publication.done()
                        assert not sse_delivery.done()
                        set_step("child heartbeat while activity publication is blocked")
                        heartbeat_before = int(diagnostics.get("heartbeat_count", 0))
                        heartbeat_after = await _await_harness(
                            _wait_for_child_heartbeat(diagnostics, after=heartbeat_before),
                            label="child heartbeat while activity publication is blocked",
                            peers=held,
                        )
                        diagnostics["blocked_publication_heartbeats"] = (
                            heartbeat_after - heartbeat_before
                        )
                        assert not publication.done()
                        assert not sse_delivery.done()
                        set_phase("overlap-operations")
                        overlap_tasks = {
                            "overlap-config-mutation": asyncio.create_task(
                                http_client.call_tool(
                                    "config_set",
                                    {
                                        "key": "otel.protocol",
                                        "value": "http/protobuf",
                                    },
                                ),
                                name="live-contract-config-mutation",
                            ),
                            "overlap-factory": asyncio.create_task(
                                client.get("/api/v1/factory", headers=auth),
                                name="live-contract-factory",
                            ),
                            "overlap-snapshot": asyncio.create_task(
                                client.get(
                                    "/api/v1/hives/github%2Fbeadhive%2Flive-contract/snapshot",
                                    headers=auth,
                                ),
                                name="live-contract-overlap-snapshot",
                            ),
                            "overlap-direct-cli": asyncio.create_task(
                                asyncio.to_thread(
                                    _run,
                                    "bh",
                                    "work",
                                    "list",
                                    "--json",
                                    cwd=Path(hive),
                                ),
                                name="live-contract-direct-cli",
                            ),
                            "overlap-stdio": asyncio.create_task(
                                stdio_client.list_tools(),
                                name="live-contract-overlap-stdio",
                            ),
                        }
                        tasks.update(overlap_tasks)
                        try:
                            (
                                mutation,
                                factory,
                                overlap_snapshot,
                                direct,
                                overlap_stdio,
                            ) = await _await_harness(
                                asyncio.gather(*overlap_tasks.values()),
                                label="concurrent overlap operations",
                                peers=held,
                            )
                            assert not publication.done()
                            assert not sse_delivery.done()
                        finally:
                            set_phase("activity-release")
                            allow_append.set()
                        set_phase("activity-publication")
                        published = await _await_harness(
                            publication,
                            label="activity publication after append release",
                            peers=daemon,
                        )
                        set_phase("sse-delivery")
                        sse_events = await _await_harness(
                            sse_delivery,
                            label="SSE delivery after durable acknowledgement",
                            peers=daemon,
                        )
                        proof_order.append("sse-delivery")
                        assert durable_ack.is_set()
                    overlap_stdio_names = sorted(tool.name for tool in overlap_stdio)
                    set_step("MCP HTTP disconnect")
                set_step("MCP stdio disconnect")
            set_phase("durable-read")
            durable = await step(
                "GET durable activity",
                client.get(f"/api/v1/runs/{journal.run_id}/activity", headers=auth),
                daemon,
            )

        assert factory.status_code == 200
        assert factory.json()["hives"][0]["hiveId"] == HIVE
        assert overlap_snapshot.status_code == 200
        assert overlap_snapshot.json()["cursor"]["producerEpoch"] == cursor["producerEpoch"]
        assert snapshot.status_code == 200
        assert any(item["id"] == bead_id for item in snapshot.json()["workItems"])
        assert published.status_code == 201
        assert published.json()["status"] == "created"
        assert mutation.data["ok"] is True
        assert mutation.data["new"] == "http/protobuf"
        assert config.get_value("otel.protocol") == {
            "ok": True,
            "value": "http/protobuf",
            "problems": [],
        }
        assert durable.status_code == 200
        durable_activity = durable.json()["activities"][-1]
        durable_id = durable_activity["payload"]["detail"]["activity"]["activityId"]
        assert durable_id == published.json()["activityId"]
        assert sse_events
        assert all(event[1]["producerEpoch"] == cursor["producerEpoch"] for event in sse_events)
        sequences = [event[1]["sequence"] for event in sse_events]
        assert sequences == list(range(cursor["sequence"] + 1, sequences[-1] + 1))
        sse_id, sse_event = sse_events[-1]
        assert sse_event["sequence"] > cursor["sequence"]
        assert sse_event["source"] == "runtime"
        assert sse_event["payload"]["kind"] == "activity"
        assert sse_event["payload"]["runId"] == journal.run_id
        sse_activity = sse_event["payload"]["activity"]
        assert sse_event["payload"] == {
            "kind": "activity",
            "runId": journal.run_id,
            "activity": sse_activity,
        }
        assert sse_activity["hiveId"] == HIVE
        assert sse_activity["runId"] == journal.run_id
        assert sse_activity["beadId"] == bead_id
        assert sse_activity["driver"] == "baml"
        assert sse_activity["provider"] == "codex"
        assert sse_activity["payload"]["name"] == activity["kind"]
        assert sse_activity["payload"]["detail"]["activity"] == {
            "kind": activity["kind"],
            "source": activity["source"],
            "seat": "developer",
            "activityId": durable_id,
            "idempotencyKey": activity["idempotencyKey"],
            "payload": activity["payload"],
        }
        assert sse_id == f"{sse_event['producerEpoch']}:{sse_event['sequence']}"
        assert http_names == stdio_names
        assert overlap_stdio_names == stdio_names
        assert any(item["id"] == bead_id for item in json.loads(direct.stdout))
        return tuple(stdio_names)

    primary_error: BaseException | None = None
    cleanup_error: BaseException | None = None
    stdio_names: tuple[str, ...] = ()
    tasks["uvicorn"] = asyncio.create_task(
        server.serve(sockets=[listener]), name="live-contract-uvicorn"
    )
    server_task = tasks["uvicorn"]
    try:
        set_phase("server-startup")
        while not server.started:
            if server_task.done():
                await server_task
                raise AssertionError("real product daemon stopped before becoming ready")
            await asyncio.sleep(0.02)
        stdio_names = await exercise_live()
    except BaseException as exc:
        primary_error = exc
        diagnostics["failure_phase"] = diagnostics["phase"]
        # Published with the next phase, so a shutdown that then hangs cannot hide this failure.
        diagnostics["primary_error"] = repr(exc)
        diagnostics["task_states_at_failure"] = _task_states(tasks)
    finally:
        allow_append.set()
        set_phase("server-shutdown")
        server.should_exit = True
        try:
            await _await_harness(
                asyncio.shield(server_task),
                label="uvicorn graceful shutdown",
            )
        except BaseException as exc:
            cleanup_error = exc
            diagnostics["cleanup_error"] = repr(exc)
        try:
            app.state.operator_sources.close()
            listener.close()
        except BaseException as exc:
            if cleanup_error is None:
                cleanup_error = exc
            diagnostics["resource_close_error"] = repr(exc)
        diagnostics["task_states"] = _task_states(tasks)

    # Never let cleanup/exit diagnostics mask the actionable scenario failure.
    if primary_error is not None:
        raise primary_error.with_traceback(primary_error.__traceback__)
    if cleanup_error is not None:
        raise cleanup_error.with_traceback(cleanup_error.__traceback__)

    # Refused by the closed listener itself, while the process that served it still runs.
    set_step("GET /health after daemon shutdown")
    await _assert_daemon_refuses(f"http://127.0.0.1:{port}")
    # Direct access runs now, while this process still holds whatever it did not give up.
    set_step("daemon process held for the outage stage")
    await _hold_for_parent(
        control, release, diagnostics, result={"port": port, "stdio_names": list(stdio_names)}
    )
    _assert_environment_unchanged(environment)
    set_phase("scenario-complete")
    diagnostics["task_states"] = _task_states(tasks)
    return {
        "runtime": runtime,
        "app": app,
        "settings": settings,
        "server": server,
        "listener": listener,
        "proof_order": proof_order,
        "product_read_limits": product_read_limits,
    }


def _assert_live_server_cleanup(cleanup: dict[str, Any]) -> None:
    """Assert every live product resource is quiescent before child success."""

    assert cleanup["proof_order"] == ["durable-ack", "sse-delivery"]
    # The product derives its bd read limits from the strict budget, reserving drain time; the
    # scenario then waits for those reads (see _broker_without_read_deadline).
    read_timeout, read_term_grace = operator_sources.process_limits_for_shutdown(3)
    assert read_timeout < 3
    assert cleanup["product_read_limits"] == {
        "timeout": read_timeout,
        "term_grace": read_term_grace,
    }
    assert cleanup["runtime"]["shutdown_started"] is True
    assert cleanup["runtime"]["ready"] is False
    assert cleanup["runtime"]["accepting"] is False
    assert cleanup["runtime"]["shutdown_budget"] == 3
    shutdown = {tuple(result) for result in cleanup["runtime"]["shutdown_results"]}
    # Product budgets stay strict and independent of the more generous test-harness deadline.
    assert cleanup["settings"] == {
        "graceful_seconds": 3,
        "request_drain_seconds": 2,
        "telemetry_flush_seconds": 1,
    }
    assert cleanup["mcp_sessions"] == {
        "active": 0,
        "stopping": True,
        "task_group_none": True,
        "server_instances": 0,
        "session_owners": 0,
    }
    assert cleanup["credential_sessions"] == {
        "active": 0,
        "stopping": True,
        "callback_supervisors": 0,
    }
    assert cleanup["network_admission"] == {"active_mcp_sessions": 0}
    assert cleanup["broker"] == {
        "brokerClosing": True,
        "brokerClosed": True,
        "closing": True,
        "clients": 0,
        "events": 0,
        "inFlightFeedCalls": 0,
        "ownedFeedCalls": 0,
        "hives": {},
        "registryReconcilerRunning": False,
    }
    assert cleanup["operator_sse"] == {"closed": True, "pumps": 0}
    assert cleanup["telemetry"]["started"] is True
    assert cleanup["telemetry"]["stopped"] is True
    assert cleanup["telemetry"]["active_requests"] == 0
    assert cleanup["telemetry"]["active_connections"] == 0
    assert all(depth == 0 for depth in cleanup["telemetry"]["queue_depths"])
    assert cleanup["server"] == {
        "started": True,
        "should_exit": True,
        "force_exit": False,
        "listener_closed": True,
    }
    assert cleanup["non_main_threads"] == []
    assert shutdown == {
        ("credential-sessions", "completed"),
        ("fastmcp-http", "completed"),
        ("daemon-state-broker", "completed"),
        ("daemon-telemetry", "completed"),
        ("beads-service-supervision", "completed"),
    }


def _run_stage(
    name: str,
    body: Callable[..., Awaitable[Any]],
    conclude: Callable[[Any], Any],
    tmp_path: Path,
    *,
    while_held: Callable[[dict[str, Any]], Any] | None = None,
    **inputs: Any,
) -> dict[str, Any]:
    """Run one stage in a process of its own, under its own watchdog.

    With ``while_held``, the stage hands over a result and waits, alive, while that runs. The
    watchdog does not count the wait: it bounds the stage's own time before and after it.
    """

    ctx = process_context()
    parent_control, child_control = ctx.Pipe(duplex=False)
    release = None
    if while_held is not None:
        child_release, release = ctx.Pipe(duplex=False)
        inputs["release"] = child_release
    scenario_process = ctx.Process(
        target=_scenario_stage_process,
        args=(body, conclude, str(tmp_path), inputs, child_control),
        name=f"live-contract-{name}",
    )
    scenario_process.start()
    child_control.close()
    if release is not None:
        child_release.close()
    held = False
    try:
        terminal, forced_cleanup = _wait_for_live_scenario_process(
            scenario_process,
            control=parent_control,
        )
        held = terminal["kind"] == "held"
        if held:
            assert while_held is not None and release is not None
            while_held(terminal["result"])
            release.send(None)
            terminal, forced_cleanup = _wait_for_live_scenario_process(
                scenario_process,
                control=parent_control,
                watchdog_seconds=LIVE_SCENARIO_WATCHDOG_SECONDS - terminal["watched_seconds"],
            )
            held = False
    finally:
        parent_control.close()
        if release is not None:
            release.close()
        if held:  # what ran beside it failed: end the waiting process, which holds no child
            scenario_process.kill()
            scenario_process.join()

    # Surface the scenario's primary phase/task traceback before process cleanup assertions.
    if terminal["kind"] != "passed":
        pytest.fail(
            f"live-contract {name} child failed\n"
            f"diagnostics={json.dumps(terminal['diagnostics'], sort_keys=True)}\n"
            f"{terminal['traceback']}",
            pytrace=False,
        )
    assert not forced_cleanup
    assert not scenario_process.is_alive()
    assert scenario_process.exitcode == 0
    return terminal


@pytest.mark.integration
def test_real_product_app_composes_concurrent_cli_stdio_http_operator_and_activity(
    tmp_path: Path,
) -> None:
    # Three processes over one hive, BH_HOME and port: seeding, the live daemon, and direct
    # access after that daemon stopped, beside its still-living process. Each is bounded by its
    # own watchdog.
    seeded = _run_stage("seed", _run_seed_stage_body, _conclude_clientside_stage, tmp_path)

    def outage(stopped: dict[str, Any]) -> None:
        _run_stage(
            "outage",
            _run_outage_stage_body,
            _conclude_clientside_stage,
            tmp_path,
            bead_id=seeded["result"]["bead_id"],
            hive=seeded["result"]["hive"],
            port=stopped["port"],
            stdio_names=stopped["stdio_names"],
        )

    live = _run_stage(
        "scenario",
        _run_live_contract_scenario_body,
        _conclude_live_stage,
        tmp_path,
        while_held=outage,
        **seeded["result"],
    )
    assert live["diagnostics"]["blocked_publication_heartbeats"] >= 1
    _assert_live_server_cleanup(live["result"]["report"])


async def _read_sse_events(
    response: httpx.Response,
    *,
    idempotency_key: str,
    durable_ack: threading.Event,
) -> tuple[tuple[str, dict], ...]:
    events: list[tuple[str, dict]] = []
    event_id = ""
    data = ""
    async for line in response.aiter_lines():
        if line.startswith("id: "):
            event_id = line.removeprefix("id: ")
        elif line.startswith("data: "):
            data = line.removeprefix("data: ")
        elif not line and event_id and data:
            event = json.loads(data)
            detail = (
                event.get("payload", {})
                .get("activity", {})
                .get("payload", {})
                .get("detail", {})
                .get("activity", {})
            )
            events.append((event_id, event))
            if detail.get("idempotencyKey") == idempotency_key:
                assert durable_ack.is_set()
                return tuple(events)
            event_id = ""
            data = ""
    raise AssertionError("authenticated SSE closed before an operator event arrived")


def test_snapshot_cursor_reports_status_and_body_of_a_not_ready_daemon() -> None:
    starved = httpx.Response(
        503, json={"error": {"code": "snapshot_source_unavailable", "retryable": True}}
    )
    with pytest.raises(AssertionError, match=r"answered 503.*snapshot_source_unavailable"):
        _snapshot_cursor(starved)
    with pytest.raises(AssertionError, match="no cursor"):
        _snapshot_cursor(httpx.Response(200, json={}))
    cursor = {"subscriptionId": "s", "producerEpoch": "e", "sequence": 1}
    assert _snapshot_cursor(httpx.Response(200, json={"cursor": cursor})) == cursor
