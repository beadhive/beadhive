"""Authoritative OperatorEvent sequencing, replay, and transport tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import jsonschema
import pytest
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
from starlette.requests import Request

from beadhive import (
    daemon_auth,
    daemon_contract,
    daemon_state_broker,
    frame_bridge_runtime,
    host_daemon,
    operator_api,
    operator_contract,
    operator_feed,
    operator_sources,
    operator_sse,
    state_stream,
    state_stream_polling,
    state_stream_process,
)
from beadhive.agent_run_summary import Freshness
from beadhive.daemon_config import HostDaemonConfig
from beadhive.daemon_contract import AuthScope
from beadhive.public_readers import AgentRunSnapshot, Coverage
from harness.clock import FakeClock, patch_module_time
from harness.readiness import ReadyFifo
from harness.waits import waits_charged

NOW = datetime(2026, 8, 24, tzinfo=UTC).isoformat().replace("+00:00", "Z")
HIVE = "github/beadhive/beadhive"
HIVE_TWO = "github/beadhive/second"
HIVE_SUBSCRIPTION = operator_contract.hive_subscription_id(HIVE)
HIVE_TWO_SUBSCRIPTION = operator_contract.hive_subscription_id(HIVE_TWO)
UI_OPERATOR_EVENT_FIELDS = {
    "schemaVersion",
    "hiveId",
    "subscriptionId",
    "producerEpoch",
    "sequence",
    "baseSequence",
    "observedAt",
    "generatedAt",
    "source",
    "revision",
    "entity",
    "payload",
}
UI_CONFORMANCE_SHA256 = "f511554a278a9461e44cbec6a8b770859cdd2773a547ce7fa9b758df6047fbc4"


def _snapshot(revision: str, status: str, *, hive: str = HIVE) -> state_stream.ProviderSnapshot:
    return state_stream.ProviderSnapshot(
        scope="hive",
        revision=revision,
        as_of=NOW,
        issues=(
            state_stream.StreamIssue(
                id="bh-1",
                hive=hive,
                issue_type="task",
                status=status,
                priority="P1",
                title="SSE relay",
                updated_at=NOW,
            ),
        ),
    )


class Provider:
    def __init__(self) -> None:
        self.current = _snapshot("beads-1", "open")
        self.fail = False
        self.block = False
        self.refresh_started = threading.Event()
        self.refresh_release = threading.Event()
        self.refresh_finished = threading.Event()
        self.close_called = False

    def refresh(self, _request):
        if self.fail:
            raise RuntimeError("source unavailable")
        if self.block:
            self.refresh_started.set()
            assert self.refresh_release.wait(2)
            self.refresh_finished.set()
        return self.current

    def close(self) -> None:
        self.close_called = True


class MultiProvider:
    def __init__(self) -> None:
        self.current = {
            HIVE: _snapshot("beads-one", "open"),
            HIVE_TWO: _snapshot("beads-two", "open", hive=HIVE_TWO),
        }

    def refresh(self, request):
        return self.current[str(request.hive)]


class ExportBackend:
    """Exercise the production polling adapter with a deterministic engine-shaped read."""

    def __init__(self, records: list[dict]) -> None:
        self.records = records

    def export_jsonl(self, _cwd, out_path, *, env=None):
        del env
        out_path.write_text("".join(f"{json.dumps(row)}\n" for row in self.records))
        return subprocess.CompletedProcess([], 0, "", "")

    def list_gates(self, _cwd):
        return subprocess.CompletedProcess([], 0, "[]", "")


class BlockingCommandBackend:
    """A real process-scope backend command which can outlive the daemon budget."""

    name = "controlled-blocking"

    def __init__(
        self,
        started_path: Path,
        *,
        publication_gate: Path | None = None,
        started_fifo: bool = False,
    ) -> None:
        self.started_path = started_path
        self.started_fifo = started_fifo  # started_path is a ReadyFifo the child writes its pid to
        self.publication_gate = publication_gate
        self.block = False

    def stream_export_command(self, _cwd, out_path):
        if self.block:
            statements = [
                "import os,pathlib,time",
                f"target=pathlib.Path({str(self.started_path)!r})",
                "temporary=target.with_name(target.name+'.'+str(os.getpid())+'.tmp')",
                "temporary.write_text(str(os.getpid()))",
            ]
            if self.publication_gate is not None:
                statements.extend(
                    (
                        f"gate=pathlib.Path({str(self.publication_gate)!r})",
                        "while not gate.exists():",
                        "    time.sleep(0.001)",
                    )
                )
            if self.started_fifo:
                statements.extend(("target.write_text(str(os.getpid()))", "time.sleep(300)"))
            else:
                statements.extend(("os.replace(temporary,target)", "time.sleep(300)"))
            source = "\n".join(statements)
        else:
            record = json.dumps(_raw_issue("open"))
            source = (
                f"import pathlib; pathlib.Path({str(out_path)!r}).write_text({record!r} + '\\n')"
            )
        return [sys.executable, "-c", source]

    def stream_gate_list_command(self, _cwd):
        return [sys.executable, "-c", "print('[]')"]


class VirtualTimeoutProcesses:
    """``subprocess`` for one module, with its ``communicate`` timeouts charged to a ``FakeClock``.

    Real children run for as long as the host makes them, so a loaded host cannot expire a
    product timeout. A child nobody ends reaches the hang ceiling instead; the product timeout
    then expires as usual, costs its own length in virtual time, and is listed in ``expired``.
    """

    def __init__(self, clock: FakeClock, *, hang_ceiling: float = 30.0) -> None:
        expired = self.expired = []

        class Popen(subprocess.Popen):
            def communicate(self, input=None, timeout=None):
                try:
                    return super().communicate(input, timeout=hang_ceiling)
                except subprocess.TimeoutExpired:
                    expired.append(timeout)
                    clock.advance(timeout)
                    raise

        self.Popen = Popen

    def __getattr__(self, name: str):
        return getattr(subprocess, name)


def test_blocking_backend_pid_handoff_is_atomic(tmp_path: Path) -> None:
    started_path = tmp_path / "blocked-backend.pid"
    publication_gate = tmp_path / "publish"
    backend = BlockingCommandBackend(started_path, publication_gate=publication_gate)
    backend.block = True
    process = subprocess.Popen(backend.stream_export_command(tmp_path, tmp_path / "export.jsonl"))

    try:
        deadline = time.monotonic() + 2
        while not tuple(tmp_path.glob("blocked-backend.pid.*.tmp")):
            assert time.monotonic() < deadline, "backend did not stage its PID"
            time.sleep(0.001)

        assert not started_path.exists()
        publication_gate.touch()
        while not started_path.exists():
            assert time.monotonic() < deadline, "backend did not publish its PID"
            time.sleep(0.001)
        assert int(started_path.read_text()) == process.pid
    finally:
        process.terminate()
        process.wait(timeout=2)


def _raw_issue(status: str) -> dict:
    return {
        "_type": "issue",
        "id": "bh-1",
        "title": "SSE relay",
        "issue_type": "task",
        "status": status,
        "priority": 1,
        "updated_at": NOW,
        "labels": [],
        "dependencies": [],
        "assignee": None,
    }


def _sources(tmp_path: Path, provider: Provider) -> operator_sources.OperatorSources:
    cfg = {
        "managed_repos": [
            {
                "provider": "github",
                "org": "beadhive",
                "repo": "beadhive",
                "prefix": "bh",
                "kind": "org-native",
            }
        ]
    }

    def runtime(host: str, source: str) -> AgentRunSnapshot:
        return AgentRunSnapshot(
            host_id=host,
            source_id=source,
            revision="runtime-1",
            summaries=(),
            coverage=Coverage.UNKNOWN,
            coverage_reason="source_missing",
            freshness=Freshness(),
        )

    return operator_sources.OperatorSources(
        cfg=cfg,
        host_id="host-1",
        provider=provider,
        summary_reader=lambda _path, host, source: runtime(host, source),
        journal_base=tmp_path,
        dispatch_sink_for_entry=lambda _cfg, _entry: tmp_path / "dispatch.jsonl",
    )


def _multi_sources(tmp_path: Path) -> operator_sources.OperatorSources:
    cfg = {
        "managed_repos": [
            {
                "provider": "github",
                "org": "beadhive",
                "repo": repo,
                "prefix": "bh" if repo == "beadhive" else "second",
                "kind": "org-native",
            }
            for repo in ("beadhive", "second")
        ]
    }
    return operator_sources.OperatorSources(
        cfg=cfg,
        host_id="host-1",
        provider=MultiProvider(),
        summary_reader=lambda _path, host, source: AgentRunSnapshot(
            host_id=host,
            source_id=source,
            revision="runtime-1",
            summaries=(),
            coverage=Coverage.UNKNOWN,
            coverage_reason="source_missing",
            freshness=Freshness(),
        ),
        journal_base=tmp_path,
        dispatch_sink_for_entry=lambda _cfg, entry: tmp_path / f"{entry['repo']}.jsonl",
    )


def _activity_record(run_id: str, revision: str, kind: str) -> dict[str, object]:
    return {
        "version": "beadhive.daemon-activity/v1",
        "source_revision": revision,
        "timestamp_ms": 1_000,
        "run_id": run_id,
        "hive": HIVE,
        "bead": "bh-q0lol.11",
        "driver": "baml",
        "provider": "codex",
        "manifest_digest": "sha256:" + "a" * 64,
        "provider_continuation": None,
        "writer": "baml.provider",
        "activity": {"kind": kind, "source": "baml", "seat": "developer"},
    }


def test_activity_observer_publishes_named_sse_in_order_and_resets_exact_run(
    tmp_path: Path,
) -> None:
    feed = operator_feed.OperatorFeed(_sources(tmp_path, Provider()), now_millis=lambda: 1_000)
    relay = operator_sse.OperatorEventRelay(
        feed,
        host_daemon.DaemonRuntime(),
        now_millis=lambda: 1_000,
        monotonic=lambda: 1.0,
    )
    snapshot = feed.snapshot_with_cursor(HIVE)
    initial_sequence = snapshot["cursor"]["sequence"]
    first = _activity_record("run-sse", "opaque:activity-1", "provider.progress")
    second = _activity_record("run-sse", "opaque:activity-2", "provider.completed")

    async def exercise():
        client = relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(str(snapshot["cursor"]["producerEpoch"]), 0),
            loop=asyncio.get_running_loop(),
        )
        feed._notify_activity(
            operator_feed.ActivityInstall(
                run_id="run-sse",
                hive_id=HIVE,
                producer_epoch="activity-epoch-1",
                previous_records=(),
                current_records=(first,),
                source_revision="opaque:combined-1",
            )
        )
        feed._notify_activity(
            operator_feed.ActivityInstall(
                run_id="run-sse",
                hive_id=HIVE,
                producer_epoch="activity-epoch-1",
                previous_records=(first,),
                current_records=(first, second),
                source_revision="opaque:combined-2",
            )
        )
        feed._notify_activity(
            operator_feed.ActivityInstall(
                run_id="run-sse",
                hive_id=HIVE,
                producer_epoch="activity-epoch-2",
                previous_records=(first, second),
                current_records=(second,),
                source_revision="opaque:combined-3",
                reset_reason="activity_source_changed",
            )
        )
        client.close()
        return [event.payload for event in relay._hives[HIVE].history]

    events = asyncio.run(exercise())
    assert [event["payload"]["kind"] for event in events] == [
        "activity",
        "activity",
        "activity-reset",
    ]
    assert [event["sequence"] for event in events] == [1, 2, 3]
    assert [event["baseSequence"] for event in events] == [0, 1, 2]
    assert events[0]["payload"]["activity"]["payload"]["name"] == "provider.progress"
    assert events[2]["payload"]["runId"] == "run-sse"
    assert initial_sequence == 0
    assert snapshot["cursor"]["sequence"] == 3
    assert snapshot["cursor"]["subscriptionId"] == HIVE_SUBSCRIPTION
    assert {event["subscriptionId"] for event in events} == {HIVE_SUBSCRIPTION}
    document = operator_api.openapi_document()
    contract_uri = "urn:beadhive:host-openapi-v1"
    registry = Registry().with_resource(
        contract_uri,
        Resource.from_contents(document, default_specification=DRAFT202012),
    )
    validator = jsonschema.Draft202012Validator(
        {"$ref": f"{contract_uri}#/components/schemas/OperatorEvent"},
        registry=registry,
    )
    for event in events:
        validator.validate(event)


def test_activity_observer_requires_live_snapshot_consumer_and_unregisters_on_shutdown(
    tmp_path: Path,
) -> None:
    feed = operator_feed.OperatorFeed(_sources(tmp_path, Provider()), now_millis=lambda: 1_000)
    relay = operator_sse.OperatorEventRelay(
        feed,
        host_daemon.DaemonRuntime(),
        now_millis=lambda: 1_000,
        monotonic=lambda: 1.0,
    )
    record = _activity_record("run-pending", "opaque:activity-1", "provider.progress")
    install = operator_feed.ActivityInstall(
        run_id="run-pending",
        hive_id=HIVE,
        producer_epoch="activity-epoch-1",
        previous_records=(),
        current_records=(record,),
        source_revision="opaque:combined-1",
    )

    feed._notify_activity(install)
    second = _activity_record("run-pending", "opaque:activity-2", "provider.completed")
    assert relay.retained_state()["events"] == 0
    snapshot = feed.snapshot_with_cursor(HIVE)
    feed._notify_activity(install)
    assert relay.retained_state()["events"] == 0
    assert snapshot["cursor"]["sequence"] == 0

    async def exercise():
        client = relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(str(snapshot["cursor"]["producerEpoch"]), 0),
            loop=asyncio.get_running_loop(),
        )
        feed._notify_activity(
            operator_feed.ActivityInstall(
                run_id="run-pending",
                hive_id=HIVE,
                producer_epoch="activity-epoch-1",
                previous_records=(record,),
                current_records=(record, second),
                source_revision="opaque:combined-2",
            )
        )
        assert relay.retained_state()["events"] == 1
        client.close()
        await relay.close()

    asyncio.run(exercise())
    feed._notify_activity(install)
    assert relay.retained_state()["events"] == 0


def _relay(tmp_path: Path, **limits):
    provider = Provider()
    feed = operator_feed.OperatorFeed(_sources(tmp_path, provider), now_millis=lambda: 1000)
    runtime = host_daemon.DaemonRuntime()
    relay = operator_sse.OperatorEventRelay(
        feed,
        runtime,
        now_millis=lambda: 2000,
        **limits,
    )
    return provider, feed, runtime, relay


def _event(frame: bytes) -> tuple[str, dict]:
    lines = frame.decode().splitlines()
    assert lines[0] == "event: operator-event"
    assert lines[1].startswith("id: ")
    assert lines[2].startswith("data: ")
    return lines[1].removeprefix("id: "), json.loads(lines[2].removeprefix("data: "))


def test_exact_sse_subscription_owns_connection_and_queue_gauges_to_zero(tmp_path: Path) -> None:
    _provider, feed, _runtime, relay = _relay(tmp_path)
    snapshot = feed.snapshot_with_cursor(HIVE)

    class Telemetry:
        def __init__(self):
            self.active = 0
            self.depths = []

        def open_connection(self, kind):
            assert kind == "sse"
            self.active += 1
            return object()

        def close_connection(self, _token, *, reason):
            assert reason == "client_closed"
            self.active -= 1

        def set_queue_depth(self, queue, depth):
            self.depths.append((queue, depth))

    telemetry = Telemetry()
    relay.telemetry = telemetry

    async def exercise():
        client = relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(snapshot["cursor"]["producerEpoch"], 0),
            loop=asyncio.get_running_loop(),
        )
        assert telemetry.active == 1
        client.close()

    asyncio.run(exercise())
    assert telemetry.active == 0
    assert ("sse-client", 0) in telemetry.depths


def test_snapshot_boundary_replays_strictly_later_invalidation(tmp_path: Path) -> None:
    provider, feed, _runtime, relay = _relay(tmp_path)
    first = feed.snapshot_with_cursor(HIVE)
    epoch = first["cursor"]["producerEpoch"]
    provider.current = _snapshot("beads-2", "blocked")
    second = feed.snapshot_with_cursor(HIVE)

    async def exercise():
        client = relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(str(epoch), 0),
            loop=asyncio.get_running_loop(),
        )
        frame, closed = relay._take(client)
        client.close()
        return frame, closed

    frame, closed = asyncio.run(exercise())
    assert closed is False and frame is not None
    event_id, event = _event(frame)
    assert event_id == f"{epoch}:1"
    assert (event["sequence"], event["baseSequence"]) == (1, 0)
    assert event["payload"] == {
        "kind": "invalidate",
        "scopes": ["snapshot", "coverage", "directory"],
        "reason": "authoritative hive snapshot changed",
    }
    assert event["entity"] is None
    assert second["cursor"]["sequence"] == 1


def test_snapshot_transition_invalidate_directory_scope_matches_cache_warm(
    tmp_path: Path,
) -> None:
    """A watched hive's real snapshot change (bh-iu6qp) both

    - warms `OperatorSources.hive_summaries` synchronously (pre-existing bh-k3quf eager-warm
      behavior, via `sources.refresh_hive` inside `OperatorFeed.snapshot_with_cursor`), and
    - publishes an `invalidate` event whose `scopes` include `"directory"`, so an already-open
      SSE subscriber knows to re-fetch the factory hive directory instead of waiting out its
      cache TTL.

    This asserts the two stay in lockstep: by the time the directory-scoped event is on the
    wire, the cache it is telling clients to re-fetch is already fresh.
    """

    provider = Provider()
    sources = _sources(tmp_path, provider)
    feed = operator_feed.OperatorFeed(sources, now_millis=lambda: 1000)
    relay = operator_sse.OperatorEventRelay(
        feed, host_daemon.DaemonRuntime(), now_millis=lambda: 2000
    )
    feed.snapshot_with_cursor(HIVE)
    before = dict(sources.hive_summaries.read(sources.registered_hives())[0])

    provider.current = _snapshot("beads-2", "blocked")
    feed.snapshot_with_cursor(HIVE)

    after = dict(sources.hive_summaries.read(sources.registered_hives())[0])
    assert after != before

    assert len(relay._hives[HIVE].history) == 1
    _event_id, event = _event(relay._hives[HIVE].history[0].frame)
    assert event["payload"]["kind"] == "invalidate"
    assert "directory" in event["payload"]["scopes"]


def test_closing_work_removes_it_from_snapshot_and_sse_projection(tmp_path: Path) -> None:
    provider, feed, _runtime, relay = _relay(tmp_path)
    first = feed.snapshot_with_cursor(HIVE)
    provider.current = _snapshot("beads-2", "closed")

    second = feed.snapshot_with_cursor(HIVE)

    assert second["workItems"] == []
    assert second["cursor"]["sequence"] == first["cursor"]["sequence"] + 1
    assert len(relay._hives[HIVE].history) == 1
    _event_id, event = _event(relay._hives[HIVE].history[0].frame)
    assert event["payload"]["kind"] == "invalidate"
    assert event["payload"]["scopes"] == ["snapshot", "coverage", "directory"]


def test_invalidation_transition_overflow_is_atomic_repeatable_and_recoverable(
    tmp_path: Path,
) -> None:
    def two_items(revision: str, status: str) -> state_stream.ProviderSnapshot:
        return state_stream.ProviderSnapshot(
            scope="hive",
            revision=revision,
            as_of=NOW,
            issues=tuple(
                state_stream.StreamIssue(
                    id=f"bh-{index}",
                    hive=HIVE,
                    issue_type="task",
                    status=status,
                    priority="P1",
                    title=f"Atomic batch {index}",
                    updated_at=NOW,
                )
                for index in range(2)
            ),
        )

    provider, feed, _runtime, relay = _relay(tmp_path)
    provider.current = two_items("beads-1", "open")
    first = feed.snapshot_with_cursor(HIVE)
    feed_state = feed._hives[HIVE]
    relay_state = relay._hives[HIVE]
    feed_state.sequence = operator_contract.DEVELOPMENT_MAX_CURSOR_SEQUENCE
    first["cursor"]["sequence"] = feed_state.sequence
    relay_state.sequence = feed_state.sequence
    loop = asyncio.new_event_loop()
    client = relay.subscribe(
        HIVE,
        subscription_id=HIVE_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(relay_state.producer_epoch, relay_state.sequence),
        loop=loop,
    )
    before = (
        feed_state.source_key,
        feed_state.snapshot,
        feed_state.sequence,
        relay_state.source_revision,
        relay_state.sequence,
        len(relay_state.history),
        relay._serial,
        len(relay._retained),
        len(client.queue),
    )
    provider.current = two_items("beads-2", "blocked")

    for _attempt in range(2):
        with pytest.raises(RuntimeError, match="fit the cursor contract"):
            feed.snapshot_with_cursor(HIVE)
        assert (
            feed_state.source_key,
            feed_state.snapshot,
            feed_state.sequence,
            relay_state.source_revision,
            relay_state.sequence,
            len(relay_state.history),
            relay._serial,
            len(relay._retained),
            len(client.queue),
        ) == before

    client.close()
    loop.close()
    feed_state.sequence = operator_contract.DEVELOPMENT_MAX_CURSOR_SEQUENCE - 1
    first["cursor"]["sequence"] = feed_state.sequence
    relay_state.sequence = feed_state.sequence
    recovered = feed.snapshot_with_cursor(HIVE)
    assert recovered["cursor"]["sequence"] == operator_contract.DEVELOPMENT_MAX_CURSOR_SEQUENCE
    assert [event.sequence for event in relay_state.history] == [
        operator_contract.DEVELOPMENT_MAX_CURSOR_SEQUENCE
    ]


def test_relay_event_timestamps_are_json_safe_and_fail_atomically(tmp_path: Path) -> None:
    clock = [operator_contract.DEVELOPMENT_MAX_JSON_SAFE_INTEGER]
    provider = Provider()
    feed = operator_feed.OperatorFeed(_sources(tmp_path, provider), now_millis=lambda: 1_000)
    relay = operator_sse.OperatorEventRelay(
        feed,
        host_daemon.DaemonRuntime(),
        now_millis=lambda: clock[0],
    )
    snapshot = feed.snapshot_with_cursor(HIVE)
    feed_state = feed._hives[HIVE]
    relay_state = relay._hives[HIVE]
    feed_state.sequence = 1
    snapshot["cursor"]["sequence"] = 1
    relay_state.sequence = 1

    assert feed.allocate_events(HIVE, relay._heartbeat) == 2
    _event_id, event = _event(relay_state.history[-1].frame)
    assert daemon_contract.OperatorEvent.model_validate(event).to_wire() == event
    assert frame_bridge_runtime._safe_timestamp(event["observedAt"]) == clock[0]
    assert frame_bridge_runtime._safe_timestamp(event["generatedAt"]) == clock[0]

    before = (
        feed_state.sequence,
        snapshot["cursor"].copy(),
        relay_state.sequence,
        len(relay_state.history),
        relay._serial,
    )
    clock[0] += 1
    with pytest.raises(RuntimeError, match="JSON-safe timestamp"):
        feed.allocate_events(HIVE, relay._heartbeat)
    assert (
        feed_state.sequence,
        snapshot["cursor"],
        relay_state.sequence,
        len(relay_state.history),
        relay._serial,
    ) == before


def test_concurrent_snapshot_handoff_never_exposes_new_state_with_old_cursor(
    tmp_path: Path,
) -> None:
    provider, feed, _runtime, relay = _relay(tmp_path)
    first = feed.snapshot_with_cursor(HIVE)
    provider.current = _snapshot("beads-2", "blocked")
    provider.block = True
    refreshed: list[dict] = []
    installed: list[dict] = []
    refresh_thread = threading.Thread(
        target=lambda: refreshed.append(feed.snapshot_with_cursor(HIVE))
    )
    refresh_thread.start()
    assert provider.refresh_started.wait(1)
    read_thread = threading.Thread(
        target=lambda: installed.append(dict(feed.installed_snapshot(HIVE) or {}))
    )
    read_thread.start()
    read_thread.join(0.02)
    assert read_thread.is_alive(), "installed snapshot read must share the refresh lock"

    provider.refresh_release.set()
    refresh_thread.join(1)
    read_thread.join(1)
    assert not refresh_thread.is_alive() and not read_thread.is_alive()
    assert refreshed[0]["workItems"][0]["status"] == "blocked"
    assert installed[0]["workItems"][0]["status"] == "blocked"
    assert refreshed[0]["cursor"] == installed[0]["cursor"]
    assert refreshed[0]["cursor"]["sequence"] == 1
    event = relay._hives[HIVE].history[0]
    assert event.base_sequence == first["cursor"]["sequence"] == 0
    assert event.sequence == refreshed[0]["cursor"]["sequence"]


def test_production_polling_source_projects_a_real_change_into_sse(
    tmp_path: Path, monkeypatch
) -> None:
    backend = ExportBackend([_raw_issue("open")])
    hive_dir = tmp_path / "hive"
    hive_dir.mkdir()
    monkeypatch.setattr(state_stream_polling.registry, "hive_dir", lambda _entry: hive_dir)
    cfg = {
        "git_workspace": {"hive_match": "triplet"},
        "managed_repos": [
            {
                "provider": "github",
                "org": "beadhive",
                "repo": "beadhive",
                "prefix": "bh",
                "kind": "org-native",
            }
        ],
    }
    provider = state_stream_polling.PollingStateStreamProvider(
        cfg,
        backend=backend,
        poll_interval=0,
        sleeper=lambda _seconds: None,
        now=lambda: datetime(2026, 8, 24, tzinfo=UTC),
    )
    sources = operator_sources.OperatorSources(
        cfg=cfg,
        host_id="host-1",
        provider=provider,
        summary_reader=lambda _path, host, source: AgentRunSnapshot(
            host_id=host,
            source_id=source,
            revision="runtime-1",
            summaries=(),
            coverage=Coverage.UNKNOWN,
            coverage_reason="source_missing",
            freshness=Freshness(),
        ),
        journal_base=tmp_path,
        dispatch_sink_for_entry=lambda _cfg, _entry: tmp_path / "dispatch.jsonl",
    )
    feed = operator_feed.OperatorFeed(sources, now_millis=lambda: 1000)
    relay = operator_sse.OperatorEventRelay(
        feed, host_daemon.DaemonRuntime(), now_millis=lambda: 2000
    )
    first = feed.snapshot_with_cursor(HIVE)
    backend.records = [_raw_issue("blocked")]
    second = feed.snapshot_with_cursor(HIVE)

    assert first["workItems"][0]["status"] == "open"
    assert second["workItems"][0]["status"] == "blocked"
    retained = relay._hives[HIVE].history
    assert len(retained) == 1
    event_id, event = _event(retained[0].frame)
    assert event_id == f"{first['cursor']['producerEpoch']}:1"
    assert event["payload"]["kind"] == "invalidate"
    assert event["entity"] is None


def test_emitted_frame_matches_checked_ui_wire_schema_exactly(tmp_path: Path) -> None:
    """The UI package is cross-repo; its checked shared wire shape is verified here."""

    provider, feed, _runtime, relay = _relay(tmp_path)
    feed.snapshot_with_cursor(HIVE)
    provider.current = _snapshot("beads-2", "blocked")
    feed.snapshot_with_cursor(HIVE)
    event = relay._hives[HIVE].history[0].payload
    document = operator_api.openapi_document()
    schema = document["components"]["schemas"]["OperatorEvent"]

    assert set(schema["required"]) == UI_OPERATOR_EVENT_FIELDS
    assert schema["additionalProperties"] is False
    assert set(event) == UI_OPERATOR_EVENT_FIELDS
    contract_uri = "urn:beadhive:host-openapi-v1"
    registry = Registry().with_resource(
        contract_uri,
        Resource.from_contents(document, default_specification=DRAFT202012),
    )
    jsonschema.Draft202012Validator(
        {"$ref": f"{contract_uri}#/components/schemas/OperatorEvent"},
        registry=registry,
    ).validate(event)
    assert event["source"] in {"beads", "runtime", "git", "mcp", "supervisor", "fixture"}
    assert event["baseSequence"] == event["sequence"] - 1
    assert event["entity"] is None
    assert event["payload"]["kind"] == "invalidate"


@pytest.mark.reads_repo(paths=["**"])
def test_pinned_ui_conformance_frame_is_reproduced_byte_for_byte(
    tmp_path: Path,
) -> None:
    fixture = Path(__file__).parent / "fixtures" / "operator-event-ui-conformance.sse"
    generator = Path(__file__).parent / "proof" / "generate_operator_sse_fixture.py"
    generated = tmp_path / "operator-event-ui-conformance.sse"
    subprocess.run(
        [sys.executable, str(generator), str(generated)],
        cwd=Path(__file__).parents[1],
        check=True,
    )
    frame = fixture.read_bytes()
    assert generated.read_bytes() == frame
    assert hashlib.sha256(frame).hexdigest() == UI_CONFORMANCE_SHA256
    event_id, event = _event(frame)
    assert event_id == f"{event['producerEpoch']}:{event['sequence']}"
    assert set(event) == UI_OPERATOR_EVENT_FIELDS
    assert event["payload"]["kind"] == "invalidate"


def test_heartbeat_advances_feed_cursor_and_is_replayable(tmp_path: Path) -> None:
    _provider, feed, _runtime, relay = _relay(tmp_path)
    snapshot = feed.snapshot_with_cursor(HIVE)
    epoch = str(snapshot["cursor"]["producerEpoch"])
    assert feed.allocate_events(HIVE, relay._heartbeat) == 1
    installed = feed.installed_snapshot(HIVE)
    assert installed is not None and installed["cursor"]["sequence"] == 1

    async def exercise():
        client = relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(epoch, 0),
            loop=asyncio.get_running_loop(),
        )
        frame, _closed = relay._take(client)
        client.close()
        return frame

    frame = asyncio.run(exercise())
    assert frame is not None
    event_id, event = _event(frame)
    assert event_id == f"{epoch}:1"
    assert event["payload"] == {"kind": "heartbeat"}
    assert event["source"] == "supervisor"


def test_relay_restart_creates_a_new_epoch_and_expires_the_old_cursor(tmp_path: Path) -> None:
    provider = Provider()
    sources = _sources(tmp_path, provider)
    first_feed = operator_feed.OperatorFeed(sources, now_millis=lambda: 1000)
    first_relay = operator_sse.OperatorEventRelay(first_feed, host_daemon.DaemonRuntime())
    first = first_feed.snapshot_with_cursor(HIVE)
    old_epoch = str(first["cursor"]["producerEpoch"])
    asyncio.run(first_relay.close())

    second_feed = operator_feed.OperatorFeed(sources, now_millis=lambda: 2000)
    second_relay = operator_sse.OperatorEventRelay(second_feed, host_daemon.DaemonRuntime())
    second = second_feed.snapshot_with_cursor(HIVE)
    assert second["cursor"]["producerEpoch"] != old_epoch
    loop = asyncio.new_event_loop()
    with pytest.raises(operator_sse.ResnapshotRequired, match="cursor_epoch_expired"):
        second_relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(old_epoch, 0),
            loop=loop,
        )
    loop.close()
    asyncio.run(second_relay.close())


def test_operator_sources_does_not_close_an_injected_provider(tmp_path: Path) -> None:
    provider = Provider()
    sources = _sources(tmp_path, provider)
    sources.close()
    assert provider.close_called is False


def test_discontinuity_rotates_epoch_and_reset_replaces_old_replay(tmp_path: Path) -> None:
    provider, feed, _runtime, relay = _relay(tmp_path)
    first = feed.snapshot_with_cursor(HIVE)
    old_epoch = str(first["cursor"]["producerEpoch"])
    loop = asyncio.new_event_loop()
    client = relay.subscribe(
        HIVE,
        subscription_id=HIVE_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(old_epoch, 0),
        loop=loop,
    )
    provider.current = _snapshot("beads-2", "closed")
    feed.snapshot_with_cursor(HIVE)
    assert len(client.queue) == 1
    provider.fail = True
    with pytest.raises(operator_sources.OperatorSourceError, match="source is unavailable"):
        feed.snapshot_with_cursor(HIVE)
    provider.fail = False
    provider.current = _snapshot("beads-3", "open")
    replacement = feed.snapshot_with_cursor(HIVE)
    new_epoch = str(replacement["cursor"]["producerEpoch"])

    assert new_epoch != old_epoch
    assert replacement["cursor"]["sequence"] == 1
    state = relay.retained_state()
    assert state["hives"][HIVE]["events"] == 1
    reset_frame, closed = relay._take(client)
    assert reset_frame is not None and len(client.queue) == 0
    event_id, event = _event(reset_frame)
    assert event_id == f"{new_epoch}:1"
    assert event["payload"]["kind"] == "reset"
    assert closed is False
    assert relay._take(client) == (None, True)
    assert client.close_reason == "resnapshot_required"

    feed.allocate_events(HIVE, relay._heartbeat)
    assert relay._take(client) == (None, True)
    with pytest.raises(operator_sse.ResnapshotRequired, match="cursor_epoch_expired"):
        relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(old_epoch, 1),
            loop=loop,
        )
    client.close()
    loop.close()


def test_reset_disconnect_is_scoped_to_one_hive_subscription(tmp_path: Path) -> None:
    sources = _multi_sources(tmp_path)
    provider = sources.provider
    assert isinstance(provider, MultiProvider)
    feed = operator_feed.OperatorFeed(sources, now_millis=lambda: 1000)
    relay = operator_sse.OperatorEventRelay(feed, host_daemon.DaemonRuntime())
    first = feed.snapshot_with_cursor(HIVE)
    second = feed.snapshot_with_cursor(HIVE_TWO)
    assert first["cursor"]["subscriptionId"] == HIVE_SUBSCRIPTION
    assert second["cursor"]["subscriptionId"] == HIVE_TWO_SUBSCRIPTION
    assert HIVE_SUBSCRIPTION != HIVE_TWO_SUBSCRIPTION
    loop = asyncio.new_event_loop()
    first_client = relay.subscribe(
        HIVE,
        subscription_id=HIVE_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(
            str(first["cursor"]["producerEpoch"]), int(first["cursor"]["sequence"])
        ),
        loop=loop,
    )
    second_client = relay.subscribe(
        HIVE_TWO,
        subscription_id=HIVE_TWO_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(
            str(second["cursor"]["producerEpoch"]), int(second["cursor"]["sequence"])
        ),
        loop=loop,
    )

    feed.mark_hive_discontinuous(HIVE, "source_interrupted")
    provider.current[HIVE] = _snapshot("beads-three", "closed")
    replacement = feed.snapshot_with_cursor(HIVE)

    reset_frame, reset_closed = relay._take(first_client)
    assert reset_frame is not None and reset_closed is False
    _event_id, reset = _event(reset_frame)
    assert reset["producerEpoch"] == replacement["cursor"]["producerEpoch"]
    assert reset["payload"] == {"kind": "reset", "reason": "source_interrupted"}
    assert relay._take(first_client) == (None, True)
    assert first_client.close_reason == "resnapshot_required"

    feed.allocate_events(HIVE_TWO, relay._heartbeat)
    heartbeat_frame, heartbeat_closed = relay._take(second_client)
    assert heartbeat_frame is not None and heartbeat_closed is False
    _event_id, heartbeat = _event(heartbeat_frame)
    assert heartbeat["producerEpoch"] == second["cursor"]["producerEpoch"]
    assert heartbeat["payload"] == {"kind": "heartbeat"}
    assert second_client.closed is False

    first_client.close()
    second_client.close()
    loop.close()


def test_retention_and_slow_client_are_bounded_independently(tmp_path: Path) -> None:
    _provider, feed, _runtime, relay = _relay(
        tmp_path,
        replay_events=2,
        replay_bytes=100_000,
        global_replay_events=2,
        global_replay_bytes=100_000,
        client_queue_events=1,
        client_queue_bytes=100_000,
    )
    snapshot = feed.snapshot_with_cursor(HIVE)

    async def exercise():
        client = relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(str(snapshot["cursor"]["producerEpoch"]), 0),
            loop=asyncio.get_running_loop(),
        )
        feed.allocate_events(HIVE, relay._heartbeat)
        feed.allocate_events(HIVE, relay._heartbeat)
        return client

    client = asyncio.run(exercise())
    retained = relay.retained_state()
    assert client.closed is True and client.close_reason == "slow_consumer"
    assert retained["clients"] == 0
    assert retained["slowDisconnects"] == 1
    assert retained["events"] == 2


def test_closed_event_loop_wake_atomically_releases_client_and_queue(tmp_path: Path) -> None:
    _provider, feed, _runtime, relay = _relay(tmp_path)
    snapshot = feed.snapshot_with_cursor(HIVE)
    loop = asyncio.new_event_loop()
    client = relay.subscribe(
        HIVE,
        subscription_id=HIVE_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(str(snapshot["cursor"]["producerEpoch"]), 0),
        loop=loop,
    )
    loop.close()

    feed.allocate_events(HIVE, relay._heartbeat)

    assert client.closed and client.close_reason == "event_loop_closed"
    assert not client.queue and client.queued_bytes == 0
    assert relay.retained_state()["clients"] == 0
    assert relay._has_clients(HIVE) is False


def test_closed_event_loop_reset_and_shutdown_leave_no_clients_queues_or_tasks(
    tmp_path: Path,
) -> None:
    provider, feed, _runtime, relay = _relay(tmp_path)
    snapshot = feed.snapshot_with_cursor(HIVE)
    loop = asyncio.new_event_loop()
    reset_client = relay.subscribe(
        HIVE,
        subscription_id=HIVE_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(str(snapshot["cursor"]["producerEpoch"]), 0),
        loop=loop,
    )
    loop.close()
    feed.mark_hive_discontinuous(HIVE, "source_interrupted")
    provider.current = _snapshot("beads-2", "closed")
    feed.snapshot_with_cursor(HIVE)

    assert reset_client.closed and reset_client.close_reason == "event_loop_closed"
    assert not reset_client.queue and reset_client.queued_bytes == 0
    assert relay.retained_state()["clients"] == 0

    second_loop = asyncio.new_event_loop()
    replacement = feed.installed_snapshot(HIVE)
    assert replacement is not None
    shutdown_client = relay.subscribe(
        HIVE,
        subscription_id=HIVE_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(
            str(replacement["cursor"]["producerEpoch"]),
            int(replacement["cursor"]["sequence"]),
        ),
        loop=second_loop,
    )
    second_loop.close()
    asyncio.run(relay.close())

    assert shutdown_client.closed and shutdown_client.close_reason == "daemon_shutdown"
    assert not shutdown_client.queue and shutdown_client.queued_bytes == 0
    assert relay.retained_state()["clients"] == 0
    assert not relay._pumps


def test_slow_peer_drop_does_not_interrupt_contiguous_healthy_peer_delivery(
    tmp_path: Path,
) -> None:
    _provider, feed, _runtime, relay = _relay(
        tmp_path,
        client_queue_events=2,
        client_queue_bytes=100_000,
    )
    snapshot = feed.snapshot_with_cursor(HIVE)
    epoch = str(snapshot["cursor"]["producerEpoch"])
    loop = asyncio.new_event_loop()
    slow = relay.subscribe(
        HIVE,
        subscription_id=HIVE_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(epoch, 0),
        loop=loop,
    )
    healthy = relay.subscribe(
        HIVE,
        subscription_id=HIVE_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(epoch, 0),
        loop=loop,
    )
    delivered: list[tuple[int, int]] = []
    for _ in range(3):
        feed.allocate_events(HIVE, relay._heartbeat)
        frame, closed = relay._take(healthy)
        assert frame is not None and closed is False
        _event_id, event = _event(frame)
        delivered.append((event["sequence"], event["baseSequence"]))

    assert delivered == [(1, 0), (2, 1), (3, 2)]
    assert not healthy.closed
    assert slow.closed and slow.close_reason == "slow_consumer"
    healthy.close()
    loop.close()


def test_global_retention_is_shared_across_hives_and_old_cursor_expires(
    tmp_path: Path,
) -> None:
    feed = operator_feed.OperatorFeed(_multi_sources(tmp_path), now_millis=lambda: 1000)
    relay = operator_sse.OperatorEventRelay(
        feed,
        host_daemon.DaemonRuntime(),
        replay_events=10,
        replay_bytes=100_000,
        global_replay_events=2,
        global_replay_bytes=100_000,
    )
    one = feed.snapshot_with_cursor(HIVE)
    two = feed.snapshot_with_cursor(HIVE_TWO)
    feed.allocate_events(HIVE, relay._heartbeat)
    feed.allocate_events(HIVE_TWO, relay._heartbeat)
    feed.allocate_events(HIVE, relay._heartbeat)

    state = relay.retained_state()
    assert state["events"] == 2
    assert state["hives"][HIVE]["events"] == 1
    assert state["hives"][HIVE_TWO]["events"] == 1
    loop = asyncio.new_event_loop()
    with pytest.raises(operator_sse.ResnapshotRequired, match="cursor_expired"):
        relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(str(one["cursor"]["producerEpoch"]), 0),
            loop=loop,
        )
    client = relay.subscribe(
        HIVE_TWO,
        subscription_id=HIVE_TWO_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(str(two["cursor"]["producerEpoch"]), 0),
        loop=loop,
    )
    assert len(client.queue) == 1
    client.close()
    loop.close()


def test_byte_bounds_disconnect_slow_client_and_emit_observable_reason(
    tmp_path: Path, caplog
) -> None:
    _provider, feed, _runtime, relay = _relay(
        tmp_path,
        replay_events=10,
        replay_bytes=1,
        global_replay_events=10,
        global_replay_bytes=1,
        client_queue_events=10,
        client_queue_bytes=1,
    )
    snapshot = feed.snapshot_with_cursor(HIVE)
    loop = asyncio.new_event_loop()
    client = relay.subscribe(
        HIVE,
        subscription_id=HIVE_SUBSCRIPTION,
        cursor=operator_sse.EventCursor(str(snapshot["cursor"]["producerEpoch"]), 0),
        loop=loop,
    )
    with caplog.at_level("WARNING", logger="beadhive.operator_sse"):
        feed.allocate_events(HIVE, relay._heartbeat)

    state = relay.retained_state()
    assert client.closed and client.close_reason == "slow_consumer"
    assert state["events"] == state["bytes"] == 0
    assert state["slowDisconnects"] == 1
    with pytest.raises(operator_sse.ResnapshotRequired, match="cursor_expired"):
        relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(str(snapshot["cursor"]["producerEpoch"]), 0),
            loop=loop,
        )
    record = next(
        record
        for record in caplog.records
        if getattr(record, "disconnect_reason", None) == "slow_consumer"
    )
    assert record.hive_id == HIVE
    loop.close()

    _provider, global_feed, _runtime, global_relay = _relay(
        tmp_path,
        replay_events=10,
        replay_bytes=100_000,
        global_replay_events=10,
        global_replay_bytes=1,
        client_queue_events=10,
        client_queue_bytes=100_000,
    )
    global_feed.snapshot_with_cursor(HIVE)
    global_feed.allocate_events(HIVE, global_relay._heartbeat)
    global_state = global_relay.retained_state()
    assert global_state["events"] == global_state["bytes"] == 0
    global_loop = asyncio.new_event_loop()
    with pytest.raises(operator_sse.ResnapshotRequired, match="cursor_expired"):
        global_relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(str(global_state["hives"][HIVE]["producerEpoch"]), 0),
            loop=global_loop,
        )
    global_loop.close()


def test_detects_retained_cursor_gap_instead_of_rewriting_continuity(tmp_path: Path) -> None:
    _provider, feed, _runtime, relay = _relay(tmp_path)
    snapshot = feed.snapshot_with_cursor(HIVE)
    for _ in range(3):
        feed.allocate_events(HIVE, relay._heartbeat)
    loop = asyncio.new_event_loop()
    with pytest.raises(operator_sse.ResnapshotRequired, match="cursor_in_future"):
        relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(str(snapshot["cursor"]["producerEpoch"]), 4),
            loop=loop,
        )
    relay._hives[HIVE].history.remove(relay._hives[HIVE].history[1])
    with pytest.raises(operator_sse.ResnapshotRequired, match="cursor_gap"):
        relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(str(snapshot["cursor"]["producerEpoch"]), 0),
            loop=loop,
        )
    loop.close()


def test_close_drains_blocking_source_worker_before_removing_feed_observers(
    tmp_path: Path,
) -> None:
    provider, feed, runtime, relay = _relay(tmp_path, poll_interval=0.001, heartbeat_interval=60)
    snapshot = feed.snapshot_with_cursor(HIVE)
    provider.current = _snapshot("beads-2", "closed")
    provider.block = True
    runtime.mark_ready()

    async def exercise() -> None:
        client = relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(
                str(snapshot["cursor"]["producerEpoch"]),
                int(snapshot["cursor"]["sequence"]),
            ),
            loop=asyncio.get_running_loop(),
        )
        relay._start_pump(HIVE)
        assert await asyncio.to_thread(provider.refresh_started.wait, 10)
        close_task = asyncio.create_task(relay.close())
        await asyncio.sleep(0.02)
        assert not close_task.done()
        assert relay.retained_state()["inFlightFeedCalls"] == 1
        assert feed._transition_handler is not None
        provider.refresh_release.set()
        await asyncio.wait_for(close_task, 1)
        assert provider.refresh_finished.is_set()
        assert feed._transition_handler is None
        assert relay.retained_state()["inFlightFeedCalls"] == 0
        assert client.closed and client.close_reason == "daemon_shutdown"

    asyncio.run(exercise())


def test_cancelled_feed_call_ends_as_cancelled_when_its_worker_fails(tmp_path: Path) -> None:
    _provider, _feed, _runtime, relay = _relay(tmp_path)
    entered = threading.Event()
    release = threading.Event()

    def failing_read() -> None:
        entered.set()
        release.wait(30)
        raise operator_sources.OperatorSourceError(
            "snapshot_source_unavailable", "The source failed.", status_code=503
        )

    async def exercise() -> None:
        call = asyncio.create_task(relay._run_feed_call(failing_read))
        try:
            assert await asyncio.to_thread(entered.wait, 30)
            call.cancel()
            await asyncio.sleep(0)
        finally:
            release.set()
        await asyncio.wait({call})
        # A source error here would be retried by the pump, which would then outlive its cancel.
        assert call.cancelled()
        assert relay.retained_state()["inFlightFeedCalls"] == 0

    asyncio.run(exercise())


def test_production_process_owner_terminates_blocked_backend_within_shutdown_budget(
    tmp_path: Path, monkeypatch
) -> None:
    # Process timeouts and the termination grace run on this clock, and so does every wait that
    # waits_charged sees while the relay closes (loop timers, time.sleep, timed Condition and
    # Event waits). The shutdown budget is then checked against the time the daemon chose to
    # spend, not the time a loaded host took. A delay that harness.waits cannot see, such as a
    # Lock.acquire(timeout=) or a select, is NOT counted here.
    clock = FakeClock()
    processes = VirtualTimeoutProcesses(clock)
    monkeypatch.setattr(state_stream_process, "subprocess", processes)
    patch_module_time(monkeypatch, clock, state_stream_process)
    started = ReadyFifo(tmp_path / "blocked-backend.pid")
    backend = BlockingCommandBackend(started.path, started_fifo=True)
    hive_dir = tmp_path / "hive"
    hive_dir.mkdir()
    monkeypatch.setattr(state_stream_polling.engine, "get_engine", lambda _cfg: backend)
    monkeypatch.setattr(state_stream_polling.registry, "hive_dir", lambda _entry: hive_dir)
    cfg = {
        "managed_repos": [
            {
                "provider": "github",
                "org": "beadhive",
                "repo": "beadhive",
                "prefix": "bh",
                "kind": "org-native",
            }
        ]
    }
    runtime = host_daemon.DaemonRuntime(shutdown_budget=1.0)
    process_timeout, process_grace = operator_sources.process_limits_for_shutdown(
        runtime.shutdown_budget
    )
    sources = operator_sources.OperatorSources(
        cfg=cfg,
        host_id="host-1",
        summary_reader=lambda _path, host, source: AgentRunSnapshot(
            host_id=host,
            source_id=source,
            revision="runtime-1",
            summaries=(),
            coverage=Coverage.UNKNOWN,
            coverage_reason="source_missing",
            freshness=Freshness(),
        ),
        dispatch_sink_for_entry=lambda _cfg, _entry: tmp_path / "dispatch.jsonl",
        process_timeout=process_timeout,
        process_term_grace=process_grace,
    )
    assert sources._process_scope is not None
    assert sources._process_scope.timeout < runtime.shutdown_budget
    feed = operator_feed.OperatorFeed(sources, now_millis=lambda: 1000)
    relay = operator_sse.OperatorEventRelay(
        feed, runtime, poll_interval=0.001, heartbeat_interval=60
    )
    snapshot = feed.snapshot_with_cursor(HIVE)
    backend.block = True
    runtime.mark_ready()

    async def exercise() -> tuple[operator_sse.EventSubscription, float, int]:
        client = relay.subscribe(
            HIVE,
            subscription_id=HIVE_SUBSCRIPTION,
            cursor=operator_sse.EventCursor(
                str(snapshot["cursor"]["producerEpoch"]),
                int(snapshot["cursor"]["sequence"]),
            ),
            loop=asyncio.get_running_loop(),
        )
        relay._start_pump(HIVE)
        pid = await started.await_pid()
        closing = clock.monotonic()
        with waits_charged(monkeypatch, clock):
            await relay.close()
        return client, clock.monotonic() - closing, pid

    client, spent, pid = asyncio.run(exercise())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    # Closing ended the backend itself; it did not sit out the backend's own process timeout.
    assert processes.expired == []
    assert spent < runtime.shutdown_budget
    assert client.closed and client.close_reason == "daemon_shutdown"
    assert relay.retained_state()["inFlightFeedCalls"] == 0
    assert feed._transition_handler is None
    assert not feed._install_observers


def test_event_route_rejects_conflicts_and_checked_resnapshot(tmp_path: Path) -> None:
    _provider, feed, runtime, relay = _relay(tmp_path)
    snapshot = feed.snapshot_with_cursor(HIVE)
    epoch = snapshot["cursor"]["producerEpoch"]

    from beadhive import operator_api

    api = operator_api.OperatorAPI(
        sources=feed.sources,
        feed=feed,
        host_id="host-1",
        instance_id="instance-1",
        ready=lambda: runtime.ready,
        events=relay.events,
    )
    app = host_daemon.build_application(runtime=runtime, routes=api.routes())

    async def exercise():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8420"
            ) as client:
                conflict = await client.get(
                    "/api/v1/hives/github%2Fbeadhive%2Fbeadhive/events",
                    params={"subscription": HIVE_SUBSCRIPTION, "after": f"{epoch}:0"},
                    headers={"Last-Event-ID": f"{epoch}:1"},
                )
                expired = await client.get(
                    "/api/v1/hives/github%2Fbeadhive%2Fbeadhive/events",
                    params={"subscription": "hive:wrong", "after": f"{epoch}:0"},
                )
                alias = await client.get(
                    "/api/v1/hives/github%2Fbeadhive%2Fbeadhive/events",
                    params={"subscription": "hive:wrong", "cursor": f"{epoch}:0"},
                )
                identical = await client.get(
                    "/api/v1/hives/github%2Fbeadhive%2Fbeadhive/events",
                    params={
                        "subscription": "hive:wrong",
                        "after": f"{epoch}:0",
                        "cursor": f"{epoch}:0",
                    },
                    headers={"Last-Event-ID": f"{epoch}:0"},
                )
                alias_conflict = await client.get(
                    "/api/v1/hives/github%2Fbeadhive%2Fbeadhive/events",
                    params={
                        "subscription": HIVE_SUBSCRIPTION,
                        "after": f"{epoch}:0",
                        "cursor": f"{epoch}:1",
                    },
                )
                return conflict, expired, alias, identical, alias_conflict

    conflict, expired, alias, identical, alias_conflict = asyncio.run(exercise())
    assert (conflict.status_code, conflict.json()["error"]["code"]) == (
        400,
        "conflicting_event_cursors",
    )
    assert expired.status_code == 409
    assert expired.json() == {"error": "wrong_subscription", "action": "resnapshot"}
    document = operator_api.openapi_document()
    contract_uri = "urn:beadhive:host-openapi-v1"
    registry = Registry().with_resource(
        contract_uri,
        Resource.from_contents(document, default_specification=DRAFT202012),
    )
    jsonschema.Draft202012Validator(
        {"$ref": f"{contract_uri}#/components/schemas/Resnapshot"},
        registry=registry,
    ).validate(expired.json())
    success = document["paths"]["/api/v1/hives/{hive_id}/events"]["get"]["responses"]["200"]
    assert success["headers"] == {
        "Cache-Control": {"schema": {"const": "no-cache, no-transform"}},
        "X-Accel-Buffering": {"schema": {"const": "no"}},
    }

    async def live_success_headers():
        request = Request(
            {
                "type": "http",
                "method": "GET",
                "path": f"/api/v1/hives/{HIVE}/events",
                "raw_path": b"/api/v1/hives/github%2Fbeadhive%2Fbeadhive/events",
                "query_string": (
                    f"subscription={HIVE_SUBSCRIPTION}&after={epoch}:0".encode("ascii")
                ),
                "headers": [],
                "path_params": {"hive_id": HIVE},
            }
        )
        response = await relay.events(request)
        headers = dict(response.headers)
        await relay.close()
        return headers

    headers = asyncio.run(live_success_headers())
    assert headers["cache-control"] == "no-cache, no-transform"
    assert headers["x-accel-buffering"] == "no"
    assert alias.json() == identical.json() == expired.json()
    assert (alias_conflict.status_code, alias_conflict.json()["error"]["code"]) == (
        400,
        "conflicting_event_cursors",
    )


def test_event_cursor_bounds_precede_integer_conversion_and_are_documented(
    tmp_path: Path,
) -> None:
    _provider, feed, runtime, relay = _relay(tmp_path)
    snapshot = feed.snapshot_with_cursor(HIVE)
    epoch = str(snapshot["cursor"]["producerEpoch"])
    huge_sequence = f"{epoch}:{'9' * 5_000}"
    huge_epoch = f"{'e' * 5_000}:0"

    for value in (huge_sequence, huge_epoch):
        with pytest.raises(operator_sources.OperatorSourceError) as caught:
            operator_sse.EventCursor.parse(value)
        assert (caught.value.code, caught.value.status_code) == ("invalid_event_cursor", 400)

    api = operator_api.OperatorAPI(
        sources=feed.sources,
        feed=feed,
        host_id="host-1",
        instance_id="instance-1",
        ready=lambda: runtime.ready,
        events=relay.events,
    )
    app = host_daemon.build_application(runtime=runtime, routes=api.routes())

    async def exercise():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(
                app=app,
                client=("127.0.0.1", 5000),
                raise_app_exceptions=False,
            )
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8420"
            ) as client:
                query = await client.get(
                    "/api/v1/hives/github%2Fbeadhive%2Fbeadhive/events",
                    params={"subscription": HIVE_SUBSCRIPTION, "after": huge_sequence},
                )
                header = await client.get(
                    "/api/v1/hives/github%2Fbeadhive%2Fbeadhive/events",
                    params={"subscription": HIVE_SUBSCRIPTION},
                    headers={"Last-Event-ID": huge_sequence},
                )
                return query, header

    for response in asyncio.run(exercise()):
        assert (response.status_code, response.json()["error"]["code"]) == (
            400,
            "invalid_event_cursor",
        )

    document = operator_api.openapi_document()
    cursor_schema = document["components"]["schemas"]["EventCursorString"]
    assert cursor_schema["maxLength"] == operator_sse.MAX_EVENT_CURSOR_LENGTH == 85
    parameters = document["paths"]["/api/v1/hives/{hive_id}/events"]["get"]["parameters"]
    cursor_parameters = {
        parameter["name"]: parameter
        for parameter in parameters
        if parameter["name"] in {"after", "cursor", "Last-Event-ID"}
    }
    assert set(cursor_parameters) == {"after", "cursor", "Last-Event-ID"}
    assert all("85-byte" in parameter["description"] for parameter in cursor_parameters.values())


@pytest.mark.parametrize(
    ("mutation", "expected_reason"),
    [
        ("expiry", daemon_auth.AuthFailureCode.EXPIRED),
        ("revocation", daemon_auth.AuthFailureCode.REVOKED),
        ("rotation", daemon_auth.AuthFailureCode.ROTATED),
    ],
)
def test_configured_app_revalidates_only_the_affected_live_sse_session(
    tmp_path: Path,
    monkeypatch,
    mutation: str,
    expected_reason: daemon_auth.AuthFailureCode,
) -> None:
    credential_file = (tmp_path / "daemon-credentials.json").absolute()
    affected = daemon_auth.provision_credential_file(
        credential_file,
        credential_id="affected",
        audience="beadhive-host",
        principal="operator:affected",
        scopes=(AuthScope.OPERATOR_READ,),
        expires_at=200,
    )
    healthy = daemon_auth.add_credential(
        credential_file,
        credential_id="healthy",
        audience="beadhive-host",
        principal="operator:healthy",
        scopes=(AuthScope.OPERATOR_READ,),
        expires_at=300,
    )
    settings = HostDaemonConfig(
        enabled=True,
        auth={
            "credential_file": credential_file,
            "session_revalidation_seconds": 0.02,
        },
        sse={"heartbeat_seconds": 60},
    )
    runtime = host_daemon.DaemonRuntime(shutdown_budget=1.0)
    provider = Provider()
    broker = daemon_state_broker.DaemonStateBroker(
        sources=_sources(tmp_path, provider),
        runtime=runtime,
        settings=settings,
        relay_factory=operator_sse.OperatorEventRelay,
        registry_poll_interval=60,
    )
    snapshot = broker.feed.snapshot_with_cursor(HIVE)
    monkeypatch.setattr(
        daemon_state_broker.DaemonStateBroker,
        "for_host",
        classmethod(lambda _cls, **_kwargs: broker),
    )
    app = host_daemon.build_product_application(
        runtime=runtime,
        control_record=host_daemon.ControlRecord(
            contract=host_daemon.CONTRACT_VERSION,
            account_id="uid:test",
            bh_home=str(tmp_path),
            host_id="host-1",
            instance_id="instance-1",
            pid=1,
            process_start="test:1",
            listener_host="127.0.0.1",
            listener_port=8737,
            started_at=NOW,
        ),
        listener_host="127.0.0.1",
        listener_port=8737,
        cfg=broker.sources.cfg,
        settings=settings,
        state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host,
    )
    now = [199.99]
    app.state.auth_authority.clock = lambda: now[0]
    raw_path = b"/api/v1/hives/github%2Fbeadhive%2Fbeadhive/events"
    path = "/api/v1/hives/github/beadhive/beadhive/events"
    query = (
        f"subscription={HIVE_SUBSCRIPTION}&after={snapshot['cursor']['producerEpoch']}:"
        f"{snapshot['cursor']['sequence']}"
    ).encode()

    async def exercise() -> tuple[object, object]:
        async def start_stream(token: str):
            received: asyncio.Queue[dict[str, object]] = asyncio.Queue()
            await received.put({"type": "http.request", "body": b"", "more_body": False})
            started = asyncio.Event()
            sent: list[dict[str, object]] = []

            async def receive() -> dict[str, object]:
                return await received.get()

            async def send(message: dict[str, object]) -> None:
                sent.append(message)
                if message["type"] == "http.response.start":
                    started.set()

            scope = {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "scheme": "http",
                "method": "GET",
                "path": path,
                "raw_path": raw_path,
                "query_string": query,
                "root_path": "",
                "headers": [
                    (b"host", b"localhost"),
                    (b"authorization", f"Bearer {token}".encode()),
                ],
                "client": ("127.0.0.1", 5000),
                "server": ("127.0.0.1", 8737),
                "state": {},
            }
            task = asyncio.create_task(app(scope, receive, send))
            await asyncio.wait_for(started.wait(), 0.5)
            return task, received, sent

        async with app.router.lifespan_context(app):
            affected_token = affected.bearer.reveal_for_authority()
            healthy_token = healthy.bearer.reveal_for_authority()
            affected_task, _affected_receive, affected_sent = await start_stream(affected_token)
            healthy_task, healthy_receive, healthy_sent = await start_stream(healthy_token)
            registry = app.state.credential_sessions
            assert registry.active_session_count == 2
            last_successful_check = now[0]
            before = set(broker.relay._hives[HIVE].clients)
            assert len(before) == 2

            if mutation == "expiry":
                now[0] = 200.0
            elif mutation == "revocation":
                daemon_auth.revoke_credential(credential_file, "affected")
                now[0] += settings.auth.session_revalidation_seconds
            else:
                daemon_auth.rotate_credential(credential_file, "affected")
                now[0] += settings.auth.session_revalidation_seconds

            await asyncio.wait_for(affected_task, 0.5)
            assert not healthy_task.done()
            assert registry.active_session_count == 1
            remaining = set(broker.relay._hives[HIVE].clients)
            removed = before - remaining
            assert len(remaining) == len(removed) == 1
            affected_client = removed.pop()
            healthy_client = remaining.pop()
            assert affected_client.closed and affected_client.close_reason == expected_reason.value
            assert not affected_client.queue and affected_client.queued_bytes == 0
            assert not healthy_client.closed
            assert registry.closure_records[-1].reason is expected_reason
            assert (
                registry.closure_records[-1].detected_at - last_successful_check
                <= settings.auth.session_revalidation_seconds + 1e-9
            )

            rendered = repr((registry.closure_records, affected_sent, healthy_sent, app.state))
            assert affected_token not in rendered and healthy_token not in rendered

            await healthy_receive.put({"type": "http.disconnect"})
            await asyncio.wait_for(healthy_task, 0.5)
            assert registry.active_session_count == 0
            assert len(registry.closure_records) == 1
            assert healthy_client.closed and healthy_client.close_reason == "client_closed"
            return registry, broker

    registry, closed_broker = asyncio.run(exercise())
    assert registry.active_session_count == 0
    assert closed_broker.retained_state()["clients"] == 0
    assert not closed_broker.relay._pumps
