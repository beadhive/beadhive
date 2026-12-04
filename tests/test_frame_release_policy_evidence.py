"""Reader-version guard reads the release a frame attests on the carrier its HQ uses (bh-lc2rv).

Real Ed25519 signed beats and the real verifier; the SQL connection is a fake. Session evidence
(only while fresh, bh-61i4p), the newest verified signed beat, and a service route's newest
accepted beat (bh-gq3um) count, only for the grant's current incarnation. The operator clock is
pinned to ``NOW``, and so is the fake server clock that ages evidence rows (bh-uelcyl) unless a
test skews one against the other; nothing sleeps. No network.
"""

from __future__ import annotations

import copy
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tests.test_frame_release_policy import make_state

from beadhive import frame_release_policy as policy
from beadhive import hq_sql_operator
from beadhive.hq_framelease_contracts import HeartbeatLease
from beadhive.hq_sql_operator import SqlOperatorError, SqlRuntimeOperator
from beadhive.hq_sql_runtime_schema import evidence_table, inbox_table, session_table
from beadhive.hq_sql_signatures import (
    canonical,
    fingerprint,
    sign_heartbeat,
    verify_heartbeat,
)

NOW = 1_800_000_000.0
EPOCH = 3
#: The committed ``hq_liveness_policy`` row: (session_ttl_s, evidence_ttl_s).
POLICY = (300, 900)


def _measured(age):
    """A server ``DATETIME(6)`` stamp (naive UTC) ``age`` seconds before ``NOW``."""
    return datetime.fromtimestamp(NOW - age, UTC).replace(tzinfo=None)


def _digest(release):
    return "sha256:" + hash(release).to_bytes(8, "big", signed=True).hex().ljust(64, "0")


class Fleet:
    """One frame per carrier case; builds the authority state and the fake SQL rows."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.state = make_state(release="0.30.0")
        self.state["frames"] = {}
        self.routes = {}
        self.evidence = {}
        self.inbox = {}
        self.present = {}
        self.keys = {}
        self.floors = {}
        self.receipts = {}
        self.policy = [POLICY]
        #: The HQ server's ``UTC_TIMESTAMP(6)``: evidence ages are taken against it, never
        #: against the operator's clock.
        self.server_now = NOW

    def add(
        self,
        name,
        *,
        carrier,
        release,
        epoch=EPOCH,
        measured=True,
        receipt=None,
        evidence_age=60,
        lease_overrides=None,
    ):
        private = Ed25519PrivateKey.generate()
        public = (
            private.public_key()
            .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
            .decode()
        )
        path = self.tmp_path / f"{name}.key"
        path.write_bytes(
            private.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.OpenSSH,
                serialization.NoEncryption(),
            )
        )
        record = copy.deepcopy(make_state(release="0.30.0")["frames"]["frame"]["active"])
        authority = record["authority"]
        authority.update(
            frame_id=name,
            holder_identity=f"holder-{name}",
            instance_ref=f"vm-{name}",
            key_fingerprint=fingerprint(public),
            epoch=EPOCH,
        )
        record["public_key"] = public
        if receipt:
            record["receipt"]["lease"] = {"release": {"id": receipt, "digest": _digest(receipt)}}
        self.state["frames"][name] = {
            "active": record,
            "candidate": None,
            "retired": [],
            "epoch_floor": EPOCH,
        }
        principal = f"frame_{name}"
        session, evidence = session_table(principal, EPOCH), evidence_table(principal, EPOCH)
        inbox = inbox_table(principal, EPOCH)
        self.routes[name] = (
            principal,
            name,
            authority["holder_identity"],
            authority["instance_ref"],
            EPOCH,
            # A service route registers the session-table name as its marker (no table).
            inbox if carrier == "inbox" else session,
            fingerprint(public),
        )
        self.keys[name] = path
        if carrier in ("session", "session+service"):
            self.present[name] = {session, evidence}
            self.evidence[evidence] = (
                epoch,
                release or "",
                _digest(release),
                "conformant",
                _measured(evidence_age) if measured else None,
            )
        if carrier == "session":
            return
        if release:
            lease = HeartbeatLease(
                audience=authority["audience"],
                frame_id=name,
                holderIdentity=authority["holder_identity"],
                instance_ref=authority["instance_ref"],
                key_id=fingerprint(public),
                epoch=epoch,
                config_revision=authority["config_revision"],
                seq=1,
                renewTime=datetime.fromtimestamp(NOW - 10, UTC).isoformat(),
                state_seen="active",
                release={"id": release, "digest": _digest(release)},
                report_digest="sha256:" + "2" * 64,
                conformance={"profile": "p", "status": "conformant", "checks": []},
            )
            if lease_overrides:
                lease = lease.model_copy(update=lease_overrides)
            envelope = sign_heartbeat(lease, signing_key=str(path))
            if carrier == "inbox":
                self.inbox[inbox] = [(canonical(envelope),)]
                return
            # Service route: hq-service's accepted receipt on the advanced floor.
            verified, digest = verify_heartbeat(envelope, granted_public_key=public)
            body = canonical(verified.model_dump(mode="json", exclude_none=True))
            key = (name, authority["holder_identity"], EPOCH)
            self.floors[key] = (lease.seq, digest, NOW - 10)
            self.receipts[key] = [
                (lease.seq, digest, NOW - 10, body, canonical(envelope), fingerprint(public))
            ]


class FakeSql:
    def __init__(self, fleet, head="head"):
        self.fleet = fleet
        self.head_value = head
        self.reads = []

    def begin(self):
        pass

    def head(self):
        return self.head_value

    def routes_for_frame_at(self, head, frame):
        self.reads.append(("route", head, frame))
        route = self.fleet.routes.get(frame)
        return [route] if route else []

    def tables_present(self, names):
        return {n for n in names if any(n in s for s in self.fleet.present.values())}

    def evidence_release(self, table):
        """The row plus ``TIMESTAMPDIFF(MICROSECOND, measured_at, UTC_TIMESTAMP(6))`` by the
        fake server clock (``NULL`` while unmeasured), as the Dolt statement reads it."""
        self.reads.append(("evidence", table))
        row = self.fleet.evidence.get(table)
        if row is None:
            return None
        measured = row[4]
        age_us = (
            None
            if measured is None
            else round((self.fleet.server_now - measured.replace(tzinfo=UTC).timestamp()) * 1e6)
        )
        return (*row, age_us)

    def inbox_heartbeats(self, table):
        self.reads.append(("inbox", table))
        return self.fleet.inbox.get(table, [])

    def liveness_policy(self, *, at=None):
        self.reads.append(("policy", at))
        return list(self.fleet.policy)

    def floor(self, frame, holder, epoch):
        self.reads.append(("floor", frame))
        return self.fleet.floors.get((frame, holder, epoch))

    def latest_receipts(self, frame, holder, epoch):
        self.reads.append(("receipts", frame))
        return list(self.fleet.receipts.get((frame, holder, epoch), []))


def operator_for(monkeypatch, fleet, head="head"):
    sql = FakeSql(fleet, head)

    @contextmanager
    def cursor():
        yield object()

    connection = SimpleNamespace(cursor=cursor, rollback=lambda: None, close=lambda: None)
    operator = SqlRuntimeOperator.__new__(SqlRuntimeOperator)
    operator.clock = lambda: NOW
    operator.authority = SimpleNamespace(fresh_runtime_head_fence=lambda *a, **k: None)
    operator._open = lambda deadline=None: (connection, 1.0)
    operator._identity = lambda cursor: None
    monkeypatch.setattr(hq_sql_operator, "runtime_statements", lambda cursor: sql)
    return operator, sql


def read(monkeypatch, fleet):
    operator, _sql = operator_for(monkeypatch, fleet)
    return operator.attested_releases(fleet.state, expected_revision="head")


def test_session_and_signed_beat_frames_are_known(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("factory", carrier="session", release="0.29.1")
    fleet.add("xeno", carrier="inbox", release="0.29.0")
    found = read(monkeypatch, fleet)
    assert found == {("factory", "active"): "0.29.1", ("xeno", "active"): "0.29.0"}
    assert policy.unsafe_readers(fleet.state, found) == []
    # Without the evidence the record carries no receipt: the reported bug.
    assert [kind for *_rest, kind in policy.unsafe_readers(fleet.state)] == ["unknown"] * 2


def test_old_release_evidence_refuses_and_allow_unknown_does_not_waive(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("factory", carrier="session", release="0.28.4")
    fleet.add("xeno", carrier="inbox", release="0.28.4")
    found = read(monkeypatch, fleet)
    assert {kind for *_r, kind in policy.unsafe_readers(fleet.state, found)} == {"old"}
    with pytest.raises(ValueError, match="no override"):
        policy.prepare(
            fleet.state, "factory", "head", "^0.30", allow_unknown_readers=True, evidence=found
        )


def test_stale_epoch_unmeasured_and_missing_evidence_are_unknown(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("stale", carrier="session", release="0.29.1", epoch=EPOCH - 1)
    fleet.add("unmeasured", carrier="session", release="0.29.1", measured=False)
    fleet.add("empty", carrier="session", release="")
    fleet.add("stalebeat", carrier="inbox", release="0.29.1", epoch=EPOCH - 1)
    fleet.add("nobeat", carrier="inbox", release=None)
    found = read(monkeypatch, fleet)
    assert found == {}
    assert {
        f for f, _r, kind in policy.unsafe_readers(fleet.state, found) if kind == "unknown"
    } == {
        "stale",
        "unmeasured",
        "empty",
        "stalebeat",
        "nobeat",
    }
    with pytest.raises(ValueError, match="--allow-unknown-readers"):
        policy.prepare(fleet.state, "stale", "head", "^0.30", evidence=found)
    policy.prepare(
        fleet.state, "stale", "head", "^0.30", evidence=found, allow_unknown_readers=True
    )


def test_beat_from_a_foreign_key_does_not_count(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("a", carrier="inbox", release="0.29.1")
    fleet.add("b", carrier="inbox", release=None)
    # Frame b's inbox holds a beat signed by a's key: it must not verify for b.
    fleet.inbox[inbox_table("frame_b", EPOCH)] = fleet.inbox[inbox_table("frame_a", EPOCH)]
    assert read(monkeypatch, fleet) == {("a", "active"): "0.29.1"}


def test_head_moved_refuses_and_reads_are_as_of_the_head(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("factory", carrier="session", release="0.29.1")
    operator, sql = operator_for(monkeypatch, fleet, head="other")
    with pytest.raises(SqlOperatorError, match="changed"):
        operator.attested_releases(fleet.state, expected_revision="head")
    operator, sql = operator_for(monkeypatch, fleet)
    operator.attested_releases(fleet.state, expected_revision="head")
    assert ("route", "head", "factory") in sql.reads


def test_downgrade_guard_uses_the_evidence_release(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("factory", carrier="session", release="0.29.1")
    fleet.state["frames"]["factory"]["active"]["desired"]["release"]["id"] = "0.28.4"
    found = read(monkeypatch, fleet)
    # ==0.28.* excludes the attested 0.29.1 while admitting lower releases: a downgrade.
    with pytest.raises(ValueError, match="--allow-downgrade"):
        policy.prepare(fleet.state, "factory", "head", "0.28.x", evidence=found)
    _state, plan = policy.prepare(
        fleet.state, "factory", "head", "0.28.x", evidence=found, allow_downgrade=True
    )
    assert plan["attested_release"] == "0.29.1"
    assert plan["downgrade"] is True


def test_receipt_carrier_is_unchanged_without_evidence(tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("legacy", carrier="inbox", release=None, receipt="0.29.2")
    assert policy.attested_release(fleet.state["frames"]["legacy"]["active"]) == "0.29.2"
    assert policy.unsafe_readers(fleet.state) == []
    # Evidence, when present, is the fresher carrier and wins.
    assert policy.attested_release(fleet.state["frames"]["legacy"]["active"], "0.29.3") == "0.29.3"


# -- bh-61i4p: the session-evidence carrier must be fresh, never only epoch-bound ---------------


def test_stale_evidence_row_never_wins(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    # Measured at the current epoch, but older than the committed evidence_ttl_s (900 s).
    fleet.add("stale", carrier="session", release="0.29.1", evidence_age=POLICY[1])
    fleet.add("fresh", carrier="session", release="0.29.1", evidence_age=POLICY[1] - 1)
    fleet.add("future", carrier="session", release="0.29.1", evidence_age=-120)
    assert read(monkeypatch, fleet) == {("fresh", "active"): "0.29.1"}


def test_stale_evidence_row_yields_to_the_accepted_beat(monkeypatch, tmp_path):
    # A frame that wrote evidence over SQL, then moved to hq-service, keeps its old row; after a
    # same-epoch release change the accepted beat is the truth, not the leftover row.
    fleet = Fleet(tmp_path)
    fleet.add("moved", carrier="session+service", release="0.30.1", evidence_age=3600)
    fleet.evidence[evidence_table("frame_moved", EPOCH)] = (
        EPOCH,
        "0.29.0",
        _digest("0.29.0"),
        "conformant",
        _measured(3600),
    )
    assert read(monkeypatch, fleet) == {("moved", "active"): "0.30.1"}


def test_evidence_freshness_is_judged_by_the_server_clock_not_the_operator(monkeypatch, tmp_path):
    # bh-uelcyl: an operator clock running behind must not make a stale row fresh again, and
    # one running ahead must not make a fresh row stale. Only the server-side age counts.
    fleet = Fleet(tmp_path)
    fleet.add("stale", carrier="session", release="0.29.1", evidence_age=POLICY[1] + 100)
    fleet.add("fresh", carrier="session", release="0.29.1", evidence_age=60)
    for skew in (-(POLICY[1] + 3600), -500, 0, 500, POLICY[1] + 3600):
        operator, _sql = operator_for(monkeypatch, fleet)
        operator.clock = lambda skew=skew: NOW + skew
        found = operator.attested_releases(fleet.state, expected_revision="head")
        assert found == {("fresh", "active"): "0.29.1"}, skew


def test_server_clock_alone_moves_evidence_across_the_ttl(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("factory", carrier="session", release="0.29.1", evidence_age=60)
    assert read(monkeypatch, fleet) == {("factory", "active"): "0.29.1"}
    fleet.server_now = NOW + POLICY[1]  # the row is now 960 s old on the server
    assert read(monkeypatch, fleet) == {}


def test_evidence_without_a_server_age_is_unknown(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("factory", carrier="session", release="0.29.1")
    operator, sql = operator_for(monkeypatch, fleet)
    monkeypatch.setattr(sql, "evidence_release", lambda table: (*fleet.evidence[table], None))
    assert operator.attested_releases(fleet.state, expected_revision="head") == {}


def test_evidence_without_a_valid_policy_is_unknown(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("factory", carrier="session", release="0.29.1")
    fleet.policy = []
    assert read(monkeypatch, fleet) == {}
    fleet.policy = [(300, 0)]
    assert read(monkeypatch, fleet) == {}


def test_evidence_freshness_reads_the_policy_as_of_the_head(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("factory", carrier="session", release="0.29.1")
    operator, sql = operator_for(monkeypatch, fleet)
    operator.attested_releases(fleet.state, expected_revision="head")
    assert ("policy", "head") in sql.reads


# -- bh-gq3um: a service route attests from its newest accepted, verified beat -------------------


def test_service_route_with_a_verified_accepted_beat_is_known(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("beadframe01", carrier="service", release="0.44.2")
    found = read(monkeypatch, fleet)
    assert found == {("beadframe01", "active"): "0.44.2"}
    assert policy.unsafe_readers(fleet.state, found) == []


def test_service_route_without_a_beat_is_unknown(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("quiet", carrier="service", release=None)
    found = read(monkeypatch, fleet)
    assert found == {}
    assert [kind for *_r, kind in policy.unsafe_readers(fleet.state, found)] == ["unknown"]


def test_service_route_beat_for_another_incarnation_is_unknown(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("oldepoch", carrier="service", release="0.44.2", epoch=EPOCH - 1)
    fleet.add("othervm", carrier="service", release="0.44.2", lease_overrides={"instance_ref": "x"})
    fleet.add(
        "otherrev", carrier="service", release="0.44.2", lease_overrides={"config_revision": "v0"}
    )
    assert read(monkeypatch, fleet) == {}


def test_service_route_beat_off_the_floor_or_foreign_key_is_unknown(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("a", carrier="service", release="0.44.2")
    fleet.add("unseen", carrier="service", release="0.44.2")
    fleet.add("moved", carrier="service", release="0.44.2")
    fleet.add("forged", carrier="service", release="0.44.2")
    key = ("unseen", "holder-unseen", EPOCH)
    fleet.floors[key] = (*fleet.floors[key][:2], None)  # floor never stamped first_seen
    key = ("moved", "holder-moved", EPOCH)
    fleet.floors[key] = (fleet.floors[key][0] + 1, *fleet.floors[key][1:])  # floor advanced past
    # Frame forged's receipt holds a's envelope: signed by a's key, it never verifies for forged.
    a_row = fleet.receipts[("a", "holder-a", EPOCH)][0]
    key = ("forged", "holder-forged", EPOCH)
    fleet.receipts[key] = [(*fleet.receipts[key][0][:4], a_row[4], fleet.receipts[key][0][5])]
    assert read(monkeypatch, fleet) == {("a", "active"): "0.44.2"}


def test_service_route_tampered_stored_lease_is_unknown(monkeypatch, tmp_path):
    fleet = Fleet(tmp_path)
    fleet.add("tampered", carrier="service", release="0.44.2")
    key = ("tampered", "holder-tampered", EPOCH)
    row = fleet.receipts[key][0]
    fleet.receipts[key] = [(row[0], row[1], row[2], row[3].replace(b"0.44.2", b"0.44.9"), *row[4:])]
    assert read(monkeypatch, fleet) == {}
