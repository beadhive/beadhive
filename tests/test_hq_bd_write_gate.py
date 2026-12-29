"""Who may write the HQ store through ``bh hq bd`` (bh-mmmplz): this frame's own eligibility,
with no host lease, decided by the real predicates over a planted control plane."""

from __future__ import annotations

import errno
import socket
import ssl
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pymysql
import pytest
from typer.testing import CliRunner

from beadhive import (
    frame_eligibility,
    guard,
    host,
    hosts,
    hq_admission,
    hq_authority_enforce,
    hq_control_plane,
    hq_port,
    hq_sql_config,
    hq_sql_guard,
    hq_sql_transport,
    hq_tenure_cache,
    hq_trust_profile,
    hub,
)
from beadhive.cli import app
from beadhive.host_heartbeat_core import HeartbeatLease, VerifiedObservation
from beadhive.hq_service_adapter import HqServiceAdapter
from beadhive.hq_sql_config import (
    SqlConfigError,
    SqlConfigUnavailable,
    SqlFleetConfigRevisionStore,
)
from beadhive.hq_sql_runtime import SqlRuntimeUnavailable

RELEASE = {"id": "release", "digest": "sha256:" + "1" * 64}
CAPS = {
    "isolation": "kvm",
    "trust_zone": "self-hosted",
    "arch": "x86_64",
    "harnesses": ["codex"],
    "max_sessions": 2,
}

WRITES = (
    ["create", "x", "--parent", "hq-1"],
    ["update", "hq-1", "--claim"],
    ["close", "hq-1"],
    ["comments", "add", "hq-1", "t"],
    ["dep", "add", "hq-1", "hq-2"],
    ["delete", "hq-1"],
    ["dolt", "push"],
    ["delete", "sql", "show x", "--from-file=ids", "--force"],
    ["sql", "delete from issues"],
    ["doctor", "--fix"],
)
#: Allowed everywhere: reads, and filing a new top-level bead.
ALWAYS = (
    ["list"],
    ["show", "hq-1"],
    ["create", "x"],
    ["where"],
    ["stats"],
    ["dolt", "status"],
    ["dolt", "remote", "list"],
    ["config", "get", "issue_prefix"],
    ["sql", "select count(*) from issues"],
    ["--json", "sql", "--csv", "show tables"],
    ["epic", "status"],
    ["mol", "show", "hq-1"],
    ["human", "list"],
    ["memories"],
    ["kv", "list"],
    ["label", "list-all"],
    ["config", "validate"],
    ["versions", "hq-1"],
    ["doctor"],
)


def _frame():
    return hosts.HostManifest(
        host_id="host",
        frame_id="frame",
        state="active",
        release=RELEASE,
        capabilities=CAPS,
        instance_ref="vm",
        label="planted",
        os="linux",
        arch="x86_64",
        role="executor",
        identity={"kind": "none"},
    )


def _observation():
    lease = HeartbeatLease(
        frame_id="frame",
        holderIdentity="host",
        instance_ref="vm",
        key_id="key",
        epoch=9,
        audience="fleet",
        config_revision="config",
        seq=1,
        renewTime=datetime.now(UTC).isoformat(),
        release=RELEASE,
        state_seen="active",
        conformance={"profile": "profile", "status": "conformant", "checks": []},
        report_digest="sha256:" + "2" * 64,
    )
    return VerifiedObservation("fresh", True, True, 1.0, lease)


def _no_connection():
    """What a SQL config read raises when the TCP connect is refused."""
    refused = ConnectionRefusedError(errno.ECONNREFUSED, "planted: connection refused")
    refused.hq_unreachable = True
    error = SqlConfigUnavailable("planted: HQ is unreachable")
    error.__context__ = refused
    return error


class Plane:
    """One host's view of HQ. It has no lease read: asking for one fails the test."""

    config_backend = "git"
    session_liveness_reader = True

    def __init__(self, *, frame=None, unreachable=False, **desired):
        self.frame, self.unreachable = frame, unreachable
        self.desired = {
            "declared": True,
            "state": "active",
            "cordoned": False,
            "release": RELEASE,
            "caps": CAPS,
            "profile": "profile",
            "authority": {"holder_identity": "host", "instance_ref": "vm"},
            **desired,
        }

    def load_host_manifest(self, _host_id):
        if self.unreachable:
            raise _no_connection()
        if self.frame is None:
            raise FileNotFoundError("no manifest")
        return self.frame

    def verified_manifest_absence(self, _exc):
        return True

    def read_eligibility(self, _manifest, *, now=None, **asked):
        assert not asked, f"the HQ store has no lease row to read: {asked}"
        return "revision", self.desired, _observation()


class Unreadable(Plane):
    def read_eligibility(self, _manifest, **_):
        raise OSError("planted: an answer that cannot be read")


class Broken(Plane):
    def load_host_manifest(self, _host_id):
        raise AssertionError("planted: an unexpected error in the check")


#: host kind -> (planted plane, whether its writes go through)
HOSTS = {
    "eligible frame": (lambda: Plane(frame=_frame()), True),
    "plain host": (lambda: Plane(), True),
    "quarantined frame": (lambda: Plane(frame=_frame(), state="quarantined"), False),
    "retired frame": (lambda: Plane(frame=_frame(), state="retired"), False),
    "cordoned frame": (lambda: Plane(frame=_frame(), cordoned=True), False),
    "frame with a revoked incarnation": (
        lambda: Plane(frame=_frame(), authority={"holder_identity": "other"}),
        False,
    ),
    "unreachable HQ service": (lambda: Plane(unreachable=True), False),
    "frame, authority unreadable": (lambda: Unreadable(frame=_frame()), False),
    "unexpected error": (lambda: Broken(), False),
}


@pytest.fixture
def spawned(tmp_path, monkeypatch):
    store = tmp_path / "hq"
    (store / ".beads").mkdir(parents=True)
    monkeypatch.setenv("BH_HQ", str(store))
    monkeypatch.setenv("BH_DEV", "dev/a")
    monkeypatch.setattr(host, "host_id", lambda: "host")
    seen: list[list[str]] = []
    monkeypatch.setattr(hub, "bounded_bd", lambda _s, args, **_: seen.append(list(args)))
    return seen


def _plant(monkeypatch, kind):
    plane = HOSTS[kind][0]()
    monkeypatch.setattr(hq_control_plane, "control_plane", lambda *a, **k: plane)


CAPABILITY = {
    "author": ["close", "hq-1"],
    "claim": ["update", "hq-1", "--claim"],
    "publish": ["dolt", "push"],
}
#: One line per capability for every host kind, and every line for one refused kind.
BY_KIND = [
    (kind, line)
    for kind in HOSTS
    for line in (
        [*ALWAYS, *WRITES]
        if kind == "quarantined frame"
        else (["list"], ["create", "x"], *CAPABILITY.values())
    )
]


@pytest.mark.parametrize(
    "kind, line", BY_KIND, ids=lambda v: v if isinstance(v, str) else " ".join(v)
)
def test_hq_writes_by_host_kind(spawned, monkeypatch, kind, line):
    _plant(monkeypatch, kind)
    allowed = line in ALWAYS or HOSTS[kind][1]

    result = CliRunner().invoke(app, ["hq", "bd", *line])

    assert result.exit_code == (0 if allowed else 1), result.output
    assert spawned == ([line] if allowed else [])
    if not allowed:
        assert "refused:" in result.output


@pytest.mark.parametrize("kind", HOSTS)
def test_hq_intake_is_not_gated(spawned, monkeypatch, kind):
    _plant(monkeypatch, kind)

    assert CliRunner().invoke(app, ["hq", "intake"]).exit_code == 0
    assert spawned[0][0] == "list"


@pytest.mark.parametrize(
    "line, capability",
    [
        (["close", "hq-1"], "author"),
        (["update", "hq-1", "--claim"], "claim"),
        (["dolt", "push"], "publish"),
    ],
)
def test_a_write_asks_the_capability_bh_bd_would(spawned, monkeypatch, line, capability):
    asked: list[str] = []
    monkeypatch.setattr(
        frame_eligibility, "require_eligible", lambda *_a, **kw: asked.append(kw["capability"])
    )

    assert guard.hq_write_refusal(line) == ""
    assert asked == [capability]


def test_a_refusal_says_what_still_works(spawned, monkeypatch):
    _plant(monkeypatch, "unreachable HQ service")

    assert "new top-level bead still work" in guard.hq_write_refusal(["close", "hq-1"])


def test_no_lease_is_asked_for(spawned, monkeypatch):
    def lease(*_a, **_k):
        raise AssertionError("the HQ store has no lease")

    _plant(monkeypatch, "eligible frame")
    monkeypatch.setattr(frame_eligibility, "authoritative_primary", lease)
    monkeypatch.setattr(guard, "primary_state", lease)

    assert guard.hq_write_refusal(["close", "hq-1"]) == ""


def test_a_git_hq_with_no_frame_manifest_takes_writes(spawned):
    """The real control plane over the planted HQ directory."""
    assert guard.hq_write_refusal(["close", "hq-1"]) == ""


def test_a_host_with_no_identity_takes_writes_on_a_git_hq(spawned, monkeypatch):
    def missing():
        raise FileNotFoundError("host.yaml not minted")

    monkeypatch.setattr(host, "host_id", missing)

    assert guard.hq_write_refusal(["close", "hq-1"]) == ""


# ---- the trust profiles -----------------------------------------------------------------

#: profile setting -> (learned ``hq.trust_profile``, learned fleet authority default,
#: whether author and claim go on while HQ cannot be reached)
PROFILES = {
    "open": ("open", "signed", True),
    "trusted": ("trusted", "signed", True),
    "verified": ("verified", "signed", False),
    "attested": ("attested", "signed", False),
    "not set": (None, "signed", False),
    "trusted authority, no profile": (None, "trusted", False),
}
SITUATIONS = {
    "good standing": lambda: Plane(frame=_frame()),
    "refused standing": lambda: Plane(frame=_frame(), state="quarantined"),
    "unreachable": lambda: Plane(unreachable=True),
    "unexpected error": lambda: Broken(),
}


def _profile(monkeypatch, setting):
    learned, authority, _ = PROFILES[setting]
    monkeypatch.setattr(hq_trust_profile, "learned", lambda: learned)
    monkeypatch.setattr(hq_authority_enforce, "fleet_default", lambda: authority)
    # ``attested`` counts fresh beats before it grants: this frame has them.
    monkeypatch.setattr(hq_admission, "attested_beats", lambda _observation: 99)


@pytest.mark.parametrize("capability", CAPABILITY)
@pytest.mark.parametrize("situation", SITUATIONS)
@pytest.mark.parametrize("setting", PROFILES)
def test_the_gate_follows_the_trust_profile(
    spawned, monkeypatch, capsys, setting, situation, capability
):
    plane = SITUATIONS[situation]()
    monkeypatch.setattr(hq_control_plane, "control_plane", lambda *a, **k: plane)
    _profile(monkeypatch, setting)
    goes_on = PROFILES[setting][2] and capability != "publish"
    allowed = situation == "good standing" or (situation == "unreachable" and goes_on)

    refusal = guard.hq_write_refusal(CAPABILITY[capability])

    assert (refusal == "") is allowed, refusal
    assert ("HQ is unreachable: writing" in capsys.readouterr().err) is (
        situation == "unreachable" and allowed
    )
    if not allowed:
        assert "new top-level bead still work" in refusal


@pytest.mark.parametrize("name", ["not_cordoned", "admitted_active"])
def test_a_cached_refusal_of_this_frame_beats_the_outage_rule(spawned, monkeypatch, name):
    held = SimpleNamespace(host_id="host", capabilities={"author": ((name, False),)})
    monkeypatch.setattr(hq_tenure_cache, "_current", lambda *_: SimpleNamespace(hives={"bh": held}))
    _plant(monkeypatch, "unreachable HQ service")
    _profile(monkeypatch, "trusted")

    assert name in guard.hq_write_refusal(["close", "hq-1"])


def _api_error(respond):
    """What the api control plane raises when hq-service answers as `respond` does."""
    client = httpx.Client(transport=httpx.MockTransport(respond), base_url="https://hq.invalid")
    plane = hq_control_plane.ApiControlPlane(HqServiceAdapter(client))
    try:
        plane.load_host_manifest("host")
    except Exception as exc:  # noqa: BLE001 - the error is the subject
        return exc
    raise AssertionError("no error")


def _fails(error):
    def respond(_request):
        raise error("planted")

    return respond


class LoginRefused(Plane):
    """The HQ login is refused, as a frame that lost its credential sees it."""

    def load_host_manifest(self, _host_id):
        error = SqlConfigUnavailable("planted: verified HQ config connection unavailable")
        error.__context__ = _mysql(1045, "Access denied for user")
        raise error


@pytest.mark.parametrize("capability", CAPABILITY)
@pytest.mark.parametrize("setting", ["open", "trusted"])
@pytest.mark.parametrize(
    "plane",
    [lambda: LoginRefused(), lambda: Unreadable(frame=_frame())],
    ids=["refused login", "unreadable authority"],
)
def test_a_read_that_is_no_outage_refuses_under_the_lenient_profiles(
    spawned, monkeypatch, plane, setting, capability
):
    planted = plane()
    monkeypatch.setattr(hq_control_plane, "control_plane", lambda *a, **k: planted)
    _profile(monkeypatch, setting)

    assert "refused:" in guard.hq_write_refusal(CAPABILITY[capability])


def test_another_hosts_cached_refusal_is_not_this_frames(spawned, monkeypatch):
    held = SimpleNamespace(host_id="other", capabilities={"author": (("not_cordoned", False),)})
    monkeypatch.setattr(hq_tenure_cache, "_current", lambda *_: SimpleNamespace(hives={"bh": held}))
    _plant(monkeypatch, "unreachable HQ service")
    _profile(monkeypatch, "trusted")

    assert guard.hq_write_refusal(["close", "hq-1"]) == ""


@pytest.mark.parametrize("name", ["authority_available", "local_only_owner"])
def test_a_cached_predicate_that_is_not_about_the_frame_is_no_refusal(spawned, monkeypatch, name):
    held = SimpleNamespace(host_id="host", capabilities={"author": ((name, False),)})
    monkeypatch.setattr(hq_tenure_cache, "_current", lambda *_: SimpleNamespace(hives={"bh": held}))
    _plant(monkeypatch, "unreachable HQ service")
    _profile(monkeypatch, "trusted")

    assert guard.hq_write_refusal(["close", "hq-1"]) == ""


# ---- what counts as unreachable ---------------------------------------------------------

#: name -> (the exception a socket or ssl call raises, whether HQ was never reached)
TCP = {
    "refused": (ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"), True),
    "timeout": (TimeoutError("timed out"), True),
    "no route": (OSError(errno.EHOSTUNREACH, "No route to host"), True),
    "network down": (OSError(errno.ENETUNREACH, "Network is unreachable"), True),
    "permission denied": (PermissionError(errno.EACCES, "Permission denied"), False),
    "reset": (ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"), False),
}
#: What the driver raises once the server has answered (or the handshake failed).
AFTER_CONNECT = {
    "access denied 1045": lambda: _mysql(1045, "Access denied for user"),
    "access denied 1044": lambda: _mysql(1044, "Access denied to database"),
    "unknown database": lambda: _mysql(1049, "Unknown database 'hq'"),
    "lost connection": lambda: pymysql.err.OperationalError(2013, "Lost connection"),
    "certificate": lambda: ssl.SSLCertVerificationError("certificate verify failed"),
    "handshake timeout": lambda: TimeoutError("The handshake operation timed out"),
    "read timeout": lambda: TimeoutError("timed out"),
}


def _mysql(code, message):
    """The driver's own exception for a server error packet."""
    packet = b"\xff" + code.to_bytes(2, "little") + b"#28000" + message.encode()
    try:
        pymysql.err.raise_mysql_exception(packet)
    except pymysql.err.Error as exc:
        return exc


class _Broker:
    def get(self, _reference, *, deadline):
        return "planted-dummy"


def _sql_read_error(port, *, host="127.0.0.1", read_timeout=5):
    """What a committed-config read raises through the real transport and driver."""
    binding = {
        "host": host,
        "port": port,
        "database": "hq",
        "user": "planted",
        "tls_mode": "disabled",
        "credential": {"config_path": "/planted", "profile": "p", "key": "k"},
        "connect_timeout": 5,
        "read_timeout": read_timeout,
        "write_timeout": 5,
        "operation_timeout": 10,
    }
    store = SqlFleetConfigRevisionStore(
        {"reader": binding}, broker=_Broker(), sleep=lambda _s: None
    )
    try:
        store.load_snapshot()
    except SqlConfigUnavailable as exc:
        return exc
    raise AssertionError("no error")


def _listener():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    return server


def _connect_raises(monkeypatch, error):
    class Failing(socket.socket):
        def connect(self, _address):
            raise error

    monkeypatch.setattr(hq_sql_transport.socket, "socket", Failing)


@pytest.fixture
def real_sql(monkeypatch):
    monkeypatch.setattr(hq_sql_guard, "guard_sql_open", lambda *_: None)


def test_a_refused_port_is_unreachable(real_sql):
    server = _listener()
    port = server.getsockname()[1]
    server.close()

    assert frame_eligibility.hq_unreachable(_sql_read_error(port)) is True


@pytest.mark.parametrize("name", TCP)
def test_what_a_sql_connect_error_counts_as(real_sql, monkeypatch, name):
    error, unreachable = TCP[name]
    _connect_raises(monkeypatch, error)

    assert frame_eligibility.hq_unreachable(_sql_read_error(3306)) is unreachable


@pytest.mark.parametrize("name", AFTER_CONNECT)
def test_an_error_after_the_sql_connect_is_a_refusal(real_sql, monkeypatch, name):
    def answer(_self, *_a, **_k):
        raise AFTER_CONNECT[name]()

    # The greeting is read; the failure is in the login that follows it.
    monkeypatch.setattr(
        pymysql.connections.Connection, "_get_server_information", lambda _self: None
    )
    monkeypatch.setattr(pymysql.connections.Connection, "_request_authentication", answer)
    with _listener() as server:
        error = _sql_read_error(server.getsockname()[1])

    assert frame_eligibility.hq_unreachable(error) is False


def test_an_unresolved_name_is_unreachable(real_sql):
    # ``.invalid`` never resolves (RFC 2606); the resolver is a real subprocess.
    error = _sql_read_error(3306, host="hq.invalid")

    assert frame_eligibility.hq_unreachable(error) is True


def _lookup_out_of_time(monkeypatch):
    def out_of_time(*_a, **_k):
        raise TimeoutError()

    monkeypatch.setattr(hq_sql_transport, "_capture_limited", out_of_time)
    return _sql_read_error(3306, host="hq.invalid")


def _no_greeting(monkeypatch):
    """A server whose kernel takes the connection and which then never speaks."""
    monkeypatch.setattr(hq_sql_config, "CONFIG_READ_ATTEMPTS", 1)
    with _listener() as server:
        return _sql_read_error(server.getsockname()[1], read_timeout=1)


@pytest.mark.parametrize("failure", [_lookup_out_of_time, _no_greeting])
@pytest.mark.parametrize("setting", PROFILES)
def test_a_timeout_before_any_server_spoke_follows_the_outage_rule(
    spawned, real_sql, monkeypatch, capsys, setting, failure
):
    error = failure(monkeypatch)

    class TimedOut(Plane):
        def load_host_manifest(self, _host_id):
            raise error

    monkeypatch.setattr(hq_control_plane, "control_plane", lambda *a, **k: TimedOut())
    _profile(monkeypatch, setting)

    for capability, line in CAPABILITY.items():
        refusal = guard.hq_write_refusal(line)
        goes_on = PROFILES[setting][2] and capability != "publish"
        assert (refusal == "") is goes_on, (capability, refusal)
        assert ("HQ is unreachable: writing" in capsys.readouterr().err) is goes_on


def test_a_failed_credential_is_a_refusal(real_sql, monkeypatch):
    def fail(_self, _reference, *, deadline):
        try:
            raise TimeoutError()
        except TimeoutError:
            raise hq_sql_transport.SqlTransportError("fnox credential unavailable") from None

    monkeypatch.setattr(_Broker, "get", fail)

    assert frame_eligibility.hq_unreachable(_sql_read_error(3306)) is False


def _api_error(url="http://127.0.0.1:9", **client):
    """What the api control plane raises for a real HTTP client against `url`."""
    with httpx.Client(base_url=url, trust_env=False, **client) as http:
        plane = hq_control_plane.ApiControlPlane(HqServiceAdapter(http))
        try:
            plane.load_host_manifest("host")
        except Exception as exc:  # noqa: BLE001 - the error is the subject
            return exc
    raise AssertionError("no error")


def test_a_refused_api_port_is_unreachable():
    server = _listener()
    port = server.getsockname()[1]
    server.close()

    assert frame_eligibility.hq_unreachable(_api_error(f"http://127.0.0.1:{port}")) is True


@pytest.mark.parametrize(
    "error, unreachable",
    [
        (TimeoutError("timed out"), True),
        (socket.gaierror(socket.EAI_NONAME, "Name or service not known"), True),
        (OSError(errno.EHOSTUNREACH, "No route to host"), True),
        (PermissionError(errno.EACCES, "Permission denied"), False),
    ],
    ids=["timeout", "name", "no-route", "permission"],
)
def test_what_an_api_connect_error_counts_as(monkeypatch, error, unreachable):
    def fail(*_a, **_k):
        raise error

    monkeypatch.setattr(socket, "create_connection", fail)

    assert frame_eligibility.hq_unreachable(_api_error()) is unreachable


@pytest.mark.parametrize(
    "error",
    [
        ssl.SSLCertVerificationError("certificate verify failed"),
        ssl.SSLError("tlsv1 alert unknown ca"),
        TimeoutError("_ssl.c:999: The handshake operation timed out"),
    ],
    ids=["certificate", "alert", "handshake-timeout"],
)
def test_an_api_tls_failure_is_a_refusal(monkeypatch, error):
    def fail(*_a, **_k):
        raise error

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", fail)
    with _listener() as server:
        answer = _api_error(f"https://127.0.0.1:{server.getsockname()[1]}")

    assert frame_eligibility.hq_unreachable(answer) is False


def _answers(response):
    return httpx.MockTransport(lambda _request: response)


def _raises(error):
    def respond(_request):
        raise error("planted")

    return httpx.MockTransport(respond)


@pytest.mark.parametrize(
    "transport",
    [
        _raises(httpx.ReadTimeout),
        _raises(httpx.ReadError),
        _raises(httpx.PoolTimeout),
        _answers(httpx.Response(403, json={"error": "denied"})),
        _answers(httpx.Response(401, json={})),
        _answers(httpx.Response(502, json={})),
        _answers(httpx.Response(503, json={})),
        _answers(httpx.Response(504, json={})),
        _answers(httpx.Response(200, text="not json")),
        _answers(httpx.Response(200, json={})),
    ],
    ids=[
        "read-timeout",
        "connection-lost",
        "pool-timeout",
        "403",
        "401",
        "502",
        "503",
        "504",
        "not-json",
        "malformed",
    ],
)
def test_an_api_answer_or_a_lost_reply_is_a_refusal(transport):
    error = _api_error("https://hq.invalid", transport=transport)

    assert frame_eligibility.hq_unreachable(error) is False


@pytest.mark.parametrize(
    "error",
    [
        SqlConfigUnavailable("x"),
        SqlRuntimeUnavailable("x"),
        SqlConfigError("x"),
        hq_port.HqDeadline("x"),
        hq_port.HqRefused("revoked", "x"),
        OSError("x"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_an_error_with_no_proven_cause_is_a_refusal(error):
    assert frame_eligibility.hq_unreachable(error) is False


def test_a_refusal_in_the_chain_beats_a_refused_connect():
    refusal = hq_port.HqRefused("revoked", "x")
    refusal.__context__ = _no_connection()

    assert frame_eligibility.hq_unreachable(refusal) is False
