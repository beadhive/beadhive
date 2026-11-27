"""``bh host release-check`` (bh-vw6x2): the beat's admission rule, asked without a beat.

The dangerous answer is a false ``admitted``, so besides each verdict these pin that the verb
agrees with ``heartbeat_report.generate`` case by case, that every failed read is a distinct
non-zero answer, and that nothing is published. The api route is exercised over the real
adapter in ``test_hq_api_route_liveness.py``.
"""

from __future__ import annotations

import json
from io import StringIO
from types import SimpleNamespace

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

from beadhive import heartbeat_report as report
from beadhive import host_cli, hq_sql_runtime
from beadhive import host_release_check as check
from beadhive.hq_framelease_contracts import HeartbeatError
from beadhive.hq_port import HqRefused, HqUnavailable
from beadhive.hq_sql_runtime import SqlRuntimeAuthority, SqlRuntimeError, SqlRuntimeFloorRefusal
from beadhive.hq_sql_runtime_schema import inbox_table
from beadhive.release_measurement import ALGORITHM
from beadhive.release_policy import catalog_row_for

D_REF, D_NEW, D_OUT = ("sha256:" + c * 64 for c in "abc")
REF = {"id": "0.40.0", "digest": D_REF}
SPEC = ">=0.40.0,==0.40.*"
POLICY = {"format": 1, "spec": SPEC, "catalog": "beadhive"}
YARD = "12345678-1234-4234-8234-123456789abc"
SECRET = "password=SECRET@db.internal"
COLUMNS = ("catalog", "version", "measured_digest", "status", "algorithm")


def _row(version, digest, status="active", algorithm=ALGORITHM, catalog="beadhive"):
    return dict(zip(COLUMNS, (catalog, version, digest, status, algorithm), strict=True))


def _catalog():
    return [_row("0.40.0", D_REF), _row("0.40.1", D_NEW), _row("0.41.0", D_OUT)]


class FakeAuthority:
    """The two (three with the listing) reads of the SQL runtime authority and nothing else:
    any write the verb tried would be an ``AttributeError``."""

    def __init__(self):
        self.rows = _catalog()
        self.reads: list[str] = []
        self.fail: dict[str, Exception] = {}
        self.manifest_release = dict(REF)
        self.manifest_documents: list | None = None
        self.record = {
            "authority": {"audience": YARD, "beadyard_id": YARD, "config_revision": "rev"},
            "desired": {"release": dict(REF), "profile": "factory-v1"},
            "state": "active",
        }
        self.route = SimpleNamespace(
            holder_identity="host-a",
            frame_id="factory",
            instance_ref="instance-a",
            signer_fingerprint="SHA256:fingerprint",
            epoch=2,
            principal="factory_p",
            inbox_table=inbox_table("factory_p", 2),
        )

    def ranged(self, **changes):
        self.record["desired"]["release_policy"] = {**POLICY, **changes}
        return self

    def _read(self, name):
        self.reads.append(name)
        if name in self.fail:
            raise self.fail[name]

    def _documents(self):
        if self.manifest_documents is not None:
            return self.manifest_documents
        stream = StringIO()
        YAML().dump(
            {
                "host_id": "host-a",
                "label": "a",
                "os": "linux",
                "arch": "x86_64",
                "role": "executor",
                "identity": {"kind": "none"},
                "frame_id": "factory",
                "beadyard_id": YARD,
                "instance_ref": "instance-a",
                "release": self.manifest_release,
            },
            stream,
        )
        return [SimpleNamespace(path="hosts/host-a.yaml", content=stream.getvalue())]

    def read_frame_composite(self):
        self._read("composite")
        snapshot = SimpleNamespace(documents=self._documents())
        return "head-1", {}, self.route, "active", self.record, snapshot, {}, (8,), None

    def read_release_catalog_row(self, head, catalog, measured):
        assert head == "head-1", "the row must be read at the verified head"
        self._read("row")
        rows = [tuple(row[c] for c in COLUMNS) for row in self.rows]
        return catalog_row_for(rows, catalog, measured)

    def read_release_catalog_listing(self, head, catalog):
        assert head == "head-1"
        self._read("listing")
        return [dict(row) for row in self.rows if row["catalog"] == catalog]


@pytest.fixture
def authority(monkeypatch, tmp_path):
    fake = FakeAuthority()
    plane = SimpleNamespace(_runtime_authority=lambda: fake)
    monkeypatch.delenv("BH_HQ_ROUTE", raising=False)
    monkeypatch.setattr(report, "host_config", lambda: {"hq": {"route": "sql"}})
    monkeypatch.setattr(check.host, "host_id", lambda: "host-a")
    monkeypatch.setattr(report, "sql_plane", lambda: plane)
    monkeypatch.setattr(check.hq_authority_enforce, "mode", lambda: "signed")
    monkeypatch.setattr(
        report,
        "installed_release",
        lambda: pytest.fail("the installed release must not be consulted"),
    )
    fake.plane = plane
    return fake


def ask(release: str, digest: str = "") -> dict:
    return check.check(check.parse_release(release, digest))


def assert_verdict(payload, outcome, reason):
    assert (payload["outcome"], payload["reason"]) == (outcome, reason), payload
    assert payload["admitted"] is (outcome == "admitted")


# ---- exact pin ---------------------------------------------------------------------------


@pytest.mark.parametrize("args", [(D_REF,), ("0.40.0", D_REF), ("9.9.9", D_REF)])
def test_an_exact_pin_admits_only_its_digest(authority, args):
    payload = ask(*args)
    assert_verdict(payload, "admitted", "admitted")
    assert payload["grant"]["basis"] == "pin"
    assert payload["release"]["id_checked"] is False
    assert payload["catalog_row"] is None
    assert authority.reads == ["composite"], "an exact pin never reads the catalog"


@pytest.mark.parametrize("args", [(D_NEW,), ("0.40.0", D_NEW)])
def test_an_exact_pin_refuses_another_digest(authority, args):
    payload = ask(*args)
    assert_verdict(payload, "refused", "pin_mismatch")
    assert D_REF in payload["detail"]


def test_an_exact_pin_cannot_judge_a_version_even_the_reference_one(authority):
    payload = ask("0.40.0")
    assert_verdict(payload, "refused", "digest_required")
    assert payload["grant"]["release"] == REF
    assert authority.reads == ["composite"]


# ---- release policy ------------------------------------------------------------------------


@pytest.mark.parametrize("args", [("0.40.1",), (D_NEW,), ("0.40.1", D_NEW)])
def test_a_catalogued_in_range_release_is_admitted_however_it_is_named(authority, args):
    authority.ranged()
    payload = ask(*args)
    assert_verdict(payload, "admitted", "admitted")
    assert (payload["release"]["id"], payload["release"]["digest"]) == ("0.40.1", D_NEW)
    assert payload["release"]["id_checked"] is True
    assert payload["catalog_row"]["status"] == "active"
    assert payload["authority"] == {"head": "head-1", "mode": "signed"}


@pytest.mark.parametrize("args", [("0.41.0",), (D_OUT,), ("0.41.0", D_OUT)])
def test_a_release_outside_the_spec_is_refused(authority, args):
    authority.ranged()
    payload = ask(*args)
    assert_verdict(payload, "refused", "outside_release_policy")
    assert payload["catalog_row"]["version"] == "0.41.0"


@pytest.mark.parametrize("args", [("0.40.1",), (D_NEW,), ("0.40.1", D_NEW)])
def test_a_revoked_release_is_refused(authority, args):
    authority.ranged()
    authority.rows.append(_row("0.40.1", D_NEW, "revoked"))
    payload = ask(*args)
    assert_verdict(payload, "refused", "outside_release_policy")
    assert payload["catalog_row"]["status"] == "revoked"


def test_a_version_with_two_active_digests_is_refused(authority):
    authority.ranged()
    authority.rows.append(_row("0.40.1", "sha256:" + "d" * 64))
    assert_verdict(ask("0.40.1"), "refused", "outside_release_policy")


def test_a_row_under_another_algorithm_is_refused(authority):
    authority.ranged()
    authority.rows[1]["algorithm"] = "other-v2"
    assert_verdict(ask("0.40.1"), "refused", "outside_release_policy")


@pytest.mark.parametrize(
    "args", [("0.40.9",), ("sha256:" + "e" * 64,), ("0.40.1", "sha256:" + "e" * 64)]
)
def test_an_uncatalogued_release_is_refused(authority, args):
    authority.ranged()
    assert_verdict(ask(*args), "refused", "release_not_catalogued")


def test_a_version_given_with_another_releases_digest_is_refused(authority):
    authority.ranged()
    assert_verdict(ask("0.40.1", D_REF), "refused", "outside_release_policy")


def test_a_digest_held_by_two_versions_needs_the_version(authority):
    """The fold would judge one of them; the install may report the other."""
    authority.ranged()
    authority.rows.append(_row("0.41.0", D_NEW))
    assert_verdict(ask(D_NEW), "refused", "ambiguous_digest")
    assert_verdict(ask("0.40.1", D_NEW), "admitted", "admitted")


# ---- the rest of the beat's admission -------------------------------------------------------


def test_another_holder_is_refused(authority):
    authority.route.holder_identity = "host-b"
    assert_verdict(ask(D_REF), "refused", "identity_mismatch")


def test_a_retired_grant_is_refused(authority):
    authority.record["state"] = "retired"
    assert_verdict(ask(D_REF), "refused", "grant_retired")


def test_a_manifest_release_the_grant_refuses_blocks_admission(authority):
    authority.ranged()
    authority.manifest_release = {"id": "0.41.0", "digest": D_OUT}
    payload = ask("0.40.1")
    assert_verdict(payload, "refused", "manifest_mismatch")
    assert payload["catalog_row"]["version"] == "0.40.1", "the asked release's row, not another"


def test_an_in_range_manifest_release_is_accepted(authority):
    authority.ranged()
    authority.manifest_release = {"id": "0.40.1", "digest": D_NEW}
    assert_verdict(ask("0.40.1"), "admitted", "admitted")


@pytest.mark.parametrize(
    "documents, outcome, reason",
    [
        ([], "refused", "manifest_unavailable"),
        (
            [SimpleNamespace(path="hosts/host-a.yaml", content=": not yaml [")],
            "undetermined",
            "manifest_unreadable",
        ),
    ],
)
def test_a_missing_or_unreadable_manifest_is_not_admitted(authority, documents, outcome, reason):
    authority.manifest_documents = documents
    assert_verdict(ask(D_REF), outcome, reason)


# ---- fail closed ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error, outcome, reason",
    [
        (SqlRuntimeError(SECRET), "undetermined", "authority_unavailable"),
        (SqlRuntimeFloorRefusal(SECRET), "undetermined", "authority_unverified"),
        (HqUnavailable(SECRET), "undetermined", "authority_unavailable"),
        (HqRefused("authority_signature", SECRET), "undetermined", "authority_unverified"),
        (HqRefused("restore_floor", SECRET), "undetermined", "authority_unverified"),
        (HqRefused("something_new", SECRET), "undetermined", "authority_refused"),
        (HqRefused("no_current_grant", SECRET), "refused", "no_current_grant"),
        (HqRefused("unprovisioned_principal"), "refused", "unprovisioned_principal"),
        (RuntimeError(SECRET), "undetermined", "authority_unavailable"),
    ],
)
def test_a_failed_authority_read_is_never_admitted(authority, error, outcome, reason):
    authority.fail["composite"] = error
    payload = ask(D_REF)
    assert_verdict(payload, outcome, reason)
    assert "SECRET" not in json.dumps(payload)


@pytest.mark.parametrize(
    "failing, args",
    [("listing", ("0.40.1",)), ("row", ("0.40.1",)), ("row", ("0.40.1", D_NEW))],
)
@pytest.mark.parametrize(
    "error", [SqlRuntimeError(SECRET), HqUnavailable(SECRET), HqRefused("authority_failed")]
)
def test_a_failed_catalog_read_is_never_admitted(authority, failing, args, error):
    authority.ranged()
    authority.fail[failing] = error
    payload = ask(*args)
    assert_verdict(payload, "undetermined", "catalog_unavailable")
    assert "SECRET" not in json.dumps(payload)


def test_a_failed_manifest_release_row_read_is_a_catalog_failure(authority):
    authority.ranged()
    authority.manifest_release = {"id": "0.40.1", "digest": D_NEW}
    real, calls = authority.read_release_catalog_row, []

    def second_read_fails(*args):
        calls.append(args)
        if len(calls) == 2:
            raise SqlRuntimeError("gone")
        return real(*args)

    authority.read_release_catalog_row = second_read_fails
    assert_verdict(ask("0.40.1", D_NEW), "undetermined", "catalog_unavailable")


@pytest.mark.parametrize(
    "changes, reason",
    [({"catalog": "elsewhere"}, "unknown_catalog"), ({"format": 2}, "unsupported_policy")],
)
def test_an_unknown_policy_is_never_admitted(authority, changes, reason):
    authority.ranged(**changes)
    authority.rows = [_row("0.40.1", D_NEW, catalog=changes.get("catalog", "beadhive"))]
    assert_verdict(ask("0.40.1", D_NEW), "undetermined", reason)


def test_unreadable_configuration_is_undetermined(authority, monkeypatch):
    def broken():
        raise ValueError(SECRET)

    monkeypatch.setattr(report, "host_config", broken)
    payload = ask(D_REF)
    assert_verdict(payload, "undetermined", "configuration_unavailable")
    assert payload["route"] is None and "SECRET" not in json.dumps(payload)


def test_an_unreadable_host_identity_is_undetermined(authority, monkeypatch):
    monkeypatch.setattr(check.host, "host_id", lambda: {}["host_id"])
    assert_verdict(ask(D_REF), "undetermined", "configuration_unavailable")


def test_a_host_without_a_sql_frame_runtime_is_undetermined(authority, monkeypatch):
    monkeypatch.setattr(report, "sql_plane", lambda: None)
    assert_verdict(ask(D_REF), "undetermined", "unsupported_hq")


def test_an_incomplete_grant_is_undetermined(authority):
    authority.route = SimpleNamespace(holder_identity="host-a")
    assert_verdict(ask(D_REF), "undetermined", "authority_unavailable")


def test_an_unexpected_failure_is_undetermined(authority, monkeypatch):
    def bug(*_args):
        raise RuntimeError(SECRET)

    authority.ranged()
    monkeypatch.setattr(check, "_named_by_catalog", bug)
    payload = ask("0.40.1")
    assert_verdict(payload, "undetermined", "check_failed")
    assert "SECRET" not in json.dumps(payload)


# ---- the same rule as the beat --------------------------------------------------------------

_MATRIX = {
    "pin-same": (None, REF, REF, []),
    "pin-other-digest": (None, {"id": "0.40.0", "digest": D_NEW}, REF, []),
    "pin-manifest-moved": (None, REF, {"id": "0.40.1", "digest": D_NEW}, []),
    "range-in": (POLICY, {"id": "0.40.1", "digest": D_NEW}, REF, []),
    "range-out": (POLICY, {"id": "0.41.0", "digest": D_OUT}, REF, []),
    "range-wrong-version": (POLICY, {"id": "0.40.2", "digest": D_NEW}, REF, []),
    "range-unknown": (POLICY, {"id": "0.40.1", "digest": "sha256:" + "e" * 64}, REF, []),
    "range-revoked": (
        POLICY,
        {"id": "0.40.1", "digest": D_NEW},
        REF,
        [_row("0.40.1", D_NEW, "revoked")],
    ),
    "range-two-digests": (
        POLICY,
        {"id": "0.40.1", "digest": D_NEW},
        REF,
        [_row("0.40.1", "sha256:" + "d" * 64)],
    ),
    "range-manifest-in": (
        POLICY,
        {"id": "0.40.1", "digest": D_NEW},
        {"id": "0.40.1", "digest": D_NEW},
        [],
    ),
    "range-manifest-out": (
        POLICY,
        {"id": "0.40.1", "digest": D_NEW},
        {"id": "0.41.0", "digest": D_OUT},
        [],
    ),
}


@pytest.mark.parametrize("name", _MATRIX)
def test_the_verdict_agrees_with_the_beat_generator(authority, monkeypatch, name):
    """``admitted`` exactly when ``generate``, with that release installed, builds a beat."""
    policy, measured, manifest, extra = _MATRIX[name]
    if policy is not None:
        authority.record["desired"]["release_policy"] = dict(policy)
    authority.manifest_release = dict(manifest)
    authority.rows += extra
    payload = ask(measured["id"], measured["digest"])

    monkeypatch.setattr(report, "installed_release", lambda: dict(measured))
    monkeypatch.setattr(report.host, "host_id", lambda: "host-a")
    monkeypatch.setattr(
        report,
        "measure_conformance",
        lambda *args: [
            {"id": i, "status": "pass"} for i in ("host-config-partition", "hives-ready")
        ],
    )
    monkeypatch.setattr(report, "_load_config", lambda: {"host": {"frame_id": "factory"}})
    try:
        report.generate(authority.plane)
        beat = True
    except HeartbeatError as exc:
        assert isinstance(exc, report.AdmissionRefused), exc
        assert exc.reason_code == payload["reason"] or (
            payload["reason"] == "release_not_catalogued"
            and exc.reason_code == "outside_release_policy"
        )
        beat = False
    assert payload["admitted"] is beat


# ---- arguments, output and the CLI -----------------------------------------------------------


@pytest.mark.parametrize(
    "release, digest",
    [
        ("latest", ""),
        ("v0.40.1", ""),
        ("a" * 64 + "x", ""),
        ("sha256:abc", ""),
        ("sha256:" + "A" * 64, ""),
        ("0.40.1", "abc"),
        (D_REF, D_REF),
    ],
)
def test_a_malformed_release_is_a_usage_error(authority, release, digest):
    with pytest.raises(ValueError):
        check.parse_release(release, digest)
    args = ["release-check", release, *(["--digest", digest] if digest else [])]
    result = CliRunner().invoke(host_cli.app, args)
    assert result.exit_code == 2
    assert authority.reads == []


KEYS = [
    "schema_version",
    "command",
    "admitted",
    "outcome",
    "reason",
    "detail",
    "release",
    "route",
    "authority",
    "grant",
    "catalog_row",
    "not_proven",
]


@pytest.mark.parametrize(
    "args, fail, code",
    [([D_REF], False, 0), ([D_NEW], False, 1), ([D_REF], True, 3)],
)
def test_the_cli_exit_code_and_json_shape(authority, args, fail, code):
    if fail:
        authority.fail["composite"] = SqlRuntimeError("down")
    result = CliRunner().invoke(host_cli.app, ["release-check", *args, "--json"])
    assert result.exit_code == code, result.output
    payload = json.loads(result.stdout)
    assert list(payload) == KEYS
    assert (payload["schema_version"], payload["command"]) == (1, "host release-check")
    assert list(payload["release"]) == ["requested", "id", "digest", "id_checked"]
    assert payload["admitted"] is (code == 0)
    if not fail:
        assert list(payload["grant"]) == [
            "frame_id",
            "epoch",
            "state",
            "basis",
            "release",
            "release_policy",
        ]
    assert payload["not_proven"]


def test_human_output_names_the_reason_on_stderr_when_not_admitted(authority):
    refused = CliRunner().invoke(host_cli.app, ["release-check", D_NEW])
    assert refused.exit_code == 1 and "refused (pin_mismatch)" in refused.stderr
    assert refused.stdout == ""
    admitted = CliRunner().invoke(host_cli.app, ["release-check", D_REF])
    assert admitted.exit_code == 0 and admitted.stdout.startswith("admitted: ")


def test_every_reason_has_a_detail_and_one_outcome():
    reasons = (*check.REFUSED_REASONS, *check.UNDETERMINED_REASONS)
    assert len(set(reasons)) == len(reasons)
    assert set(check._DETAILS) <= set(reasons)
    assert set(check._GRANT_REFUSALS.values()) <= set(check.REFUSED_REASONS)


# ---- the SQL listing read --------------------------------------------------------------------


class _Statements:
    def __init__(self, user="frame_a@%"):
        self.user, self.heads = user, []

    def identity(self):
        return self.user, "hq_runtime", "main", "2.3.5"

    def catalog_at(self, head):
        self.heads.append(head)
        rows = [("beadhive", "0.40.1", D_NEW), ("other", "1.0.0", D_OUT)]
        return rows, ["catalog", "version", "measured_digest"]


def _listing_authority(monkeypatch, statements, closed):
    class Connection:
        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def close(self):
            closed.append(True)

    runtime = SqlRuntimeAuthority(
        {"runtime": {"user": "frame_a", "database": "hq_runtime"}}, broker=object()
    )
    monkeypatch.setattr(runtime, "_open", lambda **_: (Connection(), 0.0))
    monkeypatch.setattr(hq_sql_runtime, "runtime_statements", lambda _cursor: statements)
    return runtime


def test_the_sql_listing_is_this_catalogs_rows_as_of_the_head(monkeypatch):
    statements, closed = _Statements(), []
    runtime = _listing_authority(monkeypatch, statements, closed)
    assert runtime.read_release_catalog_listing("head-1", "beadhive") == [
        {"catalog": "beadhive", "version": "0.40.1", "measured_digest": D_NEW}
    ]
    assert statements.heads == ["head-1"] and closed == [True]


def test_the_sql_listing_checks_the_pinned_identity(monkeypatch):
    statements, closed = _Statements(user="root@%"), []
    runtime = _listing_authority(monkeypatch, statements, closed)
    with pytest.raises(SqlRuntimeError, match="identity"):
        runtime.read_release_catalog_listing("head-1", "beadhive")
    assert statements.heads == [] and closed == [True]
