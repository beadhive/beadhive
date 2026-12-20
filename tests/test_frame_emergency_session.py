"""Emergency admission of a data-switched SQL frame, live by its session row (bh-r70zoy).

A frame on the session carrier (bh-owqdg) renews a server-stamped session row and has no
signed heartbeat receipts. Break-glass judges that row instead, binding the same identity a
receipt binds. Fakes, an in-memory operator store and injected clocks only.
"""

from __future__ import annotations

import copy
import time
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from beadhive import frame_emergency, hosts
from beadhive.hq_control_plane import ControlPlaneError, SqlControlPlane
from beadhive.hq_sql_session import SessionEvidence, SessionObservation

RELEASE = {"id": "0.53.1", "digest": "sha256:" + "1" * 64}
OLDER = {"id": "0.52.0", "digest": "sha256:" + "a" * 64}
REGISTERED = {"id": "0.29.1", "digest": "sha256:" + "b" * 64}
EXECUTING = "sha256:" + "3" * 64
OWNER = str(uuid4())
CAPS = dict(
    isolation="kvm", trust_zone="self-hosted", arch="x86_64", harnesses=["codex"],
    max_sessions=2,
)  # fmt: skip


def _registration(**overrides):
    """The frame's signed registration, from when it ran an older release (never refreshed)."""
    values = dict(
        host_id="host", frame_id="frame", beadyard_id=OWNER, state="active", release=REGISTERED,
        capabilities=CAPS, instance_ref="vm", label="fixture", os="linux", arch="x86_64",
        role="executor", identity={"kind": "none"},
    )  # fmt: skip
    values.update(overrides)
    return hosts.HostManifest(**values)


def _record():
    return {
        "authority": {
            "frame_id": "frame",
            "holder_identity": "host",
            "instance_ref": "vm",
            "key_fingerprint": "SHA256:frame-key",
            "epoch": 9,
            "audience": "fleet",
            "config_revision": "config",
            "candidate_expires_at": 2000,
            "beadyard_id": OWNER,
        },
        "desired": {"declared": True, "release": dict(RELEASE), "caps": CAPS, "profile": "p"},
        "state": "pending",
        "cordoned": False,
    }


def _observation(**overrides):
    values = dict(
        status="fresh",
        fresh=True,
        age_seconds=2.0,
        authenticated_fresh_heartbeat=True,
        # Emergency admission waives conformance: a non-conformant frame is the usual case.
        conformance_pass=False,
        release_matches=True,
        current_hive_lease_holder=False,
        session_epoch_matches=True,
        renewed_at="2026-12-20T10:00:00+00:00",
        measured_at="2026-12-20T09:58:00+00:00",
        evidence_age_seconds=120.0,
        evidence_status="non-conformant",
        evidence_release=dict(RELEASE),
        evidence_profile="p",
        evidence_digest="sha256:" + "ab" * 32,
        session_ttl_s=300,
        evidence_ttl_s=900,
        session_table="frame_frame_x_9_session",
        evidence_table="frame_frame_x_9_evidence",
        evidence_epoch_matches=True,
    )
    values.update(overrides)
    return SessionObservation(**values)


def _session(head="original", observation=None, **overrides):
    values = dict(
        authority_head=head,
        principal="frame_x",
        frame_id="frame",
        holder_identity="host",
        instance_ref="vm",
        epoch=9,
        signer_fingerprint="SHA256:frame-key",
        observation=observation or _observation(),
        config_revisions=frozenset({"config"}),
    )
    values.update(overrides)
    return SessionEvidence(**values)


def _authorize(record, *, session, registration=None, beat=None, duration=600):
    frame_emergency.authorize(
        record,
        prefix="bh",
        reason="repair",
        duration=duration,
        revision="original",
        now=1000,
        registration=registration or _registration(),
        beat=beat,
        execution_digest=EXECUTING,
        session=session,
    )


# ---- the pure judgement ---------------------------------------------------------------------


def test_a_fresh_session_row_admits_on_its_measured_release():
    record = _record()
    _authorize(record, session=_session())
    assert record["state"] == "active"
    grant = record["emergency"]
    assert grant["release"] == RELEASE and grant["review_required"] is True
    # The lifetime stays capped and bound to the original revision.
    assert grant["expires_at"] == 1600 and grant["original_revision"] == "original"


#: Each refusal and the exact field it names.
REFUSALS = [
    ("stale session", dict(observation=_observation(fresh=False, status="stale")), "fresh session"),
    ("never renewed", dict(observation=_observation(fresh=False, status="missing", renewed_at="")),
     "fresh session"),
    ("foreign holder", dict(holder_identity="other-host"), "session route holder_identity$"),
    ("foreign instance", dict(instance_ref="other-vm"), "session route instance_ref$"),
    ("foreign key", dict(signer_fingerprint="SHA256:other"), "session route signer_fingerprint$"),
    ("foreign frame", dict(frame_id="other-frame"), "session route frame_id$"),
    ("wrong route epoch", dict(epoch=8), "session route epoch$"),
    ("wrong session epoch", dict(observation=_observation(session_epoch_matches=False)),
     "session row epoch$"),
    ("wrong config revision", dict(config_revisions=frozenset({"other-config"})),
     "session config_revision"),
    ("other authority head", dict(head="elsewhere"), "session audience"),
    ("evidence of another epoch", dict(observation=_observation(evidence_epoch_matches=False)),
     "session evidence epoch$"),
    ("unmeasured release", dict(observation=_observation(measured_at="")), "measured release"),
    ("seeded evidence", dict(observation=_observation(evidence_status="unmeasured")),
     "measured release"),
    ("stale measurement", dict(observation=_observation(evidence_age_seconds=900.0)),
     "current measured release"),
    ("downgrade", dict(observation=_observation(evidence_release=dict(OLDER))),
     "release mismatch"),
]  # fmt: skip


@pytest.mark.parametrize(("case", "overrides", "named"), REFUSALS, ids=[r[0] for r in REFUSALS])
def test_each_session_refusal_names_what_differs(case, overrides, named):
    record = _record()
    with pytest.raises(ValueError, match=named):
        _authorize(record, session=_session(**overrides))
    assert record["state"] == "pending" and "emergency" not in record


def test_a_downgrade_refusal_names_both_releases():
    with pytest.raises(ValueError) as refused:
        _authorize(_record(), session=_session(observation=_observation(evidence_release=OLDER)))
    assert OLDER["digest"] in str(refused.value) and RELEASE["digest"] in str(refused.value)


@pytest.mark.parametrize(
    "field", ["frame_id", "host_id", "instance_ref", "beadyard_id"]
)  # fmt: skip
def test_the_signed_registration_still_binds_the_incarnation(field):
    registration = _registration(**{field: "00000000-0000-4000-8000-000000000000"})
    with pytest.raises(ValueError, match=f"identity mismatch: registration {field}$"):
        _authorize(_record(), session=_session(), registration=registration)


def test_a_receipt_field_without_a_session_equivalent_is_refused_by_name(monkeypatch):
    equivalents = dict(frame_emergency.SESSION_ROW_EQUIVALENTS)
    equivalents.pop("audience")
    monkeypatch.setattr(frame_emergency, "SESSION_ROW_EQUIVALENTS", equivalents)
    with pytest.raises(ValueError, match="no equivalent of the heartbeat's audience$"):
        _authorize(_record(), session=_session())


def test_every_receipt_identity_field_has_a_session_equivalent():
    assert set(frame_emergency._beat_identity(_record()["authority"])) == set(
        frame_emergency.SESSION_ROW_EQUIVALENTS
    )


@pytest.mark.parametrize("duration", [0, 1801, float("inf")])
def test_the_lifetime_cap_holds_on_the_session_carrier(duration):
    with pytest.raises(ValueError, match="requires declared"):
        _authorize(_record(), session=_session(), duration=duration)


def test_no_carrier_is_still_refused():
    with pytest.raises(ValueError, match="requires declared"):
        _authorize(_record(), session=None)


def test_a_receipt_wins_over_a_session_and_keeps_its_own_checks():
    """A frame that has a verified beat is judged on it exactly as before (bh-4y946b)."""
    beat = SimpleNamespace(
        frame_id="frame", holderIdentity="host", instance_ref="vm", beadyard_id=OWNER,
        key_id="SHA256:frame-key", epoch=9, audience="other-audience", config_revision="config",
        release=SimpleNamespace(model_dump=lambda: dict(RELEASE)),
    )  # fmt: skip
    with pytest.raises(ValueError, match="identity mismatch: heartbeat audience$"):
        _authorize(_record(), session=_session(), beat=beat)


# ---- plan / apply / check through the SQL control plane, over a fake operator ---------------


class _Operator:
    """An in-memory operator store with one pending session-row candidate."""

    def __init__(self, *, session=None, policy_revision="config"):
        self.head = "original"
        self.state = {
            "frames": {"frame": {"active": None, "candidate": _record(), "retired": []}},
            "expires_at": 3000,
            "issued_at": 900,
            "revision": 1,
        }
        self.policy = {"valid_until": 3000, "config_revision": policy_revision, "requires": {}}
        self.session = session or {}
        self.published = 0
        self.session_reads = 0

    def load(self, **kwargs):
        return self.head, copy.deepcopy(self.state), None, {"bh": dict(self.policy)}

    def evidence(self, *args, **kwargs):
        # A session-row frame: a signed registration, no accepted receipts.
        return None, _registration(), []

    def session_evidence(self, frame, holder, *, expected_revision, deadline=None):
        assert expected_revision == self.head
        self.session_reads += 1
        return _session(head=self.head, **self.session)

    def publish(self, state, *, operator_key, expected_revision, **kwargs):
        if operator_key != "operator" or expected_revision != self.head:
            raise ControlPlaneError("operator permission/CAS denied")
        self.published += 1
        self.state, self.head = state, "new-revision"


def _plane(operator):
    plane = SqlControlPlane.__new__(SqlControlPlane)
    plane.clock = lambda: 1000
    plane._operator = lambda: operator
    plane._operator_deadline = lambda: 999999999
    return plane


OPTIONS = dict(emergency_prefix="bh", emergency_reason="repair")


def _apply(plane, plan):
    return plane.lifecycle(
        "emergency-admit",
        "frame",
        "apply",
        expected=plan["revision"],
        expected_host_id=plan["host_id"],
        expected_release=plan["release"],
        operator_key="operator",
        confirm=True,
        execution_digest=EXECUTING,
        **OPTIONS,
    )


def test_session_frame_emergency_plan_apply_check():
    operator = _Operator()
    plane = _plane(operator)
    plan = plane.lifecycle("emergency-admit", "frame", "plan", **OPTIONS)
    # The plan names the measured release (what --expected-release carries), the carrier and
    # the session's stamps; the registration's stale release is informational.
    assert plan["release"] == RELEASE["digest"]
    assert plan["registration_release"] == REGISTERED["digest"]
    assert plan["liveness_carrier"] == "session"
    assert plan["attestor_evidence_kind"] == "hq-server-session-row"
    assert plan["session"]["fresh"] is True and plan["session"]["evidence_release"] == RELEASE
    applied = _apply(plane, plan)
    assert operator.published == 1
    assert applied["state"] == "active" and applied["emergency"]["status"] == "active"
    entry = operator.state["frames"]["frame"]
    assert entry["active"]["emergency"]["release"] == RELEASE and entry["candidate"] is None
    checked = plane.lifecycle("emergency-admit", "frame", "check", **OPTIONS)
    assert checked["state"] == "active" and checked["emergency"]["review_required"] is True


@pytest.mark.parametrize(
    ("session", "named"),
    [
        (dict(observation=_observation(fresh=False, status="stale", age_seconds=301.0)),
         "fresh session row: it is stale"),
        (dict(holder_identity="other-host"), "session route holder_identity"),
        (dict(observation=_observation(session_epoch_matches=False)), "session row epoch"),
        (dict(epoch=10), "session route epoch"),
        (dict(config_revisions=frozenset({"other-config"})), "session config_revision"),
    ],
    ids=["stale", "foreign-holder", "session-epoch", "route-epoch", "config-revision"],
)  # fmt: skip
def test_session_frame_apply_refusals_are_named_and_write_nothing(session, named):
    operator = _Operator()
    plane = _plane(operator)
    plan = plane.lifecycle("emergency-admit", "frame", "plan", **OPTIONS)
    operator.session = session
    with pytest.raises(ControlPlaneError, match=named):
        _apply(plane, plan)
    assert operator.published == 0
    assert operator.state["frames"]["frame"]["candidate"]["state"] == "pending"


def test_a_hive_policy_on_another_config_revision_is_refused():
    operator = _Operator(policy_revision="other-config")
    plane = _plane(operator)
    plan = plane.lifecycle("emergency-admit", "frame", "plan", **OPTIONS)
    with pytest.raises(ControlPlaneError, match="config revision mismatch"):
        _apply(plane, plan)
    assert operator.published == 0


def test_an_unmeasured_session_plans_no_release_and_cannot_apply():
    operator = _Operator(session=dict(observation=_observation(measured_at="")))
    plane = _plane(operator)
    plan = plane.lifecycle("emergency-admit", "frame", "plan", **OPTIONS)
    assert plan["release"] == ""
    with pytest.raises(ControlPlaneError, match="measured release"):
        _apply(plane, plan)
    assert operator.published == 0


def test_the_session_is_read_only_for_emergency_admission_without_receipts():
    operator = _Operator()
    plane = _plane(operator)
    plan = plane.lifecycle("cordon", "frame", "plan")
    assert operator.session_reads == 0 and "liveness_carrier" not in plan


def test_a_not_switched_frame_without_receipts_is_still_refused():
    operator = _Operator()
    operator.session_evidence = lambda *a, **k: None
    plane = _plane(operator)
    plan = plane.lifecycle("emergency-admit", "frame", "plan", **OPTIONS)
    assert plan["release"] == "" and "liveness_carrier" not in plan
    with pytest.raises(ControlPlaneError, match="requires declared uncordoned live grant"):
        _apply(plane, plan)
    assert operator.published == 0


def test_the_plan_names_session_freshness_as_checked_not_waived(monkeypatch):
    import json

    from beadhive import heartbeat_report, host_cli, hq_operator_settings

    plane = _plane(_Operator())
    monkeypatch.setattr(hq_operator_settings, "select_plane", lambda settings: plane)
    monkeypatch.setattr(
        heartbeat_report, "installed_release", lambda: {"id": "x", "digest": EXECUTING}
    )
    printed = []
    monkeypatch.setattr(host_cli.typer, "echo", lambda text, **k: printed.append(text))
    host_cli._frame_lifecycle(
        "emergency-admit", "plan", "frame", "", "", "", None, False, False, None,
        emergency_options=OPTIONS,
    )  # fmt: skip
    result = json.loads(printed[-1])
    assert "heartbeat_freshness" not in result["waived_predicates"]
    assert "fresh_session_row_and_measured_release" in result["mandatory_checks"]


# ---- the operator's protected session read, over a fake SQL cursor --------------------------

PRINCIPAL = "frame_x"
TABLES = ("frame_frame_x_9_session", "frame_frame_x_9_evidence")
#: The one eligibility statement's row: grant epoch, session epoch, renewed_at, evidence epoch,
#: release id/digest, profile, status, report digest, measured_at, session/evidence age (us),
#: TTLs, epoch-current, conformant, release-matches, lease holder, evidence digest.
ROW = (
    9, 9, "2026-12-20 10:00:00.000001", 9, RELEASE["id"], RELEASE["digest"], "p",
    "non-conformant", "", "2026-12-20 09:58:00.000001", 2_000_000, 120_000_000, 300, 900,
    1, 0, 1, 0, "ab" * 32,
)  # fmt: skip


class _Cursor:
    def __init__(self, world):
        self.world, self.rows = world, []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        world = self.world
        if sql.startswith("START TRANSACTION"):
            self.rows = []
        elif sql.startswith("SELECT DOLT_HASHOF"):
            self.rows = [(world.head,)]
        elif "AS session_epoch_current" in sql:
            self.rows = [world.row]
        elif "FROM hq_principal_registry" in sql:
            self.rows = list(world.routes)
        elif "information_schema.tables" in sql:
            self.rows = [(name,) for name in params if name in world.tables]
        else:
            raise AssertionError(f"unexpected query: {sql}")

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class _Connection:
    def __init__(self, world):
        self.world = world

    def cursor(self):
        return _Cursor(self.world)

    def rollback(self):
        pass

    def close(self):
        pass


def _route(holder="host", epoch=9):
    return (PRINCIPAL, "frame", holder, "vm", epoch, "", "SHA256:frame-key")


def _sql_operator(**overrides):
    from beadhive import hq_sql_operator

    world = SimpleNamespace(head="head", row=ROW, routes=[_route()], tables=set(TABLES), fences=[])
    for key, value in overrides.items():
        setattr(world, key, value)
    state = {"frames": {"frame": {"active": None, "candidate": _record(), "retired": []}}}
    policies = {"bh": {"config_revision": "config", "valid_until": 3000}}
    operator = hq_sql_operator.SqlRuntimeOperator.__new__(hq_sql_operator.SqlRuntimeOperator)
    operator._open = lambda **kwargs: (_Connection(world), time.monotonic() + 30)
    operator._identity = lambda sql: None
    operator.authority = SimpleNamespace(
        verified_state_at=lambda *args, **kwargs: (state, None, policies),
        fresh_runtime_head_fence=lambda head, **kwargs: world.fences.append(head),
    )
    return operator, world


def test_operator_reads_the_session_row_bound_to_the_registry_route():
    operator, world = _sql_operator()
    session = operator.session_evidence("frame", "host", expected_revision="head")
    assert (session.principal, session.holder_identity, session.epoch) == (PRINCIPAL, "host", 9)
    assert session.authority_head == "head" and session.config_revisions == {"config"}
    observation = session.observation
    assert observation.fresh and observation.session_epoch_matches
    assert observation.evidence_epoch_matches and observation.evidence_release == RELEASE
    # The authority head is fenced after the read.
    assert world.fences == ["head"]
    record = _record()
    _authorize(record, session=replace(session, authority_head="original"))
    assert record["state"] == "active"


def test_operator_returns_a_foreign_route_for_the_caller_to_refuse():
    operator, _world = _sql_operator(routes=[_route(holder="other-host")])
    session = operator.session_evidence("frame", "host", expected_revision="head")
    with pytest.raises(ValueError, match="session route holder_identity$"):
        _authorize(_record(), session=replace(session, authority_head="original"))


def test_operator_reports_another_epochs_evidence_and_session():
    stale = list(ROW)
    stale[1] = stale[3] = 8  # the session and evidence rows still name the old epoch
    stale[14] = 0
    operator, _world = _sql_operator(row=tuple(stale))
    session = operator.session_evidence("frame", "host", expected_revision="head")
    assert not session.observation.session_epoch_matches
    assert not session.observation.evidence_epoch_matches and not session.observation.fresh


@pytest.mark.parametrize(
    "overrides", [dict(routes=[]), dict(routes=[_route(epoch=8)]), dict(tables=set())]
)
def test_operator_finds_no_session_for_a_legacy_or_unrouted_incarnation(overrides):
    operator, world = _sql_operator(**overrides)
    assert operator.session_evidence("frame", "host", expected_revision="head") is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (dict(routes=[_route(), _route(holder="other-host")]), "session route ambiguous"),
        (dict(tables={TABLES[0]}), "half-provisioned"),
        (dict(head="moved"), "changed before observation"),
    ],
)
def test_operator_refuses_an_ambiguous_or_moving_session_read(overrides, message):
    from beadhive.hq_sql_operator import SqlOperatorError

    operator, _world = _sql_operator(**overrides)
    with pytest.raises(SqlOperatorError, match=message):
        operator.session_evidence("frame", "host", expected_revision="head")
