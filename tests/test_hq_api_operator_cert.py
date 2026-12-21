"""The opt-in operator client-cert pair on ``hq.route: api`` (bh-vu6vpc).

``hq.api.operator_cert`` / ``operator_key`` are presented on the Gateway's operator-bound routes
only; every other call keeps ``client_cert`` / ``client_key``, and with the pair unset nothing
changes. The Gateway is faked at the transport: ``adapter_from_config(transport_for=...)`` hands
each client's ``(cert, key)`` to :class:`Gateway`, which binds a kind to each certificate (as
``hq-authn.json`` does), records the pair every request presented and refuses an operator route
to any other kind with the bare 403 the real Gateway answers.

Every certificate and key here is a planted dummy file (``PLANTED-DUMMY``), never parsed: the
fake transports replace TLS, and the one TLS-context test replaces ``ssl`` too. Nothing here
reads a real credential, and no output may carry a planted file's contents.
"""

from __future__ import annotations

import ssl
import time
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError
from tests.harness.fake_hq_service import FakeHqService

from beadhive import hq_authority_enforce, hq_control_plane
from beadhive.hq_port import HqGatewayForbidden, HqUnavailable
from beadhive.hq_service_adapter import (
    OPERATOR_CERT_SET_HINT,
    OPERATOR_CERT_UNSET_HINT,
    PREFIX,
    adapter_from_config,
    operator_route,
)
from beadhive.modules.config.contracts import HqApiConfig

FRAME = "frame-b"
HOST = "host-b"
PLANTED = "PLANTED-DUMMY"
NOT_BOUND = "principal is not bound to this route"
PRINCIPAL = "frame_" + "1" * 20


def _deadline() -> float:
    return time.monotonic() + 30


@pytest.fixture
def pem(tmp_path) -> dict[str, str]:
    """Planted dummy cert/key files: readable, absolute, and not PEM at all."""
    paths = {}
    for name in ("worker.crt", "worker.key", "operator.crt", "operator.key"):
        path = tmp_path / name
        path.write_text(f"{PLANTED} {name}: not a certificate or key\n")
        path.chmod(0o600)
        paths[name] = str(path)
    return paths


@pytest.fixture
def signing_key(tmp_path):
    """A throwaway Ed25519 operator signing key generated for the test."""
    private = Ed25519PrivateKey.generate()
    path = tmp_path / "operator-signing"
    path.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
    )
    path.chmod(0o600)
    public = (
        private.public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )
    return str(path), public


@pytest.fixture
def fake(signing_key):
    service = FakeHqService(clock=lambda: 1793000000.0)
    service.operator_key = signing_key[1]
    return service


#: The Gateway's hq route table (beadhive-gateway ``internal/gateway/hq_plane.go`` ``hqRoutes``)
#: with the principal kind each route is bound to: ``operator`` for every ``lifecycle:operator``
#: route and ``lifecycle:provision`` (``hqScopeKinds``), ``None`` where any bound kind with the
#: scope may call. Written out here, not derived from the adapter, so it pins the adapter's
#: classification.
GATEWAY_ROUTES = [
    ("GET", "/authority", None),
    ("PUT", "/heartbeats/req-1", None),
    ("POST", "/registrations", None),
    ("POST", "/hive-leases/bh", None),
    ("POST", f"/sessions/{PRINCIPAL}/3/renew", None),
    ("POST", f"/sessions/{PRINCIPAL}/3/evidence", None),
    ("POST", "/incarnations", "operator"),
    ("PUT", f"/manifests/{HOST}", "host"),
    ("DELETE", f"/manifests/{HOST}", "host"),
    ("POST", f"/admissions/{FRAME}", "frame"),
    ("GET", "/config", None),
    ("GET", "/history", None),
    ("GET", f"/eligibility/{FRAME}", None),
    ("GET", "/hive-leases", None),
    ("GET", "/release-catalog/beadhive", None),
    ("POST", "/release-catalog/beadhive/import/plan", "operator"),
    ("POST", "/release-catalog/beadhive/import/apply", "operator"),
    ("POST", "/release-catalog/beadhive/revoke/plan", "operator"),
    ("POST", "/release-catalog/beadhive/revoke/apply", "operator"),
    ("POST", "/authority/rebind/plan", "operator"),
    ("POST", "/authority/rebind/apply", "operator"),
    ("POST", f"/authority/release-policy/{FRAME}/plan", "operator"),
    ("POST", f"/authority/release-policy/{FRAME}/apply", "operator"),
    ("POST", f"/manifests/{HOST}/publish/plan", "operator"),
    ("POST", f"/manifests/{HOST}/publish/apply", "operator"),
]


@pytest.mark.parametrize(("method", "path", "kind"), GATEWAY_ROUTES)
def test_operator_routes_are_exactly_the_gateways_operator_bound_routes(method, path, kind):
    assert operator_route(method, path) is (kind == "operator")


class Gateway:
    """The Gateway's mTLS binding at the transport. ``kinds`` maps a certificate path to the
    kind its binding names; ``presented`` is ``(cert, method, path)`` per request; ``built`` is
    every ``(cert, key)`` a client was built for."""

    def __init__(self, fake: FakeHqService, kinds: dict[str, str]) -> None:
        self.fake, self.kinds = fake, kinds
        self.presented: list[tuple[str, str, str]] = []
        self.built: list[tuple[str, str]] = []

    def transport_for(self, cert: str, key: str) -> httpx.BaseTransport:
        self.built.append((cert, key))

        def handle(request: httpx.Request) -> httpx.Response:
            path = request.url.path.removeprefix(PREFIX)
            self.presented.append((cert, request.method, path))
            kind = self.kinds[cert]
            if operator_route(request.method, path) and kind != "operator":
                return httpx.Response(403, json={"error": NOT_BOUND})
            self.fake.caller = {"kind": kind, "frame_id": FRAME, "host_id": HOST}
            return self.fake.handle(request)

        return httpx.MockTransport(handle)

    def certs(self, path: str) -> list[str]:
        return [cert for cert, _method, seen in self.presented if seen == path]


def _host(pem, *, operator: bool = True, **extra) -> dict[str, Any]:
    api: dict[str, Any] = {
        "url": "https://hq.example.invalid:8443",
        "client_cert": pem["worker.crt"],
        "client_key": pem["worker.key"],
    }
    if operator:
        api.update(operator_cert=pem["operator.crt"], operator_key=pem["operator.key"])
    api.update(extra)
    return {"hq": {"route": "api", "api": api}, "host": {"frame_id": FRAME}}


def _gateway(fake, pem) -> Gateway:
    return Gateway(fake, {pem["worker.crt"]: "frame", pem["operator.crt"]: "operator"})


def _adapter(host, gateway):
    return adapter_from_config(
        host,
        verifier=lambda _method, payload: payload,
        transport_for=gateway.transport_for,
        signing_key="",
    )


def _plane(adapter):
    return hq_control_plane.ApiControlPlane(adapter)


def _signed(monkeypatch):
    monkeypatch.setattr(hq_authority_enforce, "enforced", lambda: True)


def _register(adapter, fake):
    route = (PRINCIPAL, FRAME, "holder", "instance", 3, "SHA256:x")
    return adapter.register_incarnation(
        route, expected_revision=fake.head, frame_address="", deadline=_deadline()
    )


# -- operator pair set: operator mutations present it ------------------------------------------


def test_a_rebind_presents_the_operator_cert(fake, pem, signing_key, monkeypatch):
    _signed(monkeypatch)
    gateway = _gateway(fake, pem)
    plane = _plane(_adapter(_host(pem), gateway))
    assert plane.renew(expected=fake.head, operator_key=signing_key[0]) == fake.head
    assert gateway.certs("/authority/rebind/plan") == [pem["operator.crt"]]
    assert gateway.certs("/authority/rebind/apply") == [pem["operator.crt"]]
    assert (pem["operator.crt"], pem["operator.key"]) in gateway.built


def test_a_release_policy_apply_presents_the_operator_cert(fake, pem, signing_key, monkeypatch):
    _signed(monkeypatch)
    fake.operator_record = {
        "revision": 2,
        "state": {"frames": {FRAME: {"active": {"desired": {}}, "candidate": None}}},
        "hive_policies": {},
    }
    gateway = _gateway(fake, pem)
    adapter = _adapter(_host(pem), gateway)
    from beadhive import hq_api_operator

    adapter.release_policy(
        FRAME,
        {"spec": ">=0.29"},
        signer=hq_api_operator.signer(signing_key[0]),
        expected_revision=fake.head,
        deadline=_deadline(),
    )
    assert gateway.certs(f"/authority/release-policy/{FRAME}/plan") == [pem["operator.crt"]]
    assert gateway.certs(f"/authority/release-policy/{FRAME}/apply") == [pem["operator.crt"]]


def test_registering_an_incarnation_presents_the_operator_cert(fake, pem):
    gateway = _gateway(fake, pem)
    assert _register(_adapter(_host(pem), gateway), fake) == fake.head
    assert gateway.certs("/incarnations") == [pem["operator.crt"]]
    assert (PRINCIPAL, 3) in fake.incarnations


# -- operator pair set: worker operations keep the worker cert ---------------------------------


def test_worker_calls_keep_the_worker_cert_and_never_build_the_operator_client(fake, pem):
    fake.reads["/authority"] = {"head": fake.head}
    gateway = Gateway(fake, {pem["worker.crt"]: "host", pem["operator.crt"]: "operator"})
    adapter = _adapter(_host(pem), gateway)
    adapter.read_authority(deadline=_deadline())
    adapter.publish_manifest({"host_id": HOST}, expected_revision=fake.head, deadline=_deadline())
    adapter.withdraw_manifest(HOST, expected_revision=fake.head, deadline=_deadline())
    assert {cert for cert, _m, _p in gateway.presented} == {pem["worker.crt"]}
    assert gateway.built == [(pem["worker.crt"], pem["worker.key"])]


def test_one_host_does_both_halves_of_a_join_with_its_two_certs(fake, pem):
    fake.reads["/authority"] = {"head": fake.head}
    gateway = _gateway(fake, pem)
    adapter = _adapter(_host(pem), gateway)
    _register(adapter, fake)
    adapter.read_authority(deadline=_deadline())
    _register(adapter, fake)  # the operator client is built once and kept
    assert gateway.certs("/incarnations") == [pem["operator.crt"]] * 2
    assert gateway.certs("/authority") == [pem["worker.crt"]]
    assert gateway.built.count((pem["operator.crt"], pem["operator.key"])) == 1


# -- operator pair unset: behaviour unchanged --------------------------------------------------


def test_unset_pair_sends_operator_calls_on_the_worker_cert(fake, pem, signing_key, monkeypatch):
    _signed(monkeypatch)
    gateway = Gateway(fake, {pem["worker.crt"]: "operator"})  # a host bound as the operator
    plane = _plane(_adapter(_host(pem, operator=False), gateway))
    plane.renew(expected=fake.head, operator_key=signing_key[0])
    assert {cert for cert, _m, _p in gateway.presented} == {pem["worker.crt"]}
    assert gateway.built == [(pem["worker.crt"], pem["worker.key"])]
    assert plane.port._operator_factory is None


def test_unset_pair_keeps_the_gateways_refusal_and_names_the_setting(fake, pem):
    gateway = _gateway(fake, pem)
    with pytest.raises(HqGatewayForbidden) as refused:
        _register(_adapter(_host(pem, operator=False), gateway), fake)
    assert refused.value.reason == NOT_BOUND  # the join's wrong-seat test still matches
    assert OPERATOR_CERT_UNSET_HINT in str(refused.value)
    assert "hq.api.operator_cert" in str(refused.value)
    assert gateway.certs("/incarnations") == [pem["worker.crt"]]


def test_an_operator_cert_the_gateway_does_not_bind_says_so(fake, pem):
    gateway = Gateway(fake, {pem["worker.crt"]: "frame", pem["operator.crt"]: "host"})
    with pytest.raises(HqGatewayForbidden) as refused:
        _register(_adapter(_host(pem), gateway), fake)
    assert refused.value.reason == NOT_BOUND
    assert OPERATOR_CERT_SET_HINT in str(refused.value)


def test_a_worker_route_403_is_not_rewritten(fake, pem):
    fake.gateway_refusals[("GET", "/authority")] = NOT_BOUND
    gateway = _gateway(fake, pem)
    with pytest.raises(HqGatewayForbidden) as refused:
        _adapter(_host(pem), gateway).read_authority(deadline=_deadline())
    assert str(refused.value) == f"hq-service answered 403: {NOT_BOUND}"


# -- the real TLS path presents the operator pair -----------------------------------------------


def test_the_operator_tls_context_loads_the_operator_pair(pem, monkeypatch):
    """No transport injected: each client gets its own SSL context, and the operator one loads
    the operator pair. ``ssl`` is faked, so the planted files are never parsed."""
    contexts: list[list[tuple[str, str | None]]] = []

    class Context:
        def __init__(self) -> None:
            self.chains: list[tuple[str, str | None]] = []
            contexts.append(self.chains)

        def load_cert_chain(self, cert, key=None):
            self.chains.append((cert, key))

    clients: list[dict[str, Any]] = []

    class Client:
        def __init__(self, **kwargs: Any) -> None:
            clients.append(kwargs)

    monkeypatch.setattr(ssl, "create_default_context", lambda **_kw: Context())
    monkeypatch.setattr("beadhive.hq_service_adapter.httpx.Client", Client)
    adapter = adapter_from_config(_host(pem), verifier=lambda *_a: None, signing_key="")
    assert contexts == [[(pem["worker.crt"], pem["worker.key"])]]
    adapter._operator()
    assert contexts[1] == [(pem["operator.crt"], pem["operator.key"])]
    assert all("cert" not in kwargs for kwargs in clients)


# -- refusals of a bad operator pair: fixed text, nothing sent, worker calls unaffected ---------


def test_an_unreadable_operator_key_refuses_operator_calls_only(fake, pem, tmp_path):
    fake.reads["/authority"] = {"head": fake.head}
    gateway = _gateway(fake, pem)
    missing = str(tmp_path / "absent.key")
    adapter = _adapter(_host(pem, operator_key=missing), gateway)
    with pytest.raises(HqUnavailable) as refused:
        _register(adapter, fake)
    assert str(refused.value) == "hq.api.operator_key is not a readable file"
    assert gateway.certs("/incarnations") == []
    adapter.read_authority(deadline=_deadline())
    assert gateway.certs("/authority") == [pem["worker.crt"]]


def test_an_unloadable_operator_pair_names_only_the_error_class(pem, monkeypatch):
    def bad_chain(self, cert, key=None):
        raise ssl.SSLError(f"{PLANTED} would-be detail")

    monkeypatch.setattr(ssl.SSLContext, "load_cert_chain", bad_chain)
    adapter = adapter_from_config(
        _host(pem, client_cert="", client_key=""), verifier=lambda *_a: None, signing_key=""
    )
    with pytest.raises(HqUnavailable) as refused:
        adapter._operator()
    assert "(SSLError)" in str(refused.value)
    assert PLANTED not in str(refused.value) and pem["operator.key"] not in str(refused.value)
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_operator_pair_over_a_unix_socket_is_refused_before_sending(fake, pem, tmp_path):
    gateway = _gateway(fake, pem)
    host = _host(pem, url="", unix_socket=str(tmp_path / "hq.sock"))
    with pytest.raises(HqUnavailable, match="presents no client certificate"):
        _register(_adapter(host, gateway), fake)
    assert gateway.presented == []


def test_operator_refusals_never_carry_planted_contents(fake, pem, tmp_path, capsys):
    gateway = _gateway(fake, pem)
    for host in (
        _host(pem, operator_key=str(tmp_path / "absent.key")),
        _host(pem, url="", unix_socket=str(tmp_path / "hq.sock")),
        _host(pem, operator=False),
    ):
        with pytest.raises((HqUnavailable, HqGatewayForbidden)) as refused:
            _register(_adapter(host, gateway), fake)
        assert PLANTED not in str(refused.value)
        assert pem["operator.key"] not in str(refused.value)
    captured = capsys.readouterr()
    assert PLANTED not in captured.out + captured.err


# -- config: host-scoped keys, absolute paths, set together -------------------------------------


def test_the_operator_pair_is_host_scoped():
    from beadhive.config_partition import partition_of

    assert partition_of("hq.api.operator_cert") == "host"
    assert partition_of("hq.api.operator_key") == "host"


def test_the_operator_pair_validates_absolute_and_together(pem):
    ok = HqApiConfig.model_validate(
        {"operator_cert": pem["operator.crt"], "operator_key": pem["operator.key"]}
    )
    assert ok.operator_cert == pem["operator.crt"]
    assert HqApiConfig().operator_cert == "" and HqApiConfig().operator_key == ""
    with pytest.raises(ValidationError, match="operator_cert must be an absolute path"):
        HqApiConfig.model_validate({"operator_cert": "operator.crt", "operator_key": "/k"})
    with pytest.raises(ValidationError, match="operator_key must be an absolute path"):
        HqApiConfig.model_validate({"operator_cert": "/c", "operator_key": "operator.key"})
    with pytest.raises(ValidationError, match="operator_cert and operator_key are set together"):
        HqApiConfig.model_validate({"operator_cert": pem["operator.crt"]})
