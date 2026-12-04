"""A SQL-route host shows other frames by their hq-service liveness rows (bh-gq3um).

``bh host list`` on a SQL-route host observed every frame through its OWN principal's composite,
so each other frame failed the identity check and showed stale with no LAST_SEEN. Frames that
renew through hq-service are now judged on ``hq_live_incarnations`` against
``hq_live_liveness_policy``, read AS OF the verified authority head through the SELECT the frame
already holds. The SQL connection is a statement-level fake; every clock is pinned (no sleeps).
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from beadhive import host_cli, host_heartbeat
from beadhive.hq_control_plane import ControlPlaneError, SqlControlPlane
from beadhive.hq_sql_peer_liveness import judge
from beadhive.hq_sql_runtime import (
    SIGNED_LIVENESS_SKEW_SECONDS,
    SqlRuntimeAuthority,
    SqlRuntimeError,
)
from beadhive.hq_sql_runtime_schema import inbox_table, session_table

NOW = 1_800_000_000.0
POLICY = (300, 900)
SIGNER = "SHA256:" + "k" * 43


# ---- the freshness rule (mirrors hq-service store/liveness.go judge) -------------------------


@pytest.mark.parametrize(
    ("age", "status", "fresh"),
    [
        (0.0, "fresh", True),
        (299.999, "fresh", True),
        (300.0, "stale", False),  # an age equal to the TTL is stale
        (86_400.0, "stale", False),
        (-SIGNED_LIVENESS_SKEW_SECONDS, "fresh", True),  # reader clock behind: skew tolerated
        (-SIGNED_LIVENESS_SKEW_SECONDS - 1, "stale", False),  # a stamp further in the future
    ],
)
def test_judge_is_fresh_strictly_inside_the_session_ttl(age, status, fresh):
    seen = judge((NOW - age, None, "unmeasured"), POLICY, now=NOW, principal="frame_b", epoch=2)
    assert (seen.status, seen.fresh) == (status, fresh)
    assert seen.carrier == "session" and seen.age_basis == "hq-service-liveness-row"
    assert seen.renewed_at == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - age))
    assert seen.session_ttl_s == 300 and seen.lease is None and seen.verified


def test_judge_never_renewed_is_missing():
    seen = judge((None, None, "unmeasured"), POLICY, now=NOW, principal="frame_b", epoch=2)
    assert (seen.status, seen.fresh, seen.renewed_at, seen.age_seconds) == (
        "missing",
        False,
        "",
        None,
    )


@pytest.mark.parametrize("policy", [None, (0, 900), (604_801, 900), ("300", 900)])
def test_judge_refuses_an_absent_or_out_of_range_policy(policy):
    with pytest.raises(SqlRuntimeError, match="policy unavailable|TTL"):
        judge((NOW, None, "x"), policy, now=NOW, principal="frame_b", epoch=2)


# ---- the read: AS OF the verified head, through the frame's own binding ------------------------


def _record(frame, holder, instance, *, state="active", epoch=2):
    return {
        "authority": {
            "frame_id": frame,
            "holder_identity": holder,
            "instance_ref": instance,
            "key_fingerprint": SIGNER,
            "epoch": epoch,
            "audience": "fleet",
            "config_revision": "v1",
            "beadyard_id": "yard",
        },
        "public_key": "unused",
        "state": state,
        "cordoned": False,
        "desired": {},
    }


class _Cursor:
    def __init__(self, world):
        self.world, self.rows = world, []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        world = self.world
        world.statements.append((sql, params))
        if sql.startswith("SELECT CURRENT_USER"):
            self.rows = [("frame_a@10.0.0.5", "rt", "main", "2.3.5")]
        elif sql.startswith("SELECT DOLT_HASHOF"):
            self.rows = [("head",)]
        elif "FROM hq_principal_registry" in sql:
            self.rows = [row for row in world.registry if row[1] == params[1]]
        elif "information_schema.tables" in sql:
            self.rows = [(name,) for name in params if name in world.tables]
        elif "FROM hq_live_incarnations" in sql:
            self.rows = [world.live[params]] if params in world.live else []
        elif "FROM hq_live_liveness_policy" in sql:
            self.rows = [world.policy] if world.policy else []
        elif sql.startswith("START TRANSACTION"):
            self.rows = []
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
        self.world.rollbacks += 1

    def close(self):
        pass


def _world(monkeypatch, *, renewed_at=NOW - 20, tables=None):
    frames = {
        "frame-a": {"active": _record("frame-a", "host-a", "vm-a", epoch=1), "candidate": None},
        "frame-b": {"active": _record("frame-b", "host-b", "vm-b"), "candidate": None},
    }
    world = SimpleNamespace(
        state={"frames": frames, "expires_at": 1e12},
        registry=[
            ("frame_a", "frame-a", "host-a", "vm-a", 1, inbox_table("frame_a", 1), SIGNER),
            ("frame_b", "frame-b", "host-b", "vm-b", 2, session_table("frame_b", 2), SIGNER),
        ],
        tables={"hq_live_incarnations", "hq_live_liveness_policy"} if tables is None else tables,
        live={("frame_b", 2): (renewed_at, NOW - 60, "conformant")},
        policy=POLICY,
        statements=[],
        fences=[],
        rollbacks=0,
    )
    authority = SqlRuntimeAuthority(
        {"runtime": {"user": "frame_a", "database": "rt"}}, broker=object(), clock=lambda: NOW
    )
    monkeypatch.setattr(
        authority, "_open", lambda deadline=None: (_Connection(world), time.monotonic() + 30)
    )
    monkeypatch.setattr(
        authority, "verified_state_at", lambda *a, **k: (world.state, ("b", "g", "c"), {})
    )
    monkeypatch.setattr(
        authority, "fresh_runtime_head_fence", lambda head, **k: world.fences.append(head)
    )
    return authority, world


def test_peer_read_returns_the_peers_route_and_hq_service_rows(monkeypatch):
    authority, world = _world(monkeypatch)
    route, slot, record, live, policy = authority.read_peer_liveness("frame-b", "host-b", "vm-b")
    assert (route.principal, route.epoch, slot) == ("frame_b", 2, "active")
    assert record is world.state["frames"]["frame-b"]["active"]
    assert live == (NOW - 20, NOW - 60, "conformant") and policy == POLICY
    # The registry is read AS OF the verified head, and the head is fenced afterwards.
    assert any(
        "FROM hq_principal_registry AS OF" in sql and params == ("head", "frame-b")
        for sql, params in world.statements
    )
    assert world.fences == ["head"]
    # Reads only: nothing is written.
    assert not any(
        sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CALL"))
        for sql, _ in world.statements
    )


def test_own_incarnation_is_left_to_the_eligibility_composite(monkeypatch):
    authority, world = _world(monkeypatch)
    assert authority.read_peer_liveness("frame-a", "host-a", "vm-a") is None
    assert not any("hq_live_incarnations" in sql for sql, _ in world.statements)


def test_absent_hq_service_tables_read_as_no_rows(monkeypatch):
    authority, _world_absent = _world(monkeypatch, tables=set())
    *_rest, live, policy = authority.read_peer_liveness("frame-b", "host-b", "vm-b")
    assert live is None and policy is None


@pytest.mark.parametrize(
    ("frame", "holder", "instance"),
    [("frame-b", "host-x", "vm-b"), ("frame-b", "host-b", "vm-x"), ("frame-z", "host-b", "vm-b")],
)
def test_a_manifest_without_a_current_grant_is_refused(monkeypatch, frame, holder, instance):
    authority, _world_refused = _world(monkeypatch)
    with pytest.raises(SqlRuntimeError, match="no current grant"):
        authority.read_peer_liveness(frame, holder, instance)


def test_retired_or_unrouted_grant_is_refused(monkeypatch):
    authority, world = _world(monkeypatch)
    world.state["frames"]["frame-b"]["active"]["state"] = "retired"
    with pytest.raises(SqlRuntimeError, match="no current grant"):
        authority.read_peer_liveness("frame-b", "host-b", "vm-b")
    authority, world = _world(monkeypatch)
    world.registry[1] = (*world.registry[1][:6], "SHA256:other")  # registry key differs
    with pytest.raises(SqlRuntimeError, match="registry route"):
        authority.read_peer_liveness("frame-b", "host-b", "vm-b")


# ---- the plane and host list -------------------------------------------------------------


def _manifest(frame, host, instance, *, beadyard="yard"):
    return SimpleNamespace(
        frame_id=frame,
        host_id=host,
        instance_ref=instance,
        beadyard_id=beadyard,
        label=host,
        role="frame",
        state="active",
        release=None,
        capabilities=None,
    )


def _plane(monkeypatch, authority):
    plane = SqlControlPlane({}, clock=lambda: NOW)
    monkeypatch.setattr(plane, "_runtime_authority", lambda: authority)
    return plane


def test_plane_observes_a_peer_by_its_hq_service_row(monkeypatch):
    authority, _world_fresh = _world(monkeypatch, renewed_at=NOW - 20)
    plane = _plane(monkeypatch, authority)
    seen = plane.observe(_manifest("frame-b", "host-b", "vm-b"))
    assert seen.fresh and seen.status == "fresh" and seen.age_seconds == 20
    assert seen.renewed_at == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
    # The pinned clock decides: the same row is stale once the TTL has passed.
    stale = plane.observe(_manifest("frame-b", "host-b", "vm-b"), now=NOW + 300)
    assert not stale.fresh and stale.status == "stale" and stale.renewed_at == seen.renewed_at


def test_plane_keeps_the_eligibility_composite_for_its_own_frame(monkeypatch):
    authority, _world_own = _world(monkeypatch)
    plane = _plane(monkeypatch, authority)
    own = object()
    monkeypatch.setattr(plane, "read_eligibility", lambda manifest, now=None: ("h", {}, own))
    assert plane.observe(_manifest("frame-a", "host-a", "vm-a")) is own


def test_peer_without_an_hq_service_row_or_from_another_beadyard_is_unavailable(monkeypatch):
    authority, world = _world(monkeypatch)
    world.live.clear()
    plane = _plane(monkeypatch, authority)
    with pytest.raises(ControlPlaneError, match="no hq-service liveness row"):
        plane.observe(_manifest("frame-b", "host-b", "vm-b"))
    authority, _world_yard = _world(monkeypatch)
    plane = _plane(monkeypatch, authority)
    with pytest.raises(ControlPlaneError, match="different beadyard"):
        plane.observe(_manifest("frame-b", "host-b", "vm-b", beadyard="other"))
    authority, world = _world(monkeypatch)
    world.policy = None
    with pytest.raises(ControlPlaneError, match="policy unavailable"):
        _plane(monkeypatch, authority).observe(_manifest("frame-b", "host-b", "vm-b"))


def test_host_list_shows_peers_fresh_with_last_seen(monkeypatch, tmp_path):
    authority, world = _world(monkeypatch, renewed_at=NOW - 20)
    world.state["frames"]["frame-c"] = {
        "active": _record("frame-c", "host-c", "vm-c", epoch=4),
        "candidate": None,
    }
    world.registry.append(
        ("frame_c", "frame-c", "host-c", "vm-c", 4, session_table("frame_c", 4), SIGNER)
    )
    world.live[("frame_c", 4)] = (NOW - 3600, None, "unmeasured")
    plane = _plane(monkeypatch, authority)
    manifests = [
        (_manifest("frame-b", "host-b", "vm-b"), tmp_path / "b.yaml"),
        (_manifest("frame-c", "host-c", "vm-c"), tmp_path / "c.yaml"),
    ]
    monkeypatch.setattr(host_cli, "iter_manifests", lambda _root: manifests)
    monkeypatch.setattr(host_heartbeat, "control_plane", lambda _hq: plane)
    monkeypatch.setattr(host_cli, "time", SimpleNamespace(time=lambda: NOW))
    fresh, stale = host_cli.list_payload(tmp_path, cfg={})
    assert fresh["stale"] == "" and fresh["heartbeat_status"] == "fresh"
    assert fresh["last_seen"] == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
    assert fresh["liveness_source"] == "session-row"
    assert fresh["heartbeat_age_basis"] == "hq-service-liveness-row"
    assert stale["stale"] == "stale" and stale["heartbeat_status"] == "stale"
    assert stale["last_seen"] == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 3600))
