"""Admission and hive lease adoption judge the release a frame runs (bh-qe7a5u).

A frame's signed registration is immutable for its incarnation, so after an in-place upgrade it
still names the release the frame registered on (the factory's reads 0.29.1 while it runs
0.53.x). Ordinary admit (SQL and Git), the SQL receiver's bound adoption and the Git receive
guard used to compare that registration release with the grant exactly and so refused every
upgraded frame. Each now judges the verified heartbeat's measured release against the grant and
accepts a registration release that equals it or is a strictly older plain version; a downgrade,
an unordered id or a missing (unmeasured) release is still refused.

Every store here is an in-memory fake with an injected clock; nothing touches a real HQ.
"""

from __future__ import annotations

import copy
import hashlib
from types import SimpleNamespace

import pytest
from tests.test_emergency_sql_receiver import NOW
from tests.test_emergency_sql_receiver import world as world  # noqa: F401 - fixture by name

from beadhive import hosts
from beadhive import hq_authority_guard as guard
from beadhive.host_heartbeat_core import HeartbeatLease
from beadhive.host_lease_contracts import now_stamp
from beadhive.hq_control_plane import ControlPlaneError, GitControlPlane, SqlControlPlane
from beadhive.hq_framelease_contracts import DOMAIN_V2
from beadhive.hq_sql_receiver import ReceiverError, SqlTrustedReceiver
from beadhive.hq_sql_signatures import canonical

OLD = {"id": "0.29.1", "digest": "sha256:" + "1" * 64}
RUNNING = {"id": "0.53.1", "digest": "sha256:" + "2" * 64}
NEWER = {"id": "0.54.0", "digest": "sha256:" + "3" * 64}
YARD = "12345678-1234-4234-8234-123456789abc"
CAPS = {
    "isolation": "kvm",
    "trust_zone": "self-hosted",
    "arch": "x86_64",
    "harnesses": ["codex"],
    "max_sessions": 2,
}
CLOCK = 1_000_000.0


# ---- the rule ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("registered", "running", "ok"),
    [
        pytest.param(RUNNING, RUNNING, True, id="same-release"),
        pytest.param(OLD, RUNNING, True, id="upgraded-since-registration"),
        pytest.param({"id": "0.53.0", "digest": OLD["digest"]}, RUNNING, True, id="patch-upgrade"),
        pytest.param(NEWER, RUNNING, False, id="downgrade"),
        pytest.param({**RUNNING, "digest": OLD["digest"]}, RUNNING, False, id="same-id-new-digest"),
        pytest.param({"id": "0.53.1.0", "digest": OLD["digest"]}, RUNNING, False, id="equal-order"),
        pytest.param({"id": "0.29.1rc1", "digest": OLD["digest"]}, RUNNING, False, id="prerelease"),
        pytest.param({"id": "release", "digest": OLD["digest"]}, RUNNING, False, id="unordered"),
        pytest.param(
            OLD, {"id": "next", "digest": RUNNING["digest"]}, False, id="running-unordered"
        ),
        pytest.param(None, RUNNING, False, id="registration-without-release"),
        pytest.param({"id": "0.29.1", "digest": ""}, RUNNING, False, id="registration-unmeasured"),
        pytest.param(OLD, None, False, id="no-running-release"),
        pytest.param(OLD, {"id": "0.53.1", "digest": ""}, False, id="running-unmeasured"),
    ],
)
def test_registration_release_may_lag_the_running_release_never_lead_it(registered, running, ok):
    assert guard.registration_release_current(registered, running) is ok


# ---- shared evidence ---------------------------------------------------------------------------


def _manifest(release):
    return hosts.HostManifest(
        host_id="host",
        frame_id="frame",
        state="active",
        release=release,
        capabilities=CAPS,
        instance_ref="vm",
        label="fixture",
        os="linux",
        arch="x86_64",
        role="executor",
        identity={"kind": "none"},
        beadyard_id=YARD,
    )


def _beat(release, *, seq=1, at=CLOCK - 10):
    return HeartbeatLease(
        domain=DOMAIN_V2,
        beadyard_id=YARD,
        frame_id="frame",
        holderIdentity="host",
        instance_ref="vm",
        key_id="key",
        epoch=9,
        audience="fleet",
        config_revision="config",
        seq=seq,
        renewTime=now_stamp(at),
        release=release,
        state_seen="pending",
        conformance={
            "profile": "profile",
            "status": "conformant",
            "checks": [{"id": "required", "status": "pass"}],
        },
        report_digest="sha256:" + "9" * 64,
    )


def _candidate(desired_release=RUNNING):
    return {
        "authority": {
            "holder_identity": "host",
            "instance_ref": "vm",
            "key_fingerprint": "key",
            "epoch": 9,
            "audience": "fleet",
            "config_revision": "config",
            "candidate_expires_at": CLOCK + 3600,
            "beadyard_id": YARD,
        },
        "desired": {
            "declared": True,
            "release": dict(desired_release),
            "caps": dict(CAPS),
            "profile": "profile",
        },
        "state": "pending",
        "cordoned": False,
    }


def _state(record):
    return {
        "frames": {"frame": {"active": None, "candidate": record, "retired": []}},
        "expires_at": CLOCK + 86400,
        "issued_at": CLOCK - 100,
        "revision": 1,
    }


ADMIT = {
    "expected_host_id": "host",
    "operator_key": "operator",
    "confirm": True,
}


# ---- SQL ordinary admit ------------------------------------------------------------------------


def _sql_plane(registration, beats, *, desired_release=RUNNING):
    class Operator:
        head = "original"
        state = _state(_candidate(desired_release))
        published = 0

        def load(self, **kwargs):
            return self.head, copy.deepcopy(self.state), None, {}

        def evidence(self, *args, **kwargs):
            receipts = [
                (beat.seq, "signed", CLOCK - 10 * index, beat)
                for index, beat in enumerate(reversed(beats))
            ]
            return None, registration, receipts

        def publish(self, state, *, operator_key, expected_revision, **kwargs):
            if operator_key != "operator" or expected_revision != self.head:
                raise ControlPlaneError("operator permission/CAS denied")
            self.published += 1
            self.state, self.head = state, "new-revision"

    operator = Operator()
    plane = SqlControlPlane.__new__(SqlControlPlane)
    plane.clock = lambda: CLOCK
    plane._operator = lambda: operator
    plane._operator_deadline = lambda: 1e18
    return plane, operator


def _beats(release):
    return [_beat(release, seq=seq) for seq in (1, 2, 3)]


def _sql_admit(plane, release_digest):
    return plane.lifecycle(
        "admit", "frame", "apply", expected="original", expected_release=release_digest, **ADMIT
    )


def test_sql_admit_accepts_a_frame_upgraded_since_it_registered():
    plane, operator = _sql_plane(_manifest(OLD), _beats(RUNNING))
    plan = plane.lifecycle("admit", "frame", "plan")
    assert plan["release"] == RUNNING["digest"]
    assert plan["registration_release"] == OLD["digest"]
    result = _sql_admit(plane, plan["release"])
    assert operator.published == 1
    assert result["state"] == "active"


@pytest.mark.parametrize(
    "registered",
    [
        pytest.param(NEWER, id="downgrade"),
        pytest.param({**RUNNING, "digest": OLD["digest"]}, id="same-id-new-digest"),
    ],
)
def test_sql_admit_refuses_a_registration_that_leads_the_running_release(registered):
    plane, operator = _sql_plane(_manifest(registered), _beats(RUNNING))
    with pytest.raises(ControlPlaneError, match="admit release mismatch: the registration names"):
        _sql_admit(plane, RUNNING["digest"])
    assert operator.published == 0


def test_sql_admit_refuses_a_registration_without_a_release():
    plane, operator = _sql_plane(_manifest(None), _beats(RUNNING))
    with pytest.raises(ControlPlaneError, match="admit release mismatch"):
        _sql_admit(plane, RUNNING["digest"])
    assert operator.published == 0


def test_sql_admit_refuses_an_unmeasured_running_release():
    """No verified heartbeat: nothing measured the running release, so nothing is admitted."""
    plane, operator = _sql_plane(_manifest(OLD), [])
    with pytest.raises(ControlPlaneError):
        _sql_admit(plane, "")
    assert operator.published == 0


@pytest.mark.parametrize("registered", [OLD, RUNNING], ids=["old-registration", "current"])
def test_sql_admit_keeps_refusing_a_running_release_the_grant_does_not_name(registered):
    """Regression pin: the running release must still be exactly the grant's."""
    plane, operator = _sql_plane(_manifest(registered), _beats(NEWER))
    with pytest.raises(ControlPlaneError, match="admit release mismatch: the frame runs") as no:
        _sql_admit(plane, NEWER["digest"])
    assert NEWER["digest"] in str(no.value) and RUNNING["digest"] in str(no.value)
    assert operator.published == 0


# ---- Git ordinary admit ------------------------------------------------------------------------


def _git_plane(registration, beat, monkeypatch):
    from beadhive import hq_control_plane

    record = _candidate()
    record["receipt"] = {
        "lease": beat.model_dump(mode="json", exclude_none=True) if beat else None,
        "sha": "beat-sha",
        "first_seen": CLOCK - 30,
        "consecutive": 3,
        "registration": (
            registration.model_dump(mode="json", exclude_none=True) if registration else None
        ),
    }
    holder = SimpleNamespace(sha="original", state=_state(record), writes=0)

    plane = GitControlPlane.__new__(GitControlPlane)
    plane.clock = lambda: CLOCK
    plane.hq_dir = "unused"
    plane._operator_read = lambda: (holder.sha, copy.deepcopy(holder.state), {"client": {}})
    plane._remote = lambda policy: "remote"

    def write(state, expected, operator_key, **kwargs):
        if operator_key != "operator" or expected != holder.sha:
            raise ControlPlaneError("operator permission/CAS denied")
        holder.state, holder.sha, holder.writes = state, "new-revision", holder.writes + 1

    plane._write = write
    monkeypatch.setattr(hq_control_plane.gitref, "remote_sha", lambda *args, **kwargs: "")
    return plane, holder


def _git_admit(plane, release_digest):
    return plane.lifecycle(
        "admit", "frame", "apply", expected="original", expected_release=release_digest, **ADMIT
    )


def test_git_admit_accepts_a_frame_upgraded_since_it_registered(monkeypatch):
    plane, holder = _git_plane(_manifest(OLD), _beat(RUNNING), monkeypatch)
    plan = plane.lifecycle("admit", "frame", "plan")
    assert plan["registration_release"] == OLD["digest"]
    result = _git_admit(plane, plan["release"])
    assert holder.writes == 1
    assert result["state"] == "active"


@pytest.mark.parametrize(
    ("registered", "running", "message"),
    [
        pytest.param(NEWER, RUNNING, "the registration names", id="downgrade"),
        pytest.param(None, RUNNING, "the registration names", id="registration-unmeasured"),
        pytest.param(OLD, NEWER, "the frame runs", id="running-not-granted"),
    ],
)
def test_git_admit_refuses_a_downgrade_or_a_running_release_off_the_grant(
    registered, running, message, monkeypatch
):
    plane, holder = _git_plane(_manifest(registered), _beat(running), monkeypatch)
    with pytest.raises(ControlPlaneError, match=f"admit release mismatch: {message}"):
        _git_admit(plane, running["digest"])
    assert holder.writes == 0


def test_git_admit_refuses_an_unmeasured_running_release(monkeypatch):
    plane, holder = _git_plane(_manifest(OLD), None, monkeypatch)
    with pytest.raises(ControlPlaneError, match="three consecutive verified beats"):
        _git_admit(plane, "")
    assert holder.writes == 0


# ---- Git receive guard: bound hive adoption ----------------------------------------------------


def _guard_adopt(registration, running, monkeypatch):
    record = _candidate()
    record["state"] = "active"
    record["authority"]["candidate_expires_at"] = None
    record["receipt"] = {
        "lease": _beat(running).model_dump(mode="json", exclude_none=True),
        "sha": "beat",
        "first_seen": CLOCK - 30,
        "registration": (
            registration.model_dump(mode="json", exclude_none=True) if registration else None
        ),
    }
    state = {"frames": {"frame": {"active": record, "candidate": None, "retired": []}}}
    envelope = {
        "domain": "beadhive-frame-hive-lease-v2",
        "authority_revision": "head",
        "expected_lease_sha": "",
        "operation": "adopt",
        "prefix": "bh",
        "authority": {"frame_id": "frame", **copy.deepcopy(record["authority"])},
        "lease": {
            "host_id": "host",
            "label": "fixture",
            "epoch": 1,
            "adopted_at": now_stamp(CLOCK),
            "expires_at": now_stamp(CLOCK + 600),
        },
    }
    policy = {
        "hive_policies": {
            "bh": {
                "config_revision": "config",
                "config_head": "head",
                "valid_until": CLOCK + 3600,
                "requires": {"arch": "x86_64"},
            }
        }
    }
    monkeypatch.setattr(guard.time, "time", lambda: CLOCK)
    monkeypatch.setattr(guard, "parentless_payload", lambda *args: envelope)
    monkeypatch.setattr(guard, "signed_by", lambda *args: None)
    monkeypatch.setattr(guard, "read_config_state", lambda *args: {})
    monkeypatch.setattr(guard, "config_beadyard_id", lambda *args: YARD)
    monkeypatch.setattr(guard, "git", lambda *args: "beat" if args[0] == "rev-parse" else "head")
    guard.enforce_hive_lease(guard.ZERO, "new", "refs/bh/lease/bh", state, policy, "head")


def test_guard_adopts_for_a_frame_upgraded_since_it_registered(monkeypatch):
    _guard_adopt(_manifest(OLD), RUNNING, monkeypatch)


@pytest.mark.parametrize(
    ("registration", "running", "message"),
    [
        pytest.param(_manifest(NEWER), RUNNING, "fresh matching identity", id="downgrade"),
        pytest.param(_manifest(None), RUNNING, "fresh matching identity", id="no-registration-rel"),
        pytest.param(None, RUNNING, "fresh matching identity", id="no-registration"),
        pytest.param(_manifest(OLD), NEWER, "fresh conformant", id="running-not-granted"),
    ],
)
def test_guard_refuses_a_downgrade_or_a_running_release_off_the_grant(
    registration, running, message, monkeypatch
):
    with pytest.raises(ValueError, match=message):
        _guard_adopt(registration, running, monkeypatch)


# ---- SQL receiver: bound hive adoption ---------------------------------------------------------


def _adopting(world, registered, monkeypatch):  # noqa: F811 - the fixture is passed in
    """Turn the receiver ``world`` into an ordinary bound adopt with an accepted registration."""
    from beadhive import hq_sql_receiver

    del world.record["emergency"]
    world.beat["state_seen"] = "active"
    world.beat["conformance"] = {
        "profile": "reviewed",
        "status": "conformant",
        "checks": [{"id": "required", "status": "pass"}],
    }
    # Ordinary (non-emergency) adoption needs a fresh receipt: the world's floor was accepted
    # at NOW - 1000, so the receiver's injected clock reads ten seconds later.
    now = NOW - 990
    world.receiver.clock = lambda: now
    world.request["operation"] = "adopt"
    world.request["lease"]["epoch"] = 2
    world.request["lease"]["adopted_at"] = now_stamp(now)
    manifest = hosts.HostManifest(
        host_id="host",
        frame_id="factory",
        state="active",
        release=registered,
        capabilities=world.record["desired"]["caps"],
        instance_ref="instance",
        label="fixture",
        os="linux",
        arch="x86_64",
        role="executor",
        identity={"kind": "none"},
        beadyard_id=world.record["authority"]["beadyard_id"],
    ).model_dump(mode="json", exclude_none=True)
    body = canonical(manifest)
    registration_request = {
        "domain": "beadhive/sql-registration/v2",
        "request_id": "registration",
        "beadyard_id": world.record["authority"]["beadyard_id"],
        "principal": "frame",
        "frame_id": "factory",
        "holder_identity": "host",
        "instance_ref": "instance",
        "epoch": 1,
        "key_fingerprint": "SHA256:key",
        "manifest": manifest,
    }
    # The accepted registration's own signature and result witness are proven elsewhere; here
    # the receiver reads them back as the signed request.
    monkeypatch.setattr(
        SqlTrustedReceiver,
        "_accepted_prior_request",
        staticmethod(lambda *args: registration_request),
    )
    real = hq_sql_receiver.runtime_statements

    def statements(cursor):
        sql = real(cursor)
        sql.registration = lambda *args: (
            "registration",
            hashlib.sha256(body).hexdigest(),
            body,
            "SHA256:key",
        )
        return sql

    monkeypatch.setattr(hq_sql_receiver, "runtime_statements", statements)


def _inserts(world):
    return [
        sql
        for sql, _ in world.cursor.statements
        if sql.startswith(("UPDATE hq_live_hive_leases", "INSERT INTO hq_live_hive_leases"))
    ]


def test_receiver_adopts_for_a_frame_upgraded_since_it_registered(world, monkeypatch):  # noqa: F811
    running = world.record["desired"]["release"]
    _adopting(world, {"id": "0.29.1", "digest": "sha256:" + "1" * 64}, monkeypatch)
    world.record["desired"]["release"] = running = {"id": "0.53.1", "digest": running["digest"]}
    world.beat["release"] = running
    assert world.receiver.accept_hive_lease("frame", "request")
    assert world.committed and _inserts(world)


@pytest.mark.parametrize(
    "registered",
    [
        pytest.param({"id": "0.54.0", "digest": "sha256:" + "1" * 64}, id="downgrade"),
        pytest.param({"id": "0.53.1", "digest": "sha256:" + "1" * 64}, id="same-id-new-digest"),
        pytest.param(None, id="no-registration-release"),
    ],
)
def test_receiver_refuses_a_registration_that_leads_the_running_release(
    world,  # noqa: F811
    registered,
    monkeypatch,
):
    granted = {"id": "0.53.1", "digest": world.record["desired"]["release"]["digest"]}
    world.record["desired"]["release"] = granted
    world.beat["release"] = granted
    _adopting(world, registered, monkeypatch)
    with pytest.raises(ReceiverError, match="bound hive adoption requires current signed"):
        world.receiver.accept_hive_lease("frame", "request")
    assert not world.committed and not _inserts(world)


def test_receiver_refuses_a_running_release_the_grant_does_not_name(world, monkeypatch):  # noqa: F811
    _adopting(world, {"id": "0.29.1", "digest": "sha256:" + "1" * 64}, monkeypatch)
    world.record["desired"]["release"] = {"id": "0.53.1", "digest": "sha256:" + "a" * 64}
    world.beat["release"] = {"id": "0.54.0", "digest": "sha256:" + "d" * 64}
    with pytest.raises(ReceiverError, match="fresh conformant receipt"):
        world.receiver.accept_hive_lease("frame", "request")
    assert not world.committed and not _inserts(world)
