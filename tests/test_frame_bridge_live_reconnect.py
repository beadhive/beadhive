"""The live harness's reconnect step against a scripted bridge: what it accepts and refuses.

``test_frame_bridge_live.py`` runs the same step against the real daemon and bridge. A real run can
only show the answers it happened to get, so every answer that must fail is pinned here. So is every
way in which the harness's wait for a forced export failure can end without that failure.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from tests.harness import frame_bridge_live as live


def _sse(*lines: str) -> httpx.Response:
    return httpx.Response(200, text="".join(f"{line}\n" for line in lines))


def _invalidation(*cursors: str) -> httpx.Response:
    events = [
        (f"id: {cursor}", "event: snapshot-invalidated", "data: {}", "") for cursor in cursors
    ]
    return _sse(*(line for event in events for line in event))


def _snapshot(cursor: str, *titles: str) -> httpx.Response:
    items = [{"title": f"Frame Bridge {title}"} for title in titles]
    return httpx.Response(200, json={"snapshot": {"eventCursor": cursor, "workItems": items}})


def _refusal(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code}})


CONTROL = _sse(*live.RESNAPSHOT_EVENT)
STALE = _refusal(409, "resnapshot_required")
OLDER = _snapshot("b:3", "seed", "event one")
FRESH = _snapshot("b:4", "seed", "event one", "event two")


def _reconnect(*answers: httpx.Response) -> tuple[tuple[str, str], list[str], list[str]]:
    """Reconnect at cursor ``a:1`` to a bridge that gives *answers*, one per request."""
    pending = iter(answers)
    asked: list[str] = []
    created: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params.get("cursor", "snapshot"))
        scripted = next(pending)
        return httpx.Response(scripted.status_code, content=scripted.content)

    with httpx.Client(base_url="http://bridge", transport=httpx.MockTransport(answer)) as client:
        result = live._reconnect(
            client, cursor="a:1", headers={}, create=created.append, diagnose=lambda: "log tails"
        )
    return result, asked, created


def test_reconnect_resumes_at_the_next_sequence_of_the_same_epoch() -> None:
    assert _reconnect(_invalidation("a:2")) == (
        (live.RESUMED, "a:2"),
        ["a:1"],
        ["Frame Bridge event two"],
    )


@pytest.mark.parametrize("cursor", ["b:2", "a:1", "a:3"])
def test_reconnect_refuses_an_invalidation_that_does_not_resume(cursor: str) -> None:
    with pytest.raises(AssertionError, match=f"{cursor} does not resume a:1"):
        _reconnect(_invalidation(cursor))


@pytest.mark.parametrize(
    ("refusal", "answer"), [(CONTROL, live.CONTROL_EVENT), (STALE, live.STALE_CURSOR)]
)
def test_reconnect_recovers_once_from_a_new_snapshot(refusal: httpx.Response, answer: str) -> None:
    assert _reconnect(refusal, FRESH, _invalidation("b:5")) == (
        (live.RECOVERED.format(answer), "b:5"),
        ["a:1", "snapshot", "b:4"],
        ["Frame Bridge event two", "Frame Bridge event three"],
    )


def test_reconnect_waits_for_event_two_when_the_new_snapshot_predates_it() -> None:
    assert _reconnect(CONTROL, OLDER, _invalidation("b:4", "b:5"), FRESH) == (
        (live.RECOVERED.format(live.CONTROL_EVENT), "b:5"),
        ["a:1", "snapshot", "b:3", "snapshot"],
        ["Frame Bridge event two", "Frame Bridge event three"],
    )


@pytest.mark.parametrize(
    ("answers", "problem"),
    [
        ([CONTROL, _snapshot("a:4", "event two")], "within one producer epoch"),
        ([STALE, _snapshot("a:4", "event two")], "within one producer epoch"),
        ([CONTROL, OLDER, _sse()], "carried no invalidation"),
        ([CONTROL, OLDER, _invalidation("b:5")], "b:5 does not resume b:3"),
        ([CONTROL, OLDER, CONTROL], "resnapshot-required"),
        ([CONTROL, OLDER, _invalidation("b:4"), OLDER], "lacks event two"),
        ([CONTROL, OLDER, _invalidation("b:4"), FRESH], "carried no invalidation"),
        ([CONTROL, _refusal(503, "runtime_unavailable")], "resnapshot answered 503"),
        ([CONTROL, FRESH, _sse()], "carried no invalidation"),
        ([CONTROL, FRESH, _invalidation("b:6")], "b:6 does not resume b:4"),
        ([CONTROL, FRESH, _invalidation("c:5")], "c:5 does not resume b:4"),
        ([CONTROL, FRESH, CONTROL], "resnapshot-required"),
        ([STALE, FRESH, STALE], "unexpected SSE status 409"),
        ([_refusal(409, "scope_conflict")], "unexpected SSE status 409"),
        ([_refusal(503, "runtime_unavailable")], "unexpected SSE status 503"),
        ([_sse("id: a:2", "event: other", "data: {}", "")], "carried no invalidation"),
        ([_sse(*live.RESNAPSHOT_EVENT, "event: other", "")], "carried no invalidation"),
    ],
)
def test_reconnect_refuses_every_other_answer(answers: list[httpx.Response], problem: str) -> None:
    with pytest.raises(AssertionError, match=problem):
        _reconnect(*answers)


linux_only = pytest.mark.skipif(sys.platform != "linux", reason="the harness waits on pidfds")


@pytest.fixture
def fail_next_export(tmp_path: Path) -> Callable[..., None]:
    """The harness's fault, whose shim is ``tmp_path / "fault" / "bd"``."""
    bd = tmp_path / "bd"
    bd.write_text("#!/bin/sh\n", encoding="utf-8")
    bd.chmod(0o755)
    return live._export_fault(tmp_path / "fault", {"PATH": f"{tmp_path}:/usr/bin:/bin"})


@pytest.fixture
def open_stream() -> Iterator[Iterator[bytes]]:
    """The body of an event stream that stays open, and silent, for the whole test."""
    test_over = threading.Event()

    def body() -> Iterator[bytes]:
        test_over.wait()
        yield b""

    yield body()
    test_over.set()


def _failing_body() -> Iterator[bytes]:
    yield b"id: a:2\n"
    raise httpx.ReadError("connection reset")


def _until_stdin_closes() -> subprocess.Popen[bytes]:
    return subprocess.Popen(["cat"], stdin=subprocess.PIPE)


@linux_only
@pytest.mark.parametrize("exiting", ["daemon", "bridge"])
def test_the_fault_wait_ends_when_a_process_exits(
    exiting: str, fail_next_export: Callable[..., None], open_stream: Iterator[bytes]
) -> None:
    events = live._EventLines(httpx.Response(200, content=open_stream))
    with _until_stdin_closes() as daemon, _until_stdin_closes() as bridge:
        owed_by = {"daemon": daemon, "bridge": bridge}
        owed_by[exiting].stdin.close()
        with pytest.raises(AssertionError, match=f"^the {exiting} exited before an export took"):
            fail_next_export(events, **owed_by)


@linux_only
@pytest.mark.parametrize(
    ("body", "end"),
    [(lambda: iter(()), "ended"), (_failing_body, "failed")],
    ids=["ended", "failed"],
)
def test_the_fault_wait_ends_with_the_event_stream(
    body: Callable[[], Iterator[bytes]], end: str, fail_next_export: Callable[..., None]
) -> None:
    events = live._EventLines(httpx.Response(200, content=body()))
    with _until_stdin_closes() as daemon, _until_stdin_closes() as bridge:
        with pytest.raises(AssertionError, match=f"^the event stream {end} before an export took"):
            fail_next_export(events, daemon=daemon, bridge=bridge)


@linux_only
def test_a_taken_fault_that_ends_the_stream_is_no_failure(
    fail_next_export: Callable[..., None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even when the wait looked at the FIFO just before the shim wrote, and saw only the end."""
    real = live.select.select
    monkeypatch.setattr(
        live.select, "select", lambda fds, *rest: real(fds if rest[2:] else fds[1:], *rest)
    )

    def body() -> Iterator[bytes]:
        assert subprocess.run([tmp_path / "fault" / "bd", "export"], check=False).returncode == 1
        yield CONTROL.content

    events = live._EventLines(httpx.Response(200, content=body()))
    fail_next_export(events)
    assert list(events) == live.RESNAPSHOT_EVENT


def test_leaving_a_watched_stream_hangs_up_on_the_bridge() -> None:
    """A reader blocked on the socket would otherwise keep the connection, and its slot, open."""
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def serve() -> None:
            connection, _ = listener.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\nid: a:2\n")
                assert connection.recv(1) == b""

        bridge = threading.Thread(target=serve, daemon=True)
        bridge.start()
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        with httpx.Client(base_url=origin, timeout=None, trust_env=False) as client:
            with live._open_events(client, cursor="a:1", headers={}, diagnose=str) as lines:
                os.close(lines.watch())
                assert next(lines) == "id: a:2"
            bridge.join()
