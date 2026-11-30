"""``rebind --frame`` on the direct-SQL route with ``BH_HQ_REBIND_SQL_ONLY_FLEET=1`` keeps the
frame on its provisioned principal (bh-hdx4c7; follow-up to bh-vjfwrc).

``sql_principal`` hashes ``config_revision``, so a frame rebind changes the name the grant
DERIVES. On hq-service (``hq.route: api``) that name is the route key and hq-service carries the
route (Option B, bh-hq-c9s). bh's own SQL readers never re-derive it after admission: the frame
logs in as the account provisioned for it, its registry row is found by that authenticated
account, and the row is matched to the grant by incarnation (frame, holder, instance, epoch,
key). hq-service fronts the same registry, though, so the SQL route still refuses a
principal-changing frame rebind unless the operator asserts an SQL-only fleet.

Proved against an owned TLS Dolt server (never a live HQ):

* without the opt-in the rebind is refused and nothing is published;
* with it the rebind publishes, and the frame renews its session row and reads eligibility on
  its provisioned principal, whose account, registry row and tables did not move;
* a re-run (the repair path for a grant an earlier rebind already moved) publishes and changes
  nothing the frame depends on;
* ``release-upgrade check``'s route description names the registered principal of a rebound
  frame, not the derived one;
* the provisioning restore floor still refuses triggers for a rebound frame's registered
  incarnation, though its derived name no longer names it.

The authority/config provider seam is faked as in ``test_hq_sql_session_int``'s rotation test;
every principal-keyed object is real SQL.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from tests.test_hq_sql_session_int import (
    DB,
    RELEASE,
    REPORT,
    _frame,
    _provisioned,
    _server,
    _sql,
)

from beadhive import hq_authority_enforce, hq_sql_runtime
from beadhive.hq_control_plane import ControlPlaneError, SqlControlPlane
from beadhive.hq_rebind_principal import principal_of
from beadhive.hq_sql_runtime import SqlRuntimeAuthority
from beadhive.hq_sql_runtime_schema import evidence_table, session_table
from beadhive.hq_sql_session import EvidenceReport, SessionRenewer, publish_evidence
from beadhive.hq_sql_session_provision import provision_incarnation

pytestmark = [pytest.mark.integration, pytest.mark.dolt_server]

FRAME, HOST, INSTANCE, SIGNER, EPOCH = "frame-0", "host-0", "vm-0", "SHA256:0", 1
ADMITTED, TARGET = "rev-admitted", "rev-policy-2"
NOW = 1_791_400_000.0


def _authority(revision: str) -> dict:
    return {
        "frame_id": FRAME,
        "holder_identity": HOST,
        "instance_ref": INSTANCE,
        "key_fingerprint": SIGNER,
        "epoch": EPOCH,
        "audience": "fixture",
        "config_revision": revision,
        "candidate_expires_at": None,
    }


def _state(revision: str) -> dict:
    caps = {
        "isolation": "kvm",
        "trust_zone": "self-hosted",
        "arch": "x86_64",
        "harnesses": ["codex"],
        "max_sessions": 2,
    }
    record = {
        "authority": _authority(revision),
        "state": "active",
        "cordoned": False,
        "public_key": "provider-verified",
        "desired": {
            "declared": True,
            "release": {"id": "fixture", "digest": RELEASE},
            "profile": "fixture",
            "caps": caps,
        },
    }
    return {
        "revision": 7,
        "issued_at": NOW - 100,
        "expires_at": 4102444800,
        "frames": {FRAME: {"active": record, "candidate": None, "epoch_floor": EPOCH}},
    }


class Authority:
    """The committed authority both seats read: the operator's load/publish and the frame's
    verified read. The operator's CAS (``expected``) is checked as the real writer does."""

    def __init__(self, state):
        self.state, self.head, self.published = state, 1, 0

    def load(self, *, deadline=None):
        return f"head-{self.head}", json.loads(json.dumps(self.state)), (), {}

    def publish(self, state, *, expected_revision, operator_key, deadline=None):
        assert expected_revision == f"head-{self.head}"
        self.state, self.head, self.published = state, self.head + 1, self.published + 1
        return f"head-{self.head}"


@pytest.fixture
def signed(monkeypatch):
    """Signed mode: eligibility then compares the grant's revision with the hive policy."""
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "signed")
    monkeypatch.delenv("BH_HQ_REBIND_SQL_ONLY_FLEET", raising=False)
    hq_authority_enforce.reset_cache()
    yield
    hq_authority_enforce.reset_cache()


def _planes(monkeypatch, tmp_path, port, principal, authority):
    """The operator plane (rebind) and the frame plane (eligibility) over one authority."""
    policies = {"bh": {"config_revision": TARGET, "valid_until": 4102444800}}
    monkeypatch.setattr(
        "beadhive.hq_hive_policy.project_hive_policies",
        lambda snapshot, *, valid_until, now: policies,
    )
    operator = SqlControlPlane({}, clock=lambda: NOW)
    monkeypatch.setattr(operator, "_operator", lambda: authority)
    monkeypatch.setattr(operator, "_operator_deadline", lambda: 0.0)
    monkeypatch.setattr(
        operator, "config_store", lambda **_k: SimpleNamespace(load_snapshot=lambda: "snapshot")
    )

    runtime = SqlRuntimeAuthority({"runtime": {"user": principal, "database": DB}}, broker=object())
    monkeypatch.setattr(
        runtime,
        "_open",
        lambda deadline=None: (
            _frame(port, tmp_path, principal),
            deadline or time.monotonic() + 30,
        ),
    )
    monkeypatch.setattr(
        runtime, "verified_state_at", lambda *a, **k: (authority.load()[1], (), policies)
    )
    monkeypatch.setattr(
        runtime, "bound_config_at", lambda *a, **k: (SimpleNamespace(beadyard_id=None), "config")
    )
    monkeypatch.setattr(hq_sql_runtime, "project_hive_policies", lambda *a, **k: policies)
    for fence in ("fresh_runtime_head_fence", "fresh_config_head_fence"):
        monkeypatch.setattr(runtime, fence, lambda *a, **k: None)
    frame = SqlControlPlane({})
    monkeypatch.setattr(frame, "_runtime_authority", lambda: runtime)
    return operator, frame


def _manifest():
    return SimpleNamespace(
        frame_id=FRAME, host_id=HOST, instance_ref=INSTANCE, beadyard_id=None, release=None
    )


def _registry(root):
    return _sql(root, "SELECT principal, epoch, inbox_table FROM hq_principal_registry")


def _renews(port, tmp_path, principal):
    """One real session renewal as the frame's own account; returns the route it resolved."""
    renewer = SessionRenewer(lambda: _frame(port, tmp_path, principal), database=DB)
    route = renewer.tick()
    assert renewer.renewals == 1
    return route


def _live(port, tmp_path, principal):
    publish_evidence(
        _frame(port, tmp_path, principal),
        EvidenceReport(EPOCH, "fixture", RELEASE, "fixture", "conformant", REPORT),
        database=DB,
    )
    _renews(port, tmp_path, principal)


def test_sql_rebind_frame_then_renew_succeeds_on_the_provisioned_principal(
    tmp_path, monkeypatch, signed
):
    # The frame was admitted on ADMITTED: its account, registry row and tables carry the
    # principal that grant derived. The hive policy has since moved to TARGET.
    principal = principal_of(_authority(ADMITTED))
    authority = Authority(_state(ADMITTED))
    with _server(tmp_path) as port:
        root = _provisioned(port, frames=((principal, EPOCH),))
        _live(port, tmp_path, principal)
        operator, frame = _planes(monkeypatch, tmp_path, port, principal, authority)
        registry = _registry(root)
        assert registry == ((principal, EPOCH, session_table(principal, EPOCH)),)

        # Before the rebind the grant is on the old revision: eligibility refuses it.
        with pytest.raises(ControlPlaneError, match="differs from current grant"):
            frame.read_eligibility(_manifest())

        # Without the opt-in the SQL route cannot know hq-service does not serve this frame.
        with pytest.raises(ControlPlaneError, match="rebind_would_orphan_route") as refused:
            operator.renew(expected="head-1", operator_key="k", frame=FRAME)
        assert "BH_HQ_REBIND_SQL_ONLY_FLEET=1" in str(refused.value)
        assert "hq.route: api operator host" in str(refused.value)
        assert authority.published == 0
        assert _renews(port, tmp_path, principal).principal == principal

        head = operator.renew(expected="head-1", operator_key="k", frame=FRAME, sql_only_fleet=True)
        assert (head, authority.published) == ("head-2", 1)
        rebound = authority.state["frames"][FRAME]["active"]["authority"]
        assert rebound == _authority(TARGET)
        # The name the grant derives moved; nothing keyed by the provisioned one had to.
        assert principal_of(rebound) != principal
        assert _registry(root) == registry

        route = _renews(port, tmp_path, principal)
        assert (route.principal, route.epoch) == (principal, EPOCH)
        assert route.session == session_table(principal, EPOCH)
        _head, desired, observation = frame.read_eligibility(_manifest())
        assert desired["authority"]["config_revision"] == TARGET
        assert observation.fresh and observation.verified
        assert observation.session_table == session_table(principal, EPOCH)
        assert observation.evidence_table == evidence_table(principal, EPOCH)
        assert observation.conformance_pass and observation.session_epoch_matches
        root.close()


def test_rerunning_the_sql_frame_rebind_repairs_a_grant_an_earlier_rebind_moved(
    tmp_path, monkeypatch, signed
):
    """The repair path: a grant an earlier rebind already moved to TARGET (bh before 0.42.3
    published SQL frame rebinds unguarded). Re-running the rebind publishes, moves nothing
    else, and the frame still renews and is eligible on the principal it was provisioned
    under."""
    principal = principal_of(_authority(ADMITTED))
    authority = Authority(_state(TARGET))
    with _server(tmp_path) as port:
        root = _provisioned(port, frames=((principal, EPOCH),))
        _live(port, tmp_path, principal)
        operator, frame = _planes(monkeypatch, tmp_path, port, principal, authority)
        registry = _registry(root)
        assert frame.read_eligibility(_manifest())[2].fresh

        for expected, head in (("head-1", "head-2"), ("head-2", "head-3")):
            assert operator.renew(expected=expected, operator_key="k", frame=FRAME) == head
            assert authority.state["frames"][FRAME]["active"]["authority"] == _authority(TARGET)
            assert _registry(root) == registry
            assert _renews(port, tmp_path, principal).principal == principal
            _head, desired, observation = frame.read_eligibility(_manifest())
            assert desired["authority"]["config_revision"] == TARGET
            assert observation.fresh
        root.close()


def test_release_upgrade_check_names_the_registered_principal_of_a_rebound_frame(
    tmp_path, monkeypatch
):
    """Finding 2: after a SQL frame rebind the grant derives another name; the check's route
    description must still name (and find provisioned) the incarnation's registered one."""
    from beadhive.hq_sql_operator import SqlRuntimeOperator

    principal = principal_of(_authority(ADMITTED))
    rebound = _authority(TARGET)
    derived = principal_of(rebound)
    with _server(tmp_path) as port:
        root = _provisioned(port, frames=((principal, EPOCH),))
        operator = SqlRuntimeOperator.__new__(SqlRuntimeOperator)
        monkeypatch.setattr(
            operator,
            "_open",
            lambda deadline=None: (_root_db(port), deadline or time.monotonic() + 30),
            raising=False,
        )
        monkeypatch.setattr(operator, "_identity", lambda sql: None, raising=False)

        stale = operator.describe_release_route(derived, EPOCH, FRAME)
        assert stale["principal"] == derived and not stale["provisioned"]

        described = operator.describe_release_route(derived, EPOCH, FRAME, incarnation=rebound)
        assert described["principal"] == principal
        assert described["provisioned"] and described["route"] == "session"
        assert described["session_table"] == session_table(principal, EPOCH)

        # Another holder's incarnation does not borrow this frame's registry row.
        other = {**rebound, "holder_identity": "host-9"}
        assert (
            operator.describe_release_route(derived, EPOCH, FRAME, incarnation=other)["principal"]
            == derived
        )
        root.close()


def test_release_upgrade_check_reports_ambiguous_registered_principals(tmp_path, monkeypatch):
    """Two registry rows match one incarnation: keep the derived-principal fallback, but name
    the candidates in an additive field (bh-witi14)."""
    from beadhive.hq_sql_operator import SqlRuntimeOperator

    principal = principal_of(_authority(ADMITTED))
    rebound = _authority(TARGET)
    derived = principal_of(rebound)
    twin = principal_of({**_authority(ADMITTED), "audience": "twin"})
    assert len({principal, twin, derived}) == 3
    with _server(tmp_path) as port:
        root = _provisioned(port, frames=((principal, EPOCH), (twin, EPOCH)))
        operator = SqlRuntimeOperator.__new__(SqlRuntimeOperator)
        monkeypatch.setattr(
            operator,
            "_open",
            lambda deadline=None: (_root_db(port), deadline or time.monotonic() + 30),
            raising=False,
        )
        monkeypatch.setattr(operator, "_identity", lambda sql: None, raising=False)
        # The schema's UNIQUE incarnation key normally forbids this; a registry that lacks it
        # (hand-edited or pre-constraint) is what the ambiguity guard is for.
        _sql(root, "ALTER TABLE hq_principal_registry DROP INDEX incarnation")
        # Make the twin row match the same incarnation (same frame, holder, instance, key).
        _sql(
            root,
            "UPDATE hq_principal_registry SET frame_id=%s, holder_identity=%s, "
            "instance_ref=%s, signer_fingerprint=%s WHERE principal=%s",
            (FRAME, HOST, INSTANCE, SIGNER, twin),
        )
        _sql(root, "CALL DOLT_ADD('hq_principal_registry')")
        _sql(root, "CALL DOLT_COMMIT('-m','twin row')")

        described = operator.describe_release_route(derived, EPOCH, FRAME, incarnation=rebound)
        assert described["principal"] == derived  # safe fallback kept
        assert described["ambiguous_registered_principals"] == sorted({principal, twin})
        root.close()


def test_provisioning_floor_refuses_a_rebound_frames_registered_incarnation(tmp_path):
    """Finding 3: the floor's ``reserved`` set holds the names grants derive now, which after
    a SQL frame rebind no longer include the frame's provisioned principal. The registry check
    still refuses new triggers for that registered incarnation; an unregistered principal at
    the same epoch passes, so the refusal is the registry's."""
    from beadhive.hq_sql_runtime import SqlRuntimeError

    other = principal_of({**_authority(ADMITTED), "frame_id": "frame-x"})
    provisioned = principal_of(_authority(ADMITTED))
    derived = principal_of(_authority(TARGET))
    fresh = principal_of({**_authority(ADMITTED), "instance_ref": "vm-new"})
    reserved = {(derived, EPOCH)}
    with _server(tmp_path) as port:
        root = _provisioned(port, frames=((other, EPOCH),))

        def provision(principal, register):
            if register:
                _sql(
                    root,
                    "INSERT INTO hq_principal_registry VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (
                        principal,
                        "frame-r",
                        "host-r",
                        "vm-r",
                        EPOCH,
                        session_table(principal, EPOCH),
                        SIGNER,
                    ),
                )
                _sql(root, "CALL DOLT_ADD('hq_principal_registry')")
                _sql(root, "CALL DOLT_COMMIT('-m','register rebound frame')")
            before = _sql(root, "SELECT DOLT_HASHOF('HEAD')")[0][0]
            with root.cursor() as cursor:
                provision_incarnation(
                    cursor,
                    principal,
                    EPOCH,
                    frame_address="127.0.0.1",
                    password="fixture-only",
                    database=DB,
                )
            after = _sql(root, "SELECT DOLT_HASHOF('HEAD')")[0][0]
            with root.cursor() as cursor:
                SqlRuntimeAuthority._check_provisioning_commit(
                    cursor,
                    before,
                    after,
                    epochs={EPOCH},
                    reserved=reserved,
                    known=frozenset({derived}),
                )

        with pytest.raises(SqlRuntimeError, match="already registered incarnation"):
            provision(provisioned, register=True)
        provision(fresh, register=False)  # not registered: the same check passes
        root.close()


def _root_db(port):
    from tests.test_hq_sql_session_int import _root

    return _root(port, DB)
