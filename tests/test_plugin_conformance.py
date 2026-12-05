"""bh-plugin/1 conformance fixtures and the three protocol rules bh-352g4t settled.

Wire 2.39.0 carries ``plugin-conformance-v1.json``: sessions recorded from today's Python
providers (the native ``worktree.manager@1`` provider and the ``docs`` and ``git`` beadlog
readers) plus the reverse ``host/judge`` call answered by the deterministic judge, and the path
cases of the non-UTF-8 escape. ``scripts/record_plugin_conformance.py`` records them and is the
reference plugin and host these tests drive. Each settled rule has its own tests below:

* reverse calls: the host serves ``host/judge`` while its own request waits;
* backpressure: ``reader/read`` streams under a credit window;
* paths: a non-UTF-8 path crosses as ``{"bytes": <base64>}``, never as a lone surrogate.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from beadhive.kernel.plugins.versions import PLUGIN_WIRE_RELEASE
from beadlog_sources.contracts import ChoiceQuery
from beadlog_sources.judges import DeterministicJudge, choice_request, judgment_response

ROOT = Path(__file__).resolve().parents[1]
# The latest published release: the one whose fixtures `problems()` compares against.
RELEASE = ROOT / "docs" / "schemas" / "wire" / f"v{PLUGIN_WIRE_RELEASE}"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs the git binary")


def _script(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


GEN = _script("generate_plugin_wire_schemas")
REC = _script("record_plugin_conformance")
COMPAT = _script("check_wire_schema_compat")


def _schema(name: str) -> dict[str, Any]:
    return json.loads((RELEASE / name).read_text(encoding="utf-8"))


PROTOCOL = _schema("plugin-protocol-v1.schema.json")
MESSAGES = Draft202012Validator(PROTOCOL)


def _fixtures() -> dict[str, Any]:
    return json.loads((RELEASE / REC.FILENAME).read_text(encoding="utf-8"))


def _session(name: str) -> dict[str, Any]:
    return next(case for case in _fixtures()["sessions"] if case["name"] == name)


def _definition(name: str) -> Draft202012Validator:
    return Draft202012Validator({"$defs": PROTOCOL["$defs"], "$ref": f"#/$defs/{name}"})


class ScriptedChannel:
    """A plugin's channel driven synchronously: ``recv`` asks ``answer`` what the host sends.

    Tests serve it with ``read_ahead=False``, so the plugin reads only when it blocks and a test
    can see exactly where it blocked.
    """

    def __init__(self, script: list[dict[str, Any]], answer=None) -> None:
        self.script = list(script)
        self.answer = answer
        self.sent: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> None:
        # Every message crosses the real framing, so a non-wire value fails here.
        self.sent.append(REC.decode_message(REC.encode_message(message)))

    def recv(self) -> dict[str, Any] | None:
        if self.script:
            return self.script.pop(0)
        return self.answer(self) if self.answer else None


def _request(rid: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        message["params"] = params
    return message


def _initialize(rid: int = 1, *, host_methods: tuple[str, ...] = ()) -> dict[str, Any]:
    params: dict[str, Any] = {
        "protocol": "bh-plugin/1",
        "host": dict(REC.FIXTURE_HOST),
        "plugin_id": "test",
        "config": {},
    }
    if host_methods:
        params["host_methods"] = list(host_methods)
    return _request(rid, "initialize", params)


# -- the fixtures --------------------------------------------------------------------------------


def test_the_published_fixtures_are_what_the_python_providers_record_today() -> None:
    """Two fresh recordings agree with each other and byte for byte with wire 2.39.0."""
    assert REC.problems() == []


def test_fixtures_cover_the_worktree_slot_and_the_docs_and_git_readers() -> None:
    fixtures = _fixtures()
    assert fixtures["$id"] == "urn:beadhive:wire-fixtures:plugin-conformance:1"
    sessions = {case["name"]: case for case in fixtures["sessions"]}
    assert set(sessions) >= {"worktree-manager-native", "beadlog-reader-docs", "beadlog-reader-git"}

    calls = [
        entry["message"]["params"]["method"]
        for entry in sessions["worktree-manager-native"]["exchange"]
        if entry["message"].get("method") == "capability/call"
    ]
    assert {"create", "attach", "remove"} <= set(calls)
    for name in ("docs", "git"):
        exchange = sessions[f"beadlog-reader-{name}"]["exchange"]
        items = [
            item
            for entry in exchange
            if entry["message"].get("method") == "reader/items"
            for item in entry["message"]["params"]["items"]
        ]
        assert items, name
        assert {item["reader"] for item in items} == {name}
    # Every recorded manifest is a valid plugin-manifest:1 declaring the bh-plugin/1 runtime.
    manifest = Draft202012Validator(_schema("plugin-manifest-v1.schema.json"))
    for case in fixtures["sessions"]:
        document = json.loads(case["setup"]["manifest_text"])
        manifest.validate(document)
        assert document["runtime"]["protocol"] == "bh-plugin/1"


def test_every_recorded_message_validates_and_the_checker_has_teeth() -> None:
    fixtures = _fixtures()
    release = COMPAT.load_repository(COMPAT.FilesystemReader(ROOT)).latest
    assert COMPAT.plugin_conformance_errors(fixtures, release.artifacts) == []

    broken = deepcopy(fixtures)
    docs = next(case for case in broken["sessions"] if case["name"] == "beadlog-reader-docs")
    items = next(e for e in docs["exchange"] if e["message"].get("method") == "reader/items")
    items["message"]["params"]["items"][0]["category"] = "not-a-category"
    assert COMPAT.plugin_conformance_errors(broken, release.artifacts)

    unanswered = deepcopy(fixtures)
    unanswered["sessions"][0]["exchange"].pop()
    assert any(
        "never answered" in problem
        for problem in COMPAT.plugin_conformance_errors(unanswered, release.artifacts)
    )

    # Each method comes only from the side allowed to send it.
    reversed_judge = deepcopy(fixtures)
    judge = next(c for c in reversed_judge["sessions"] if c["name"] == "host-judge-deterministic")
    entry = next(e for e in judge["exchange"] if e["message"].get("method") == "host/judge")
    entry["from"] = "host"
    assert any(
        "host/judge is sent by the plugin, not host" in problem
        for problem in COMPAT.plugin_conformance_errors(reversed_judge, release.artifacts)
    )

    # Within a major a published case is never dropped.
    fewer = deepcopy(fixtures)
    fewer["sessions"] = fewer["sessions"][1:]
    assert COMPAT.plugin_conformance_compatibility_errors(fixtures, fewer) == [
        f"conformance case {fixtures['sessions'][0]['name']!r} removed"
    ]
    assert COMPAT.plugin_conformance_compatibility_errors(fixtures, fixtures) == []


def _refusal_session(path: Any) -> dict[str, Any]:
    spec = {"main": "/repo", "branch": "b", "path": path, "identity": "a"}
    call = {"capability": "worktree.manager@1", "method": "create", "args": {"spec": spec}}
    error = {"code": -32602, "message": "<text>"}
    return {
        "name": "refusal",
        "exchange": [
            {"from": "host", "message": _request(1, "capability/call", call)},
            {"from": "plugin", "message": {"jsonrpc": "2.0", "id": 1, "error": error}},
        ],
    }


def test_the_checker_exempts_refusals_only_the_path_codec_explains() -> None:
    release = COMPAT.load_repository(COMPAT.FilesystemReader(ROOT)).latest
    fixtures = _fixtures()
    escaped_utf8 = {"bytes": base64.b64encode(b"/wt/a").decode("ascii")}
    exempt = {**fixtures, "sessions": [_refusal_session(escaped_utf8)]}
    assert COMPAT.plugin_conformance_errors(exempt, release.artifacts) == []
    plain = {**fixtures, "sessions": [_refusal_session("/wt/a")]}
    assert COMPAT.plugin_conformance_errors(plain, release.artifacts) == [
        "session refusal #1: -32602 for params the payload schema accepts"
    ]


def test_a_python_version_mismatch_is_named_not_reported_as_stale(tmp_path: Path) -> None:
    wire = tmp_path / "docs" / "schemas" / "wire"
    shutil.copytree(RELEASE, wire / RELEASE.name)
    shutil.copy(RELEASE.parent / "index.json", wire / "index.json")
    published = wire / RELEASE.name / REC.FILENAME
    document = json.loads(published.read_text(encoding="utf-8"))
    document["recorded_with"]["python"] = "3.0"
    published.write_bytes(REC.dumps(document))
    problems = REC.problems(wire)
    assert any("was recorded with Python 3.0" in problem for problem in problems), problems


@pytest.fixture
def scratch(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path.resolve()
    yield root


@pytest.mark.parametrize("name", [session.name for session in REC.SESSIONS])
def test_each_session_replays_against_its_reference_plugin_over_stdio(
    name: str, scratch: Path
) -> None:
    """A replayer needs only the fixture: rebuild the setup, spawn, replay, compare effects."""
    case = _session(name)
    if "repository" in case["setup"]:
        REC.build_repository(case["setup"]["repository"], scratch / "repo")
        (scratch / "worktrees").mkdir()
    session = next(item for item in REC.SESSIONS if item.name == name)
    assert session.manifest_text == case["setup"]["manifest_text"]
    process = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "record_plugin_conformance.py"), "--serve", name],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=REC.git_env(),
        cwd=scratch,
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        channel = REC.StdioChannel(process.stdout, process.stdin)
        assert REC.replay(case, channel, scratch) == []
        process.stdin.close()
        assert process.wait(timeout=60) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    if "effects" in case:
        effects = REC._replace_strings(REC._worktree_effects(scratch), str(scratch), "${ROOT}")
        assert effects == case["effects"]


# -- rule 1: reverse calls -----------------------------------------------------------------------


def _probe_ask(rid: int, query: dict[str, Any]) -> dict[str, Any]:
    args = {"query": query}
    return _request(
        rid,
        "capability/call",
        {"capability": "conformance.judge-probe@1", "method": "ask", "args": args},
    )


CHOICE = ChoiceQuery(
    "Which bead?",
    {"bh-a1b2c": "log layout segments", "bh-d3e4f": "retention archive"},
    "log layout segments\nmore context",
    "doc-match",
)


def test_the_host_serves_a_reverse_call_while_its_own_request_waits() -> None:
    plugin = REC._probe_plugin(b"{}")
    query = choice_request(CHOICE, model=None)

    def script(host: Any) -> None:
        host.request("initialize", _initialize(host_methods=("host/judge",))["params"])
        reply = host.request(
            "capability/call",
            {"capability": "conformance.judge-probe@1", "method": "ask", "args": {"query": query}},
        )
        assert reply["result"]["value"] == judgment_response(DeterministicJudge().choose(CHOICE))

    log = REC.run_in_process(plugin, script, judge=DeterministicJudge())
    for entry in log:
        MESSAGES.validate(entry["message"])
    shape = [(entry["from"], entry["message"].get("method", "response")) for entry in log[2:]]
    # The plugin's reverse request arrives before the host's call is answered, and the host
    # answers it in between: it never blocks on its own outstanding request.
    assert shape == [
        ("host", "capability/call"),
        ("plugin", "host/judge"),
        ("host", "response"),
        ("plugin", "response"),
    ]
    carrier, reverse = log[2]["message"], log[3]["message"]
    assert reverse["params"]["request"] == carrier["id"]
    _definition("HostJudgeParams").validate(reverse["params"])
    _definition("HostJudgeResult").validate(log[4]["message"]["result"])
    # Each side numbers its own requests: the reverse id may equal a host id without ambiguity.
    assert reverse["id"] == 1 and log[0]["message"]["id"] == 1


def test_a_plugin_sends_no_reverse_request_the_host_did_not_offer() -> None:
    plugin = REC._probe_plugin(b"{}")
    query = choice_request(CHOICE, model=None)
    channel = ScriptedChannel([_initialize(), _probe_ask(2, query)])
    assert plugin.serve(channel, read_ahead=False) == 0
    assert [message.get("method") for message in channel.sent] == [None, None]
    error = channel.sent[1]["error"]
    assert error["code"] == REC.PORT_ERROR and error["data"]["kind"] == "HostCallError"


def test_the_host_refuses_a_reverse_call_it_cannot_attribute_or_does_not_serve() -> None:
    query = choice_request(CHOICE, model=None)
    reverse = _request(5, "host/judge", {"request": 9, "query": query})
    with_judge = REC.HostSession(None, judge=DeterministicJudge())
    assert with_judge._serve(reverse, outstanding=9)["result"]["outcome"] == "bh-a1b2c"
    assert with_judge._serve(reverse, outstanding=3)["error"]["code"] == REC.INVALID_PARAMS
    malformed = _request(5, "host/judge", {"request": 9, "query": {"kind": "guess"}})
    assert with_judge._serve(malformed, outstanding=9)["error"]["code"] == REC.INVALID_PARAMS
    without = REC.HostSession(None)
    assert without._serve(reverse, outstanding=9)["error"]["code"] == REC.METHOD_NOT_FOUND


def test_a_cancel_reaches_a_plugin_waiting_on_its_reverse_call() -> None:
    plugin = REC._probe_plugin(b"{}")
    query = choice_request(CHOICE, model=None)
    cancel = {"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": 2}}
    channel = ScriptedChannel([_initialize(host_methods=("host/judge",)), _probe_ask(2, query)])
    channel.script.append(cancel)  # read while the plugin waits for its host/judge result
    assert plugin.serve(channel, read_ahead=False) == 0
    assert channel.sent[1]["method"] == "host/judge"
    assert channel.sent[2] == {
        "jsonrpc": "2.0",
        "id": 2,
        "error": {"code": REC.CANCELLED, "message": "cancelled"},
    }
    # The host's late answer to the abandoned reverse request is ignored, not misattributed.
    late = {"jsonrpc": "2.0", "id": 1, "result": {"schema": "bh-judge/1", "type": "response"}}
    initialize = _initialize(host_methods=("host/judge",))
    channel = ScriptedChannel([initialize, late, _request(3, "ping")])
    assert plugin.serve(channel, read_ahead=False) == 0
    assert channel.sent[-1] == {"jsonrpc": "2.0", "id": 3, "result": {}}


# -- rule 2: backpressure ------------------------------------------------------------------------


class _Item:
    def __init__(self, n: int) -> None:
        self.n = n

    def to_json(self) -> dict[str, Any]:
        return {"n": self.n}


class _CountingReader:
    name = "count"
    version = "1"
    categories = ("change",)

    def __init__(self, total: int) -> None:
        self.total = total

    def read(self, request: Any) -> Iterator[_Item]:
        del request
        return (_Item(n) for n in range(self.total))


def _reader_server(total: int) -> Any:
    return REC.PluginServer(
        plugin_id="test",
        plugin_version="1.0.0",
        manifest=b"{}",
        readers={"count": _CountingReader(total)},
    )


def _batches(channel: ScriptedChannel) -> int:
    return sum(1 for message in channel.sent if message.get("method") == "reader/items")


def test_a_reader_stream_stops_at_its_window_until_credit_returns() -> None:
    blocked_at: list[int] = []

    def credit(channel: ScriptedChannel) -> dict[str, Any] | None:
        if channel.sent[-1].get("result") is not None:
            return None  # the stream ended: the host closes
        blocked_at.append(_batches(channel))
        return {"jsonrpc": "2.0", "method": "reader/credit", "params": {"request": 2, "batches": 2}}

    read = {"reader": "count", "root": "/repo", "options": {}, "batch": 1, "window": 3}
    channel = ScriptedChannel([_initialize(), _request(2, "reader/read", read)], credit)
    assert _reader_server(7).serve(channel, read_ahead=False) == 0
    # The plugin reads stdin only once its window is spent, and resumes by exactly the credit
    # returned; the final ReadResult costs no credit.
    assert blocked_at == [3, 5]
    assert _batches(channel) == 7
    assert channel.sent[-1] == {"jsonrpc": "2.0", "id": 2, "result": {"count": 7}}
    for message in channel.sent:
        MESSAGES.validate(message)


def test_the_window_defaults_to_eight_batches() -> None:
    blocked_at: list[int] = []

    def stop(channel: ScriptedChannel) -> None:
        blocked_at.append(_batches(channel))
        return None

    read = {"reader": "count", "root": "/repo", "options": {}, "batch": 2}
    channel = ScriptedChannel([_initialize(), _request(2, "reader/read", read)], stop)
    assert _reader_server(100).serve(channel, read_ahead=False) == 0
    assert blocked_at == [REC.DEFAULT_WINDOW] == [8]
    read_params = PROTOCOL["$defs"]["ReadParams"]["properties"]
    assert read_params["window"]["default"] == REC.DEFAULT_WINDOW
    assert read_params["batch"]["default"] == REC.DEFAULT_BATCH


def test_a_cancel_reaches_a_stream_that_waits_for_credit() -> None:
    cancel = {"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": 2}}
    read = {"reader": "count", "root": "/repo", "options": {}, "batch": 1, "window": 2}
    stale = {"jsonrpc": "2.0", "method": "reader/credit", "params": {"request": 2, "batches": 5}}
    channel = ScriptedChannel(
        [_initialize(), _request(2, "reader/read", read), cancel, stale, _request(3, "ping")]
    )
    assert _reader_server(10).serve(channel, read_ahead=False) == 0
    assert _batches(channel) == 2
    assert channel.sent[3]["error"]["code"] == REC.CANCELLED
    # Credit for a stream that is no longer running is ignored.
    assert channel.sent[4] == {"jsonrpc": "2.0", "id": 3, "result": {}}


def test_recorded_reader_sessions_never_exceed_the_window() -> None:
    for name in ("beadlog-reader-docs", "beadlog-reader-git"):
        exchange = _session(name)["exchange"]
        windows: dict[int, int] = {}
        for entry in exchange:
            message = entry["message"]
            if message.get("method") == "reader/read":
                windows[message["id"]] = message["params"].get("window", REC.DEFAULT_WINDOW)
            elif message.get("method") == "reader/items":
                request = message["params"]["request"]
                windows[request] -= 1
                assert windows[request] >= 0, name
            elif message.get("method") == "reader/credit":
                windows[message["params"]["request"]] += message["params"]["batches"]
        read = next(e["message"] for e in exchange if e["message"].get("method") == "reader/read")
        threshold = (read["params"]["window"] + 1) // 2
        credits = [
            e["message"]["params"]["batches"]
            for e in exchange
            if e["message"].get("method") == "reader/credit"
        ]
        items = [e for e in exchange if e["message"].get("method") == "reader/items"]
        # Credit is coalesced: one notification per ceil(window / 2) batches consumed.
        assert credits and all(batches == threshold for batches in credits), name
        assert sum(credits) == len(items) - len(items) % threshold, name
    git = [
        e["message"]["params"]["batches"]
        for e in _session("beadlog-reader-git")["exchange"]
        if e["message"].get("method") == "reader/credit"
    ]
    assert git == [2, 2]  # window 4: the fixture shows coalescing


def test_the_host_coalesces_credit_to_half_the_window() -> None:
    sent: list[int] = []

    def script(host: Any) -> None:
        host.request("initialize", _initialize()["params"])
        read = {"reader": "count", "root": "/repo", "options": {}, "batch": 1, "window": 7}
        host.request("reader/read", read)
        sent.extend(
            entry["message"]["params"]["batches"]
            for entry in host.log
            if entry["message"].get("method") == "reader/credit"
        )

    REC.run_in_process(_reader_server(20), script)
    assert sent == [4, 4, 4, 4, 4]  # ceil(7 / 2) = 4 batches per credit notification


@pytest.mark.parametrize("value", [True, "8", 0, 1025])
def test_window_and_batch_are_typed_as_the_schema_types_them(value: Any) -> None:
    for name in ("window", "batch"):
        if name == "batch" and value == 1025:
            value = 10001
        read = {"reader": "count", "root": "/repo", "options": {}, name: value}
        assert list(_definition("ReadParams").iter_errors(read)), (name, value)
        channel = ScriptedChannel([_initialize(), _request(2, "reader/read", read)])
        assert _reader_server(1).serve(channel, read_ahead=False) == 0
        assert channel.sent[1]["error"]["code"] == REC.INVALID_PARAMS, (name, value)


PIPE_PLUGIN = """
import sys, importlib.util
spec = importlib.util.spec_from_file_location("rec", sys.argv[1])
REC = importlib.util.module_from_spec(spec); sys.modules["rec"] = REC; spec.loader.exec_module(REC)
class Item:
    def __init__(self, n): self.n = n
    def to_json(self): return {"n": self.n, "pad": "x" * 200}
class Reader:
    name = "count"; version = "1"; categories = ("change",)
    def read(self, request): return (Item(n) for n in range(int(sys.argv[2])))
server = REC.PluginServer(plugin_id="p", plugin_version="1.0.0", manifest=b"{}",
                          readers={"count": Reader()})
sys.exit(server.serve(REC.StdioChannel(sys.stdin.buffer, sys.stdout.buffer)))
"""


def test_a_full_window_streams_over_real_pipes(tmp_path: Path) -> None:
    """Review B1: window 1,024 with batch 1 once deadlocked over pipes; it must complete."""
    plugin = tmp_path / "pipe_plugin.py"
    plugin.write_text(PIPE_PLUGIN, encoding="utf-8")
    total = 2 * REC.MAX_WINDOW + 100
    script = str(ROOT / "scripts" / "record_plugin_conformance.py")
    process = subprocess.Popen(
        [sys.executable, str(plugin), script, str(total)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    outcome: dict[str, Any] = {"items": 0}

    def run() -> None:
        assert process.stdin is not None and process.stdout is not None
        host = REC.HostSession(REC.StdioChannel(process.stdout, process.stdin))
        host.request("initialize", _initialize()["params"])

        def count(items: list[dict[str, Any]]) -> None:
            outcome["items"] += len(items)

        read = {"reader": "count", "root": "/repo", "options": {}, "batch": 1}
        read["window"] = REC.MAX_WINDOW
        outcome["reply"] = host.request("reader/read", read, on_items=count)

    watchdog = threading.Thread(target=run, daemon=True)
    watchdog.start()
    watchdog.join(120)  # a deadlock guard, not a timing assertion
    try:
        assert not watchdog.is_alive(), f"stalled after {outcome['items']} items"
        assert outcome["reply"]["result"] == {"count": total}
        assert outcome["items"] == total
        assert process.stdin is not None
        process.stdin.close()  # EOF ends the plugin cleanly
        assert process.wait(60) == 0
    finally:
        if process.poll() is None:
            process.kill()  # the one process this test started
        process.wait()


def test_a_cancel_reaches_a_plugin_that_still_has_credit() -> None:
    """With its input read ahead, the plugin sees $/cancel before its window is spent."""
    arrived = threading.Event()

    class Waiting:
        name = "count"
        version = "1"
        categories = ("change",)

        def read(self, request: Any) -> Iterator[_Item]:
            del request
            yield _Item(0)
            # Hold the second item until the host's $/cancel has reached the plugin's input.
            assert arrived.wait(60), "the cancel never arrived"
            yield _Item(1)
            yield _Item(2)

    server = REC.PluginServer(
        plugin_id="test", plugin_version="1.0.0", manifest=b"{}", readers={"count": Waiting()}
    )
    host_end, plugin_end = REC.channel_pair()

    def note(message: dict[str, Any]) -> None:
        if message.get("method") == "$/cancel":
            arrived.set()

    thread = threading.Thread(
        target=lambda: server.serve(REC.ReadAhead(plugin_end, on_receive=note)), daemon=True
    )
    thread.start()
    host_end.send(_initialize())
    assert "result" in host_end.recv()
    read = {"reader": "count", "root": "/repo", "options": {}, "batch": 1, "window": 100}
    host_end.send(_request(2, "reader/read", read))
    assert host_end.recv()["method"] == "reader/items"
    host_end.send({"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": 2}})
    reply = host_end.recv()
    assert reply["error"]["code"] == REC.CANCELLED  # no second batch: 99 credits were unused
    host_end.close()
    thread.join(60)
    assert not thread.is_alive()


# -- rule 3: paths that are not valid UTF-8 ------------------------------------------------------


def test_published_path_cases_hold_for_the_codec() -> None:
    cases = _fixtures()["path_cases"]
    assert {case["name"] for case in cases} >= {"latin-1-byte", "refused-escaped-utf-8"}
    path = _definition("Path")
    for case in cases:
        if "os_bytes_hex" in case:
            raw = bytes.fromhex(case["os_bytes_hex"])
            wire = json.loads(case["wire_json"])
            assert REC.path_to_wire(raw) == wire, case["name"]
            assert os.fsencode(REC.path_from_wire(wire)) == raw, case["name"]
            path.validate(wire)
            # Valid UTF-8 is always the plain string; only other bytes are escaped.
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                assert wire == {"bytes": base64.b64encode(raw).decode("ascii")}
            else:
                assert wire == text
        else:
            with pytest.raises(REC.WirePathError):
                REC.path_from_wire(json.loads(case["wire_json"]))


def test_a_lone_surrogate_never_reaches_the_wire() -> None:
    escaped = os.fsdecode(b"/repo/caf\xe9")  # Python's surrogateescape form on POSIX
    with pytest.raises(REC.WireValueError):
        REC.encode_message({"jsonrpc": "2.0", "method": "$/log", "params": {"path": escaped}})
    with pytest.raises(REC.WireValueError):
        REC.decode_message(b'{"jsonrpc":"2.0","method":"$/log","params":{"p":"caf\\udce9"}}')
    line = REC.encode_message({"root": REC.path_to_wire(escaped)})
    assert line == b'{"root":{"bytes":"L3JlcG8vY2Fm6Q=="}}\n'


def test_protocol_and_port_payloads_share_one_path_definition() -> None:
    port = _schema("port-worktree-manager-v1.schema.json")
    assert GEN.path_schema() == PROTOCOL["$defs"]["Path"] == port["$defs"]["Path"]
    assert PROTOCOL["$defs"]["ReadParams"]["properties"]["root"] == {"$ref": "#/$defs/Path"}


def test_a_receiver_refuses_a_non_canonical_path_as_invalid_params() -> None:
    escaped = {"bytes": base64.b64encode(b"/repo").decode("ascii")}
    read = {"reader": "count", "root": escaped, "options": {}}
    channel = ScriptedChannel([_initialize(), _request(2, "reader/read", read)])
    assert _reader_server(1).serve(channel, read_ahead=False) == 0
    assert channel.sent[1]["error"]["code"] == REC.INVALID_PARAMS


@pytest.mark.skipif(
    sys.platform != "linux", reason="needs a filesystem that stores arbitrary path bytes"
)
def test_a_non_utf8_worktree_path_crosses_the_boundary(scratch: Path) -> None:
    REC.build_repository(REC.REPOSITORY, scratch / "repo")
    target = os.fsencode(scratch) + b"/wt-caf\xe9"
    spec = {
        "main": str(scratch / "repo"),
        "branch": "wt/latin-1",
        "path": REC.path_to_wire(target),
        "base": "main",
        "identity": "latin-1",
    }
    assert spec["path"] == {"bytes": base64.b64encode(target).decode("ascii")}
    port = Draft202012Validator(_schema("port-worktree-manager-v1.schema.json"))
    replies: list[dict[str, Any]] = []

    def script(host: Any) -> None:
        host.request("initialize", _initialize()["params"])
        call = {"capability": "worktree.manager@1", "method": "create", "args": {"spec": spec}}
        port.validate(call)
        replies.append(host.request("capability/call", call))
        # Without an identity the handle would derive one from the path's non-UTF-8 name,
        # which has no wire form: the spec is refused (-32602) before the provider runs.
        unnamed = {**spec, "branch": "wt/unnamed", "identity": ""}
        unnamed["path"] = REC.path_to_wire(target + b"-unnamed")
        call = {"capability": "worktree.manager@1", "method": "create", "args": {"spec": unnamed}}
        replies.append(host.request("capability/call", call))

    log = REC.run_in_process(REC._worktree_plugin(b"{}"), script)
    for entry in log:
        MESSAGES.validate(entry["message"])
    handle = replies[0]["result"]["value"]
    assert handle["path"] == spec["path"]
    assert os.path.isdir(target)
    assert replies[1]["error"]["code"] == REC.INVALID_PARAMS
    assert not os.path.exists(target + b"-unnamed")
    branches = subprocess.run(
        ["git", "-C", str(scratch / "repo"), "branch", "--list", "wt/unnamed"],
        check=True,
        capture_output=True,
        env=REC.git_env(),
    ).stdout
    assert branches == b""
    listing = subprocess.run(
        ["git", "-C", str(scratch / "repo"), "worktree", "list", "--porcelain", "-z"],
        check=True,
        capture_output=True,
        env=REC.git_env(),
    ).stdout
    assert b"worktree " + target + b"\0" in listing
