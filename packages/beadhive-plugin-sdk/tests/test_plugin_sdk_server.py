"""The SDK's plugin server, driven with a stand-in port and an unchanged provider class.

No timing: the server is driven synchronously (``read_ahead=False``) over a scripted channel, or
as a real process over real pipes, where the only wait is a hang guard.
"""

from __future__ import annotations

import base64
import hashlib
import os
import subprocess
import sys
import textwrap
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeVar

import pytest

from beadhive_plugin_sdk import (
    HostCallError,
    PluginServer,
    PortSpec,
    ServedMethods,
    ServedPort,
)
from beadhive_plugin_sdk.wire import (
    CANCELLED,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    NOT_INITIALIZED,
    PORT_ERROR,
    UNKNOWN_TARGET,
    WireValueError,
    decode_message,
    encode_message,
    path_to_wire,
)

HANG_GUARD = 120.0  # seconds: a deadlock guard for the real-pipe tests, never an assertion
HOST = {"beadhive": "0.42.6", "plugin_kernel": "1.0.0", "wire_release": "2.39.0"}


# -- a stand-in port and an ordinary provider class ----------------------------------------------

SpecT = TypeVar("SpecT", contravariant=True)
ResultT = TypeVar("ResultT", covariant=True)


@dataclass(frozen=True)
class Job:
    name: str
    where: Path
    owner: str = ""
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Done:
    name: str
    count: int


@dataclass(frozen=True)
class Traits:
    flavour: str
    limits: Mapping[str, int]


class JobFailed(Exception):
    def __init__(self, path: Path, code: int, message: str) -> None:
        super().__init__(message)
        self.path = path
        self.code = code
        self.message = message


class JobPort(Protocol[SpecT, ResultT]):
    @property
    def flavour(self) -> str: ...

    @property
    def limits(self) -> Mapping[str, int]: ...

    def run(self, job: SpecT, loud: bool = False) -> ResultT: ...

    def fail(self, job: SpecT) -> ResultT: ...


class OrdinaryProvider:
    """A provider that knows nothing about bh-plugin/1: it implements the port and nothing else."""

    flavour = "plain"
    limits = {"jobs": 4}

    def __init__(self) -> None:
        self.ran: list[Job] = []

    def run(self, job: Job, loud: bool = False) -> Done:
        self.ran.append(job)
        return Done(job.name.upper() if loud else job.name, len(self.ran))

    def fail(self, job: Job) -> Done:
        raise JobFailed(job.where, 3, f"cannot run {job.name}")


NEEDS_OWNER_FOR_BYTES = {
    "description": "A job whose `where` is in bytes form must name its owner.",
    "if": {"required": ["where"], "properties": {"where": {"type": "object"}}},
    "then": {"required": ["owner"], "properties": {"owner": {"minLength": 1}}},
}

PORT = PortSpec(
    capability="test.jobs",
    api_version=1,
    protocol=JobPort,
    bindings={SpecT: Job, ResultT: Done},
    attributes=Traits,
    errors=(JobFailed,),
    refinements={"Job": NEEDS_OWNER_FOR_BYTES},
)


class ScriptedChannel:
    """A plugin's channel driven synchronously; every message crosses the real framing."""

    def __init__(self, script: list[dict[str, Any]]) -> None:
        self.script = list(script)
        self.sent: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> None:
        self.sent.append(decode_message(encode_message(message)))

    def recv(self) -> dict[str, Any] | None:
        return self.script.pop(0) if self.script else None


def request(rid: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        message["params"] = params
    return message


def initialize(rid: int = 1, **extra: Any) -> dict[str, Any]:
    params = {"protocol": "bh-plugin/1", "host": dict(HOST), "plugin_id": "t", "config": {}}
    return request(rid, "initialize", {**params, **extra})


def call(rid: int, method: str, args: dict[str, Any]) -> dict[str, Any]:
    return request(
        rid, "capability/call", {"capability": "test.jobs@1", "method": method, "args": args}
    )


def make_server(provider: Any | None = None, **extra: Any) -> PluginServer:
    served = ServedPort(PORT, provider or OrdinaryProvider())
    return PluginServer(
        plugin_id="t",
        plugin_version="1.0.0",
        manifest=b'{"plugin_id": "t"}',
        capabilities={"test.jobs@1": served},
        **extra,
    )


def exchange(server: PluginServer, *messages: dict[str, Any]) -> list[dict[str, Any]]:
    channel = ScriptedChannel([initialize(), *messages])
    assert server.serve(channel, read_ahead=False) == 0
    return channel.sent


JOB = {"name": "build", "where": "/srv/build", "owner": "o"}


# -- serving an unchanged provider ---------------------------------------------------------------


def test_initialize_reports_the_port_methods_attributes_and_manifest_digest() -> None:
    sent = exchange(make_server())
    result = sent[0]["result"]
    assert result["protocol"] == "bh-plugin/1"
    assert result["manifest_sha256"] == hashlib.sha256(b'{"plugin_id": "t"}').hexdigest()
    (served,) = result["serves"]["capabilities"]
    assert served == {
        "capability": "test.jobs@1",
        "methods": ["fail", "run"],
        "attributes": {"flavour": "plain", "limits": {"jobs": 4}},
    }


def test_a_call_runs_the_provider_with_decoded_arguments_and_returns_its_wire_value() -> None:
    provider = OrdinaryProvider()
    sent = exchange(make_server(provider), call(2, "run", {"job": JOB, "loud": True}))
    assert sent[1]["result"] == {"value": {"name": "BUILD", "count": 1}}
    assert provider.ran == [Job("build", Path("/srv/build"), "o")]  # a Path, not a string


def test_a_default_argument_may_be_omitted() -> None:
    provider = OrdinaryProvider()
    sent = exchange(make_server(provider), call(2, "run", {"job": JOB}))
    assert sent[1]["result"]["value"]["name"] == "build"


def test_a_provider_exception_is_a_typed_port_error_with_its_fields() -> None:
    sent = exchange(make_server(), call(2, "fail", {"job": JOB}))
    error = sent[1]["error"]
    assert error["code"] == PORT_ERROR
    assert error["data"] == {
        "kind": "JobFailed",
        "fields": {"path": "/srv/build", "code": 3, "message": "cannot run build"},
    }


def test_an_untyped_provider_exception_keeps_its_class_name() -> None:
    class Broken(OrdinaryProvider):
        def run(self, job: Job, loud: bool = False) -> Done:
            raise RuntimeError("boom")

    sent = exchange(make_server(Broken()), call(2, "run", {"job": JOB}))
    assert sent[1]["error"]["code"] == PORT_ERROR
    assert sent[1]["error"]["data"] == {"kind": "RuntimeError"}


def test_unknown_methods_and_capabilities_are_unknown_targets() -> None:
    sent = exchange(
        make_server(),
        call(2, "rename", {}),
        request(3, "capability/call", {"capability": "other@1", "method": "run", "args": {}}),
        request(4, "no/such"),
    )
    assert [m["error"]["code"] for m in sent[1:]] == [
        UNKNOWN_TARGET,
        UNKNOWN_TARGET,
        METHOD_NOT_FOUND,
    ]


def test_nothing_is_served_before_initialize() -> None:
    channel = ScriptedChannel([call(1, "run", {"job": JOB})])
    assert make_server().serve(channel, read_ahead=False) == 0
    assert channel.sent[0]["error"]["code"] == NOT_INITIALIZED


def test_a_request_that_is_not_jsonrpc_2_is_invalid() -> None:
    channel = ScriptedChannel([{"id": 1, "method": "ping"}])
    make_server().serve(channel, read_ahead=False)
    assert channel.sent[0]["error"]["code"] == INVALID_REQUEST


# -- refusals name the field, and run before the provider ----------------------------------------


@pytest.mark.parametrize(
    ("args", "named"),
    [
        ({}, "job"),
        ({"job": {"where": "/x"}}, "job.name"),
        ({"job": {**JOB, "name": 7}}, "job.name"),
        ({"job": {**JOB, "extra": 1}}, "extra"),
        ({"job": {**JOB, "where": {"bytes": "L3g="}}}, "job.where"),  # valid UTF-8, escaped
        ({"job": JOB, "loud": "yes"}, "loud"),
        ({"job": JOB, "nope": 1}, "nope"),
        ({"job": {**JOB, "tags": "a"}}, "job.tags"),
    ],
)
def test_a_refused_argument_is_invalid_params_naming_the_member(
    args: dict[str, Any], named: str
) -> None:
    provider = OrdinaryProvider()
    sent = exchange(make_server(provider), call(2, "run", args))
    assert sent[1]["error"]["code"] == INVALID_PARAMS
    assert named in sent[1]["error"]["message"]
    assert provider.ran == []  # the refusal precedes every effect


def test_a_port_refinement_refuses_before_the_provider_runs() -> None:
    raw = b"/srv/caf\xe9"
    unnamed = {"name": "n", "where": path_to_wire(os.fsdecode(raw)), "owner": ""}
    provider = OrdinaryProvider()
    sent = exchange(
        make_server(provider),
        call(2, "run", {"job": unnamed}),
        call(3, "run", {"job": {**unnamed, "owner": "me"}}),
    )
    assert sent[1]["error"]["code"] == INVALID_PARAMS
    assert "job.owner" in sent[1]["error"]["message"]
    assert sent[2]["result"]["value"]["count"] == 1  # only the named spec ran
    assert provider.ran[0].where == Path(os.fsdecode(raw))


@pytest.mark.parametrize("params", [{}, {"capability": 1}, {"capability": "a@1", "method": "m"}])
def test_a_malformed_call_names_the_missing_member(params: dict[str, Any]) -> None:
    sent = exchange(make_server(), request(2, "capability/call", params))
    assert sent[1]["error"]["code"] == INVALID_PARAMS
    assert any(name in sent[1]["error"]["message"] for name in ("capability", "method", "args"))


def test_a_port_whose_refinement_the_sdk_cannot_enforce_is_refused_up_front() -> None:
    odd = PortSpec(
        capability="test.jobs",
        api_version=1,
        protocol=JobPort,
        bindings={SpecT: Job, ResultT: Done},
        attributes=Traits,
        errors=(),
        refinements={"Job": {"pattern": "^x"}},
    )
    with pytest.raises(TypeError, match="pattern"):
        ServedPort(odd, OrdinaryProvider())


# -- strings are valid Unicode -------------------------------------------------------------------


def test_a_reply_with_a_lone_surrogate_fails_closed_and_never_reaches_the_wire() -> None:
    class Latin(OrdinaryProvider):
        def run(self, job: Job, loud: bool = False) -> Done:
            return Done(os.fsdecode(b"caf\xe9"), 1)  # a non-path string with no wire form

    channel = ScriptedChannel([initialize(), call(2, "run", {"job": JOB})])
    make_server(Latin()).serve(channel, read_ahead=False)
    assert channel.sent[1]["error"]["code"] == INTERNAL_ERROR
    for message in channel.sent:
        encode_message(message).decode("utf-8")  # every message is valid UTF-8


def test_a_non_utf8_path_leaves_as_the_canonical_bytes_form() -> None:
    raw = b"/srv/caf\xe9"

    class Echo(OrdinaryProvider):
        def run(self, job: Job, loud: bool = False) -> Done:
            assert os.fsencode(job.where) == raw
            return Done("ok", 1)

    spec = {"name": "n", "where": {"bytes": base64.b64encode(raw).decode()}, "owner": "o"}
    sent = exchange(make_server(Echo()), call(2, "run", {"job": spec}))
    assert sent[1]["result"]["value"]["name"] == "ok"


# -- shutdown, EOF and the transport -------------------------------------------------------------


def test_shutdown_is_answered_and_the_server_then_waits_for_eof() -> None:
    channel = ScriptedChannel([initialize(), request(2, "shutdown")])
    reads: list[str] = []
    original = channel.recv

    def recv() -> dict[str, Any] | None:
        message = original()
        reads.append("eof" if message is None else message["method"])
        return message

    channel.recv = recv  # type: ignore[method-assign]
    assert make_server().serve(channel, read_ahead=False) == 0
    assert channel.sent[1] == {"jsonrpc": "2.0", "id": 2, "result": None}
    assert reads == ["initialize", "shutdown", "eof"]  # it read through to EOF before returning


def test_eof_ends_the_server_quietly() -> None:
    channel = ScriptedChannel([initialize()])
    assert make_server().serve(channel, read_ahead=False) == 0
    assert len(channel.sent) == 1


def test_an_incompatible_protocol_or_kernel_is_refused() -> None:
    bad = initialize()
    bad["params"]["protocol"] = "bh-plugin/9"
    other = initialize(2)
    other["params"]["host"] = {**HOST, "plugin_kernel": "2.0.0"}
    channel = ScriptedChannel([bad, other])
    make_server().serve(channel, read_ahead=False)
    assert [m["error"]["code"] for m in channel.sent] == [-32002, -32002]


def test_the_host_config_and_offered_reverse_methods_are_kept() -> None:
    server = make_server()
    exchange_channel = ScriptedChannel([initialize(config={"a": 1}, host_methods=["host/judge"])])
    server.serve(exchange_channel, read_ahead=False)
    assert server.config == {"a": 1}
    assert server.host_methods == {"host/judge"}


# -- reverse calls, cancellation, streams --------------------------------------------------------


def probe_server() -> PluginServer:
    server = make_server()

    def ask(args: Mapping[str, Any]) -> Any:
        try:
            return server.reverse("host/judge", {"query": args["query"]})
        except HostCallError as exc:
            return {"refused": exc.code}

    server.capabilities["probe@1"] = ServedMethods("probe@1", {"ask": ask})
    return server


def ask(rid: int) -> dict[str, Any]:
    params = {"capability": "probe@1", "method": "ask", "args": {"query": {"q": 1}}}
    return request(rid, "capability/call", params)


def test_a_reverse_call_names_the_carrying_request_and_returns_the_hosts_answer() -> None:
    sent: list[dict[str, Any]] = []

    class Host(ScriptedChannel):
        def recv(self) -> dict[str, Any] | None:
            if self.script:
                return self.script.pop(0)
            reverse = next((m for m in self.sent if m.get("method") == "host/judge"), None)
            if reverse is not None and not sent:
                sent.append(reverse)
                return {"jsonrpc": "2.0", "id": reverse["id"], "result": {"answer": 1}}
            return None

    channel = Host([initialize(host_methods=["host/judge"]), ask(2)])
    probe_server().serve(channel, read_ahead=False)
    assert sent[0]["params"] == {"request": 2, "query": {"q": 1}}
    assert channel.sent[-1]["result"] == {"value": {"answer": 1}}


def test_a_reverse_method_the_host_did_not_offer_is_refused_without_sending() -> None:
    channel = ScriptedChannel([initialize(), ask(2)])
    probe_server().serve(channel, read_ahead=False)
    assert channel.sent[-1]["result"] == {"value": {"refused": METHOD_NOT_FOUND}}
    assert all(m.get("method") != "host/judge" for m in channel.sent)


def test_a_cancel_ends_a_wait_on_a_reverse_call() -> None:
    channel = ScriptedChannel(
        [
            initialize(host_methods=["host/judge"]),
            ask(2),
            {"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": 2}},
        ]
    )
    probe_server().serve(channel, read_ahead=False)
    assert channel.sent[-1]["error"]["code"] == CANCELLED


@dataclass
class Item:
    n: int

    def to_json(self) -> dict[str, Any]:
        return {"n": self.n}


class Counter:
    name = "count"
    version = "1"
    categories = ("change",)

    def __init__(self, total: int) -> None:
        self.total = total
        self.requests: list[Any] = []

    def read(self, request: Any) -> Any:
        self.requests.append(request)
        return (Item(n) for n in range(self.total))


def reader_server(total: int) -> tuple[PluginServer, Counter]:
    reader = Counter(total)
    server = PluginServer(
        plugin_id="r", plugin_version="1.0.0", manifest=b"{}", readers={"count": reader}
    )
    return server, reader


def read_call(rid: int, **extra: Any) -> dict[str, Any]:
    return request(rid, "reader/read", {"reader": "count", "root": "/repo", "options": {}, **extra})


def test_a_reader_stops_at_its_window_until_credit_arrives() -> None:
    server, reader = reader_server(5)

    class Host(ScriptedChannel):
        def recv(self) -> dict[str, Any] | None:
            if self.script:
                return self.script.pop(0)
            batches = [m for m in self.sent if m.get("method") == "reader/items"]
            if len(batches) == 2 and not any("result" in m and m["id"] == 2 for m in self.sent[1:]):
                return {
                    "jsonrpc": "2.0",
                    "method": "reader/credit",
                    "params": {"request": 2, "batches": 5},
                }
            return None

    channel = Host([initialize(), read_call(2, batch=1, window=2)])
    server.serve(channel, read_ahead=False)
    items = [m for m in channel.sent if m.get("method") == "reader/items"]
    assert [m["params"]["items"] for m in items] == [[{"n": n}] for n in range(5)]
    assert channel.sent[-1]["result"] == {"count": 5}
    assert reader.requests[0].root == Path("/repo")  # the SDK's own ReadRequest


def test_a_cancel_stops_a_stream_that_waits_for_credit() -> None:
    server, _ = reader_server(5)
    channel = ScriptedChannel(
        [
            initialize(),
            read_call(2, batch=1, window=1),
            {"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": 2}},
        ]
    )
    server.serve(channel, read_ahead=False)
    assert channel.sent[-1]["error"]["code"] == CANCELLED


@pytest.mark.parametrize(
    ("extra", "named"),
    [({"batch": 0}, "batch"), ({"window": 1025}, "window"), ({"batch": True}, "batch")],
)
def test_window_and_batch_are_refused_naming_the_member(extra: dict[str, Any], named: str) -> None:
    server, _ = reader_server(1)
    channel = ScriptedChannel([initialize(), read_call(2, **extra)])
    server.serve(channel, read_ahead=False)
    assert channel.sent[-1]["error"]["code"] == INVALID_PARAMS
    assert named in channel.sent[-1]["error"]["message"]


def test_a_root_that_is_not_a_canonical_path_is_refused_naming_root() -> None:
    server, _ = reader_server(1)
    root = {"bytes": base64.b64encode(b"/repo").decode()}  # valid UTF-8 must travel as a string
    channel = ScriptedChannel(
        [initialize(), request(2, "reader/read", {**read_call(2)["params"], "root": root})]
    )
    server.serve(channel, read_ahead=False)
    assert channel.sent[-1]["error"]["code"] == INVALID_PARAMS
    assert "root" in channel.sent[-1]["error"]["message"]


def test_a_subscription_handler_receives_the_event() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    server = PluginServer(
        plugin_id="s",
        plugin_version="1.0.0",
        manifest=b"{}",
        subscriptions={"sub-1": lambda event, context: seen.append((event, context))},
    )
    channel = ScriptedChannel(
        [
            initialize(),
            request(
                2,
                "lifecycle/deliver",
                {"subscription_id": "sub-1", "event": "e", "context": {"k": 1}},
            ),
            request(
                3, "lifecycle/deliver", {"subscription_id": "nope", "event": "e", "context": {}}
            ),
        ]
    )
    server.serve(channel, read_ahead=False)
    assert seen == [("e", {"k": 1})]
    assert channel.sent[2]["error"]["code"] == UNKNOWN_TARGET


def test_a_manifest_path_is_read_as_the_digested_bytes(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"
    path.write_bytes(b'{"x": 1}\n')
    server = PluginServer(plugin_id="m", plugin_version="1", manifest=path)
    assert server.manifest == b'{"x": 1}\n'


# -- a real process over real pipes --------------------------------------------------------------

PIPE_PLUGIN = textwrap.dedent(
    """
    import sys
    from beadhive_plugin_sdk import PluginServer, serve_stdio

    class Item:
        def __init__(self, n): self.n = n
        def to_json(self): return {"n": self.n, "pad": "x" * 200}

    class Reader:
        name = "count"; version = "1"; categories = ("change",)
        def read(self, request):
            print("a provider that prints to stdout", flush=True)  # must not corrupt the wire
            return (Item(n) for n in range(int(sys.argv[1])))

    server = PluginServer(plugin_id="p", plugin_version="1.0.0", manifest=b"{}",
                          readers={"count": Reader()})
    sys.exit(serve_stdio(server))
    """
)


def run_plugin(tmp_path: Path, total: int) -> subprocess.Popen[bytes]:
    script = tmp_path / "pipe_plugin.py"
    script.write_text(PIPE_PLUGIN, encoding="utf-8")
    src = Path(__file__).resolve().parents[1] / "src"
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(src)}
    return subprocess.Popen(
        [sys.executable, str(script), str(total)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def test_a_full_window_streams_over_real_pipes_and_stdout_stays_protocol_only(
    tmp_path: Path,
) -> None:
    """Window 1,024 with batch 1 deadlocks a plugin that reads only between its writes."""
    from beadhive_plugin_sdk.wire import MAX_WINDOW, StdioChannel

    total = 2 * MAX_WINDOW + 100
    process = run_plugin(tmp_path, total)
    assert process.stdin is not None and process.stdout is not None
    outcome: dict[str, Any] = {"items": 0}

    def host() -> None:
        channel = StdioChannel(process.stdout, process.stdin)  # type: ignore[arg-type]
        channel.send(initialize())
        assert channel.recv()["result"]["plugin_id"] == "p"  # type: ignore[index]
        channel.send(read_call(2, batch=1, window=MAX_WINDOW))
        consumed = 0
        while True:
            message = channel.recv()
            assert message is not None
            if message.get("method") == "reader/items":
                outcome["items"] += len(message["params"]["items"])
                consumed += 1
                if consumed == MAX_WINDOW // 2:  # coalesced credit, as the host does
                    channel.send(
                        {
                            "jsonrpc": "2.0",
                            "method": "reader/credit",
                            "params": {"request": 2, "batches": consumed},
                        }
                    )
                    consumed = 0
            elif message.get("id") == 2:
                outcome["reply"] = message
                break
        channel.send(request(3, "shutdown"))
        assert channel.recv() == {"jsonrpc": "2.0", "id": 3, "result": None}

    thread = threading.Thread(target=host, daemon=True)
    thread.start()
    thread.join(HANG_GUARD)
    try:
        assert not thread.is_alive(), f"stalled after {outcome['items']} items"
        assert outcome["reply"]["result"] == {"count": total}
        assert outcome["items"] == total
        process.stdin.close()  # EOF after shutdown: the plugin exits 0
        assert process.wait(HANG_GUARD) == 0
        assert b"a provider that prints" in (process.stderr.read() if process.stderr else b"")
    finally:
        if process.poll() is None:
            process.kill()  # the one process this test started
        process.wait()


def test_eof_without_shutdown_ends_a_real_plugin_with_status_zero(tmp_path: Path) -> None:
    process = run_plugin(tmp_path, 1)
    assert process.stdin is not None
    process.stdin.close()
    try:
        assert process.wait(HANG_GUARD) == 0
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


def test_a_malformed_line_ends_a_real_plugin_with_status_one(tmp_path: Path) -> None:
    process = run_plugin(tmp_path, 1)
    assert process.stdin is not None
    process.stdin.write(b"not json\n")
    process.stdin.flush()
    process.stdin.close()
    try:
        assert process.wait(HANG_GUARD) == 1
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


# -- review round 1: failure classes -------------------------------------------------------------


def test_a_result_with_no_wire_form_is_internal_error_after_the_provider_ran() -> None:
    class Sets(OrdinaryProvider):
        def run(self, job: Job, loud: bool = False) -> Done:
            self.ran.append(job)  # the effect precedes the encode failure
            return {1, 2}  # type: ignore[return-value]

    provider = Sets()
    sent = exchange(make_server(provider), call(2, "run", {"job": JOB}))
    assert sent[1]["error"]["code"] == INTERNAL_ERROR
    assert provider.ran == [Job("build", Path("/srv/build"), "o")]


def test_a_failing_subscriber_is_a_typed_error_and_the_plugin_keeps_serving() -> None:
    def boom(event: str, context: dict[str, Any]) -> None:
        raise RuntimeError("subscriber failed")

    server = PluginServer(
        plugin_id="s", plugin_version="1", manifest=b"{}", subscriptions={"sub": boom}
    )
    deliver = request(
        2, "lifecycle/deliver", {"subscription_id": "sub", "event": "e", "context": {}}
    )
    channel = ScriptedChannel([initialize(), deliver, request(3, "ping", {"n": 1})])
    assert server.serve(channel, read_ahead=False) == 0
    assert channel.sent[1]["error"]["code"] == PORT_ERROR
    assert channel.sent[1]["error"]["data"] == {"kind": "RuntimeError"}
    assert channel.sent[2]["result"] == {"n": 1}


def test_a_failing_header_options_is_a_typed_error_and_the_plugin_keeps_serving() -> None:
    class Bad(Counter):
        def header_options(self, options: Mapping[str, Any]) -> Mapping[str, Any]:
            raise KeyError("namespaces")

    server = PluginServer(
        plugin_id="r", plugin_version="1", manifest=b"{}", readers={"count": Bad(1)}
    )
    header = request(2, "reader/header-options", {"reader": "count", "options": {}})
    channel = ScriptedChannel([initialize(), header, request(3, "ping", {})])
    assert server.serve(channel, read_ahead=False) == 0
    assert channel.sent[1]["error"]["code"] == PORT_ERROR
    assert channel.sent[1]["error"]["data"] == {"kind": "KeyError"}
    assert channel.sent[2]["result"] == {}


def test_a_reader_item_with_a_lone_surrogate_is_internal_error_not_a_typed_error() -> None:
    class Latin(Counter):
        def read(self, request: Any) -> Any:
            return iter([{"name": os.fsdecode(b"caf\xe9")}])

    server = PluginServer(
        plugin_id="r", plugin_version="1", manifest=b"{}", readers={"count": Latin(1)}
    )
    channel = ScriptedChannel([initialize(), read_call(2)])
    server.serve(channel, read_ahead=False)
    assert channel.sent[-1]["error"]["code"] == INTERNAL_ERROR


@pytest.mark.parametrize(
    "keywords",
    [
        {"type": ["object", "null"]},
        {"type": "thing"},
        {"required": "owner"},
        {"required": [1]},
        {"minLength": True},
        {"minLength": -1},
        {"properties": []},
        {"if": {"type": ["string"]}},
    ],
)
def test_a_refinement_with_a_malformed_keyword_value_is_refused_up_front(
    keywords: dict[str, Any],
) -> None:
    odd = PortSpec(
        capability="test.jobs",
        api_version=1,
        protocol=JobPort,
        bindings={SpecT: Job, ResultT: Done},
        attributes=Traits,
        errors=(),
        refinements={"Job": keywords},
    )
    with pytest.raises(TypeError, match="type must be one of|required|minLength|properties"):
        ServedPort(odd, OrdinaryProvider())


def test_const_keeps_booleans_distinct_from_numbers() -> None:
    from beadhive_plugin_sdk.ports import refine

    refine(1, {"const": 1}, "x", "D")
    refine(True, {"const": True}, "x", "D")
    for value, const in ((True, 1), (1, True), (0, False)):
        with pytest.raises(WireValueError):
            refine(value, {"const": const}, "x", "D")
    refine([1, {"a": True}], {"const": [1, {"a": True}]}, "x", "D")
    with pytest.raises(WireValueError):  # distinct at depth too
        refine([True], {"const": [1]}, "x", "D")
    with pytest.raises(WireValueError):
        refine({"a": 1}, {"const": {"a": True}}, "x", "D")


def test_integer_refuses_a_float_even_when_whole() -> None:
    from beadhive_plugin_sdk.ports import refine

    refine(1, {"type": "integer"}, "x", "D")
    with pytest.raises(WireValueError):
        refine(1.0, {"type": "integer"}, "x", "D")


CHILD = "import sys; sys.stdout.write(str(len(sys.stdin.buffer.read())))"

FENCE_PLUGIN = textwrap.dedent(
    """
    import subprocess, sys
    from beadhive_plugin_sdk import PluginServer, serve_stdio
    CHILD = {CHILD!r}

    class Reader:
        name = "count"; version = "1"; categories = ("change",)
        def read(self, request):
            # a child that reads stdin must see nothing of the protocol stream
            seen = subprocess.run(
                [sys.executable, "-c", CHILD],
                capture_output=True,
            ).stdout.decode()
            return iter([{"child_stdin_bytes": seen}])

    server = PluginServer(plugin_id="p", plugin_version="1.0.0", manifest=b"{}",
                          readers={"count": Reader()})
    sys.exit(serve_stdio(server))
    """
)


def test_a_child_of_the_provider_cannot_read_the_protocol_stream(tmp_path: Path) -> None:
    from beadhive_plugin_sdk.wire import StdioChannel

    script = tmp_path / "fence_plugin.py"
    script.write_text(FENCE_PLUGIN.replace("{CHILD!r}", repr(CHILD)), encoding="utf-8")
    src = Path(__file__).resolve().parents[1] / "src"
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(src)}
    process = subprocess.Popen(
        [sys.executable, str(script)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert process.stdin is not None and process.stdout is not None
    try:
        channel = StdioChannel(process.stdout, process.stdin)
        channel.send(initialize())
        channel.send(read_call(2))
        channel.send(request(3, "ping", {"after": 1}))  # sent while the child runs
        replies: list[dict[str, Any]] = []
        items: list[Any] = []
        while len(replies) < 3:
            message = channel.recv()
            assert message is not None
            if message.get("method") == "reader/items":
                items.extend(message["params"]["items"])
            else:
                replies.append(message)
        assert items == [{"child_stdin_bytes": "0"}]
        assert replies[2]["result"] == {"after": 1}  # the ping was not eaten by the child
        channel.send(request(4, "shutdown"))
        assert channel.recv() == {"jsonrpc": "2.0", "id": 4, "result": None}
        process.stdin.close()
        assert process.wait(HANG_GUARD) == 0
    finally:
        if process.poll() is None:
            process.kill()  # the one process this test started
        process.wait()


def test_a_wire_error_raised_by_the_provider_is_a_typed_error_not_invalid_params() -> None:
    class Reaches(OrdinaryProvider):
        def run(self, job: Job, loud: bool = False) -> Done:
            self.ran.append(job)  # the effect precedes the failure
            raise WireValueError("a reverse request parameter has no wire form")

    provider = Reaches()
    sent = exchange(make_server(provider), call(2, "run", {"job": JOB}))
    assert sent[1]["error"]["code"] == PORT_ERROR
    assert sent[1]["error"]["data"] == {"kind": "WireValueError"}
    assert len(provider.ran) == 1


def test_a_typed_error_whose_fields_have_no_wire_form_is_internal_error() -> None:
    class Unwired(OrdinaryProvider):
        def fail(self, job: Job) -> Done:
            raise JobFailed(Path(os.fsdecode(b"/x/\xe9")), 3, "m")  # non-UTF-8 is fine as a path

    class Odd(OrdinaryProvider):
        def fail(self, job: Job) -> Done:
            error = JobFailed(Path("/x"), 3, "m")
            error.code = {1, 2}  # type: ignore[assignment]
            raise error

    sent = exchange(make_server(Odd()), call(2, "fail", {"job": JOB}))
    assert sent[1]["error"]["code"] == INTERNAL_ERROR
    assert "data" not in sent[1]["error"]
    # a path that is not valid UTF-8 still travels, in its escaped form
    sent = exchange(make_server(Unwired()), call(2, "fail", {"job": JOB}))
    assert sent[1]["error"]["code"] == PORT_ERROR
    assert sent[1]["error"]["data"]["fields"]["path"] == {"bytes": "L3gv6Q=="}


def test_an_error_whose_field_access_raises_anything_is_internal_error() -> None:
    class Hostile(OrdinaryProvider):
        def fail(self, job: Job) -> Done:
            class Nasty(JobFailed):
                def __getattribute__(self, name: str) -> Any:
                    if name == "code":
                        raise RuntimeError("no")
                    return super().__getattribute__(name)

            raise Nasty(Path("/x"), 3, "m")

    sent = exchange(make_server(Hostile()), call(2, "fail", {"job": JOB}))
    assert sent[1]["error"]["code"] == INTERNAL_ERROR
