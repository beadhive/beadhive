"""``bh hq authority status`` reports whether the head is signed (bh-kpbte).

``signed`` is true only after the head's signature verified under the host-pinned operator key,
in either authority mode. A signature that is merely present, an unsigned head and a check that
could not run are all ``signed: false`` with no signer fingerprint. Both routes: SQL (the row
AS OF the head) and api (hq-service's ``GET /authority`` envelope ``{head, record,
signature}``, whose ``record`` and ``signature`` are what the service's publication signed and
stored).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import test_hq_authority_trusted as trusted_hq
from beadhive import (
    hq_authority_enforce,
    hq_authority_expiry,
    hq_control_plane,
    hq_operator_settings,
)
from beadhive.cli import app
from beadhive.hq_port import HqUnavailable
from beadhive.hq_sql_operator import SqlRuntimeOperator
from beadhive.hq_sql_signatures import authority_signature_report, fingerprint, sign_authority

MODE_ENV = hq_authority_enforce.MODE_ENV
UNSIGNED = hq_authority_enforce.UNSIGNED_SIGNATURE
HEAD, MOVED = "a" * 32, "b" * 32
EXPIRES_AT = 4_000_000_000.5
FIELDS = ("signed", "signature_status", "signer_fingerprint")


class _Cursor(trusted_hq._Cursor):
    """The trusted-mode suite's rows, also answering the signature-column read."""

    def execute(self, statement, params=None):
        if statement.startswith("SELECT operator_signature FROM hq_authority AS OF"):
            self.result = [(self.rows[params[0]][-1],)]
        else:
            super().execute(statement, params)


@pytest.fixture
def sql(tmp_path):
    """The trusted-mode suite's SQL authority rows: real Ed25519 signatures."""
    world = trusted_hq.sql.__wrapped__(tmp_path)
    world.cursor = _Cursor(world.cursor.rows)
    return world


@pytest.fixture(autouse=True)
def _baseline(monkeypatch):
    for name in (MODE_ENV, hq_authority_enforce.ENFORCE_ENV, hq_operator_settings.ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(hq_authority_enforce, "_banner_emitted", False)
    hq_authority_enforce.reset_cache()
    yield
    hq_authority_enforce.reset_cache()


def _not_signed(status: str) -> dict:
    return {"signed": False, "signature_status": status, "signer_fingerprint": None}


def _verified(public_key: str) -> dict:
    return {
        "signed": True,
        "signature_status": "verified",
        "signer_fingerprint": fingerprint(public_key),
    }


# ---- the shared verdict ----------------------------------------------------------------------


def _fail(exc):
    def verify():
        raise exc

    return verify


def _unreached():
    pytest.fail("no signature check applies to this value")


@pytest.mark.parametrize(
    "signature,pinned,verify,status",
    [
        (UNSIGNED, True, _unreached, "unsigned"),
        (memoryview(UNSIGNED.encode()), True, _unreached, "unsigned"),
        (None, True, _unreached, "unavailable"),
        ("", True, _unreached, "unavailable"),
        ({"sig": 1}, True, _unreached, "unavailable"),
        ("QUJD", False, _unreached, "no_pinned_key"),
        ("QUJD", True, _fail(RuntimeError("connection lost")), "unavailable"),
        ("QUJD", True, _fail(ValueError("row digest mismatch")), "unavailable"),
    ],
)
def test_short_of_a_passed_check_is_not_signed(tmp_path, signature, pinned, verify, status):
    public = trusted_hq._key(tmp_path / "k") if pinned else ""
    report = authority_signature_report(signature, public_key=public, verify=verify)
    assert report == _not_signed(status)


def test_an_unusable_pin_is_not_signed():
    report = authority_signature_report("QUJD", public_key="ssh-rsa AAAA", verify=_unreached)
    assert report == _not_signed("no_pinned_key")


# ---- SQL route -------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["signed", "trusted"])
@pytest.mark.parametrize(
    "revision,status",
    [
        ("valid", "verified"),
        ("expired", "verified"),  # expiry is not the signature
        ("unsigned", "unsigned"),
        ("bad-signature", "invalid"),  # present, 64 well-formed bytes, another key
    ],
)
def test_sql_verdict_verifies_in_either_mode(sql, monkeypatch, mode, revision, status):
    monkeypatch.setenv(MODE_ENV, mode)
    report = sql.authority.signature_report_at(sql.cursor, revision)
    pinned = sql.authority.settings["runtime_operator_public_key"]
    assert report == (_verified(pinned) if status == "verified" else _not_signed(status))


def test_sql_verdict_without_a_pinned_key_is_not_signed(sql, monkeypatch):
    monkeypatch.setenv(MODE_ENV, "trusted")
    sql.authority.settings["runtime_operator_public_key"] = ""
    assert sql.authority.signature_report_at(sql.cursor, "valid") == _not_signed("no_pinned_key")


def test_sql_verdict_covers_the_signed_columns(sql, monkeypatch):
    """A signature that verifies over other bytes is not this head's signature."""
    monkeypatch.setenv(MODE_ENV, "trusted")
    row = list(sql.cursor.rows["valid"])
    row[7] = "b" * 32  # config_head: signed, and outside the state/policy digests
    sql.cursor.rows["edited"] = tuple(row)
    assert sql.authority.signature_report_at(sql.cursor, "edited") == _not_signed("invalid")


class _Connection:
    def __init__(self, cursor):
        self._cursor, self.closed = cursor, False

    def cursor(self):
        connection = self

        class Context:
            def __enter__(self):
                return connection._cursor

            def __exit__(self, *_exc):
                return False

        return Context()

    def rollback(self):
        pass

    def close(self):
        self.closed = True


def _writer_plane(sql, monkeypatch, *, identity_ok=True):
    """A real ``SqlControlPlane`` on the authority-writer binding over the fixture rows."""

    class Cursor(_Cursor):
        def execute(self, statement, params=None):
            if "CURRENT_USER" in statement:
                user = "writer" if identity_ok else "intruder"
                self.result = [(f"{user}@h", "db", "main", "2.3.5")]
            elif statement.startswith("START TRANSACTION"):
                self.result = []
            else:
                super().execute(statement, params)

    connection = _Connection(Cursor(sql.cursor.rows))
    monkeypatch.setattr(SqlRuntimeOperator, "_open", lambda self, deadline=None: (connection, 1e18))
    plane = object.__new__(hq_control_plane.SqlControlPlane)
    plane.settings = {
        **sql.authority.settings,
        "runtime": None,
        "authority_writer": {"user": "writer", "database": "db"},
    }
    plane.broker, plane.clock = object(), lambda: trusted_hq.NOW
    return plane, connection


@pytest.mark.parametrize("revision,signed", [("valid", True), ("unsigned", False)])
def test_sql_writer_plane_reads_the_revision_status_printed(sql, monkeypatch, revision, signed):
    plane, connection = _writer_plane(sql, monkeypatch)
    report = hq_authority_expiry.head_signature(plane, {"revision": revision, "state": {}})
    assert report["signed"] is signed and connection.closed


def test_sql_writer_identity_mismatch_is_unavailable(sql, monkeypatch):
    plane, connection = _writer_plane(sql, monkeypatch, identity_ok=False)
    report = hq_authority_expiry.head_signature(plane, {"revision": "valid", "state": {}})
    assert report == _not_signed("unavailable") and connection.closed


def test_no_binding_and_a_backend_without_a_check_are_not_signed():
    plane = object.__new__(hq_control_plane.SqlControlPlane)
    plane.settings = {"runtime": None, "authority_writer": None}
    status = {"revision": "", "state": "AUTHORITY_NOT_READY"}
    assert hq_authority_expiry.head_signature(plane, status) == _not_signed("unavailable")
    git = object.__new__(hq_control_plane.GitControlPlane)
    assert hq_authority_expiry.head_signature(git, status) == _not_signed("unsupported_backend")


# ---- api route -------------------------------------------------------------------------------


def _record(**changes) -> dict:
    """hq-service ``prepareAuthority``'s signed document, as ``GET /authority`` serves it."""
    return {
        "backend_identity": "svc:hq",
        "generation": "g1",
        "revision": 7,
        "config_backend": "sql:cfg",
        "config_generation": "cfg-gen",
        "config_head": "c" * 32,
        "state": {"revision": 7, "issued_at": 1.25, "expires_at": EXPIRES_AT, "frames": {}},
        "hive_policies": {},
        **changes,
    }


class _Port:
    """``read_authority`` answering each envelope in turn (the last one repeats)."""

    def __init__(self, *envelopes):
        self.envelopes = list(envelopes)

    def read_authority(self, *, allow_expired=False, deadline):
        answer = self.envelopes.pop(0) if len(self.envelopes) > 1 else self.envelopes[0]
        if isinstance(answer, Exception):
            raise answer
        # Over the wire: the response is parsed JSON.
        return json.loads(json.dumps(answer))


@pytest.fixture
def keys(tmp_path):
    operator, other = tmp_path / "operator", tmp_path / "other"
    public, other_public = trusted_hq._key(operator), trusted_hq._key(other)
    return SimpleNamespace(
        operator=str(operator), other=str(other), public=public, other_public=other_public
    )


def _envelope(signer, *, head=HEAD, record=None) -> dict:
    record = record or _record()
    signature = sign_authority(record, signing_key=signer) if signer else UNSIGNED
    return {"head": head, "record": record, "signature": signature}


def _status(monkeypatch, port, public_key, mode="trusted") -> dict:
    """``bh hq authority status`` on an api host whose plane is `port`."""
    monkeypatch.setenv(MODE_ENV, mode)
    monkeypatch.setenv("BH_HQ_ROUTE", "api")
    plane = hq_control_plane.ApiControlPlane(port, operator_public_key=public_key)
    monkeypatch.setattr(hq_control_plane, "api_control_plane", lambda _host: plane)
    result = CliRunner().invoke(app, ["hq", "authority", "status"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.mark.parametrize("mode", ["signed", "trusted"])
def test_api_status_reports_a_verified_head(monkeypatch, keys, mode):
    body = _status(monkeypatch, _Port(_envelope(keys.operator)), keys.public, mode)
    assert body["revision"] == HEAD and body["mode"] == mode
    assert {name: body[name] for name in FIELDS} == _verified(keys.public)


def test_api_status_reports_an_unsigned_head_as_not_signed(monkeypatch, keys):
    body = _status(monkeypatch, _Port(_envelope(None)), keys.public)
    assert {name: body[name] for name in FIELDS} == _not_signed("unsigned")


@pytest.mark.parametrize(
    "signature",
    ["sig", "QUJD", "A" * 86 + "=="],
    ids=["not-base64", "short", "zero-signature"],
)
def test_api_present_but_unverifiable_signature_is_not_signed(monkeypatch, keys, signature):
    """Trusted mode's response verifier accepts any non-empty signature; status must not."""
    envelope = {**_envelope(keys.operator), "signature": signature}
    body = _status(monkeypatch, _Port(envelope), keys.public)
    assert {name: body[name] for name in FIELDS} == _not_signed("invalid")


def test_api_fingerprint_is_never_the_configured_key_for_another_signer(monkeypatch, keys):
    body = _status(monkeypatch, _Port(_envelope(keys.other)), keys.public)
    assert {name: body[name] for name in FIELDS} == _not_signed("invalid")


def test_api_without_a_pinned_key_is_not_signed(monkeypatch, keys):
    body = _status(monkeypatch, _Port(_envelope(keys.operator)), "")
    assert {name: body[name] for name in FIELDS} == _not_signed("no_pinned_key")


@pytest.mark.parametrize(
    "second",
    ["moved-head", "other-state", "read-fails", "no-signature"],
)
def test_api_verdict_is_only_about_the_head_status_printed(monkeypatch, keys, second):
    shown = _envelope(keys.operator)
    changed = _record(state={**_record()["state"], "expires_at": EXPIRES_AT + 1})
    later = {
        "moved-head": _envelope(keys.operator, head=MOVED),
        "other-state": _envelope(keys.operator, record=changed),
        "read-fails": HqUnavailable("service down"),
        "no-signature": {k: v for k, v in shown.items() if k != "signature"},
    }[second]
    body = _status(monkeypatch, _Port(shown, later), keys.public)
    assert body["revision"] == HEAD
    assert {name: body[name] for name in FIELDS} == _not_signed("unavailable")


def test_the_api_plane_pins_the_hosts_operator_key(monkeypatch, keys):
    monkeypatch.setattr(hq_control_plane, "_api_port", lambda _host: _Port(_envelope(None)))
    plane = hq_control_plane.api_control_plane(
        {"hq": {"route": "api", "api": {"operator_public_key": keys.public}}}
    )
    assert plane._operator_public_key == keys.public
