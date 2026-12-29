"""The elected-tenure cache (trust-profiles ADR section 3, bh-ofszz; absorbs bh-qrsec, bh-kjxe9).

Every clock here is fake: the refresher loop runs under a fake timer that advances the fake
clock, and the retry backoff is recorded rather than slept.
"""

from __future__ import annotations

import ast
import contextlib
import errno
import ipaddress
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pymysql
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from beadhive import (
    config,
    config_store,
    frame_eligibility,
    hq_control_plane,
    hq_sql_config,
    hq_sql_guard,
    hq_sql_transport,
    hq_tenure_cache,
    hq_tenure_refresh,
    hq_trust_profile,
    trust_profiles,
)
from beadhive.capabilities import AUTHOR, CLAIM, EXECUTE, PLACE, PUBLISH
from beadhive.frame_eligibility import EligibilityDecision, EligibilityError
from beadhive.hq_tenure_cache import HiveDecisions, TenureRefresher
from beadhive.modules.config.domain.ports import FleetConfigDocument, FleetConfigSnapshot
from beadhive.trust_profiles import ATTESTED, OPEN, TRUSTED, VERIFIED

T0 = 1_800_000_000.0
FRAME = "frame-1"
PREFIX = "bh"
SRC = Path(__file__).resolve().parents[1] / "src" / "beadhive"


class Clock:
    def __init__(self, now: float = T0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeTimer:
    """``wait(seconds)`` for :meth:`TenureRefresher.run`: advances the fake clock instead of
    sleeping, runs a hook at each wake, and stops after `until` fake seconds."""

    def __init__(self, clock: Clock, until: float, on_wake=None):
        self.clock, self.until, self.on_wake = clock, until, on_wake
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> bool:
        self.waits.append(seconds)
        self.clock.advance(seconds)
        if self.on_wake is not None:
            self.on_wake(self.clock.now)
        return self.clock.now >= self.until


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.delenv(hq_tenure_cache.ENV, raising=False)
    hq_tenure_cache.reset()
    hq_trust_profile.reset_cache()
    sleeps: list[float] = []
    monkeypatch.setattr(hq_tenure_cache, "sleep", sleeps.append)
    yield sleeps
    hq_tenure_cache.reset()
    hq_trust_profile.reset_cache()


def _host(tmp_path, **hq) -> dict:
    # `tenure_cache: true` explicitly: since bh-sfp9o.6 the cache is off for a fleet with no
    # learned trust profile (main's per-process read), and these tests exercise it on.
    return {
        "host": {"frame_id": FRAME, "roles": ["executor"]},
        "hq": {
            "sql": {
                "enabled": True,
                "reader": {"host": "hq.example.test", "port": 3308},
                "floor_path": str(tmp_path / "floor.json"),
            },
            "tenure_cache": True,
            **hq,
        },
    }


def test_the_cache_is_off_until_a_profile_is_learned_or_it_is_set(tmp_path, monkeypatch):
    """bh-sfp9o.6: a fleet that never set ``hq.trust_profile`` keeps main's per-process read
    (bh-931we, with bh-kjxe9's retry and hive-local degrade). The cache turns on when the host
    learns an explicit profile, or when ``hq.tenure_cache`` / ``BH_HQ_TENURE_CACHE`` turns it on;
    an ``hq.route: api`` host never uses it."""
    unset = _host(tmp_path)
    del unset["hq"]["tenure_cache"]
    assert not hq_tenure_cache.enabled(unset)
    assert hq_tenure_cache.enabled(_host(tmp_path))
    assert not hq_tenure_cache.enabled(_host(tmp_path, tenure_cache=False))
    monkeypatch.setenv(hq_tenure_cache.ENV, "on")
    assert hq_tenure_cache.enabled(unset)
    assert not hq_tenure_cache.enabled(_host(tmp_path, route="api"))
    monkeypatch.delenv(hq_tenure_cache.ENV)
    _learn(TRUSTED)
    assert hq_tenure_cache.enabled(unset)
    assert not hq_tenure_cache.enabled(_host(tmp_path, route="api"))


def _floor(host: dict, head: str, sequence: int = 1) -> None:
    Path(host["hq"]["sql"]["floor_path"]).write_text(
        json.dumps({"backend": "b", "generation": "g", "sequence": sequence, "head": head})
    )


def _snapshot(head: str = "h1", body: str = "hq:\n  mode: dolt-server\n") -> FleetConfigSnapshot:
    return FleetConfigSnapshot(
        backend_identity="sql:b",
        commit_revision=head,
        generation="g",
        fetched_at=T0,
        valid_until=T0 + 30,
        documents=(FleetConfigDocument("fleet.yaml", body),),
    )


def _holds(predicates) -> bool:
    """Whether a cached decision (its predicates) allows."""
    return EligibilityDecision(predicates).allowed


def _learn(profile: str) -> None:
    hq_trust_profile.record(profile, head="h", via="test")
    hq_trust_profile.reset_cache()


def _policy(profile: str, host: dict | None = None) -> hq_tenure_cache.TenurePolicy:
    return hq_tenure_cache.current_policy(
        host or {"host": {"roles": ["executor"]}}, profile=trust_profiles.resolve(profile)
    )


def _outage() -> hq_sql_config.SqlConfigUnavailable:
    """The error a config read raises when its TCP connect is refused."""
    refused = ConnectionRefusedError(errno.ECONNREFUSED, "planted: connection refused")
    refused.hq_unreachable = True
    error = hq_sql_config.SqlConfigUnavailable("verified HQ config connection unavailable")
    error.__context__ = refused
    return error


class Live:
    """A live snapshot reader that counts HQ reads and can be made unreachable or refusing."""

    def __init__(self, host: dict, head: str = "h1"):
        self.host, self.head, self.calls = host, head, 0
        self.error: Exception | None = None

    def __call__(self, *_args) -> FleetConfigSnapshot:
        self.calls += 1
        if self.error is not None:
            raise self.error
        _floor(self.host, self.head)
        return _snapshot(self.head)


# ---- tenure per profile ----------------------------------------------------------------------


def test_tenure_per_profile_from_the_resolved_profile():
    executor = 3600.0
    assert _policy(OPEN).tenure_s == trust_profiles.OPEN_TENURE_CEILING_S == 86400.0
    assert _policy(TRUSTED).tenure_s == executor
    assert _policy(VERIFIED).tenure_s == executor
    attested = _policy(ATTESTED)
    assert attested.tenure_s == 900.0  # the heartbeat TTL
    assert not attested.offline_grace and attested.fresh_eligibility
    # The refresh interval defaults to a quarter of min(failover_after, tenure).
    assert _policy(VERIFIED).refresh_s == executor / 4
    assert attested.refresh_s == 900.0 / 4
    assert _policy(OPEN).refresh_s == executor / 4


def test_hq_tenure_bounds_open_and_tightens_verified_and_tenure_refresh_overrides():
    host = {"host": {"roles": ["executor"]}, "hq": {"tenure": 7200, "tenure_refresh": 60}}
    open_policy = hq_tenure_cache.current_policy(
        host, profile=hq_trust_profile.resolved(host, profile=OPEN)
    )
    assert open_policy.tenure_s == 7200.0 and open_policy.refresh_s == 60.0
    verified = hq_tenure_cache.current_policy(
        {"hq": {"tenure": 600}}, profile=hq_trust_profile.resolved({"hq": {"tenure": 600}})
    )
    assert verified.tenure_s == 600.0 and verified.refresh_s == 150.0
    # A refresh longer than the tenure is clamped to it.
    clamped = hq_tenure_cache.current_policy(
        {"hq": {"tenure": 600, "tenure_refresh": 9000}},
        profile=hq_trust_profile.resolved({"hq": {"tenure": 600, "tenure_refresh": 9000}}),
    )
    assert clamped.refresh_s == 600.0


# ---- the command read --------------------------------------------------------------------------


def test_fresh_host_reads_hq_once_per_process_and_seeds_the_cache(tmp_path):
    host = _host(tmp_path)
    live = Live(host)
    # Eleven ordinary reads (bh-qrsec measured eleven loads per `bh bd show`) cost one HQ read.
    snapshots = [hq_tenure_cache.read_snapshot(host, live, now=T0 + i) for i in range(11)]
    assert live.calls == 1
    assert {item.commit_revision for item in snapshots} == {"h1"}
    record = hq_tenure_cache.load()
    assert record is not None and record.source == "command" and record.refreshed_at == T0
    path = hq_tenure_cache.path()
    assert path is not None and os.stat(path).st_mode & 0o777 == 0o600
    # A new process (empty memo) reads the record: no HQ connection at all.
    hq_tenure_cache.reset()
    assert hq_tenure_cache.read_snapshot(host, live, now=T0 + 60).commit_revision == "h1"
    assert live.calls == 1


def test_a_floor_another_process_advanced_or_another_binding_reads_live(tmp_path):
    host = _host(tmp_path)
    live = Live(host)
    hq_tenure_cache.read_snapshot(host, live, now=T0)
    hq_tenure_cache.reset()
    _floor(host, "h2", sequence=2)  # another process verified a newer revision
    live.head = "h2"
    assert hq_tenure_cache.read_snapshot(host, live, now=T0 + 1).commit_revision == "h2"
    assert live.calls == 2
    hq_tenure_cache.reset()
    other = _host(tmp_path)
    other["hq"]["sql"]["reader"]["host"] = "elsewhere.example.test"
    other_live = Live(other, head="h2")
    hq_tenure_cache.read_snapshot(other, other_live, now=T0 + 2)
    assert other_live.calls == 1  # a record from another binding is never served


def test_a_stale_record_without_a_daemon_reads_live_once_and_reseeds(tmp_path):
    host = _host(tmp_path)
    live = Live(host)
    policy = _policy(VERIFIED)
    hq_tenure_cache.read_snapshot(host, live, now=T0, policy=policy)
    hq_tenure_cache.reset()
    later = T0 + policy.stale_after + 1
    hq_tenure_cache.read_snapshot(host, live, now=later, policy=policy)
    assert live.calls == 2
    assert hq_tenure_cache.load().refreshed_at == later


def test_cache_off_restores_the_per_process_read(tmp_path, monkeypatch):
    host = _host(tmp_path, tenure_cache=False)
    live = Live(host)
    for _ in range(3):
        hq_tenure_cache.read_snapshot(host, live, now=T0)
    assert live.calls == 3
    monkeypatch.setenv(hq_tenure_cache.ENV, "off")
    host = _host(tmp_path)
    hq_tenure_cache.read_snapshot(host, live, now=T0)
    assert live.calls == 4 and hq_tenure_cache.load() is None


def test_a_doubtful_record_is_never_served(tmp_path):
    host = _host(tmp_path)
    live = Live(host)
    hq_tenure_cache.read_snapshot(host, live, now=T0)
    path = hq_tenure_cache.path()
    os.chmod(path, 0o644)  # group/world readable: not ours alone
    hq_tenure_cache.reset()
    assert hq_tenure_cache.load() is None
    os.chmod(path, 0o600)
    payload = json.loads(path.read_text())
    payload["snapshot"]["documents"][0][1] = "hq:\n  mode: tampered\n"
    path.write_text(json.dumps(payload))
    hq_tenure_cache.reset()
    assert hq_tenure_cache.load() is None  # digest mismatch


# ---- HQ unreachable (bh-kjxe9) -----------------------------------------------------------------


def test_a_transient_reader_failure_is_retried_with_bounded_backoff(tmp_path, _isolated):
    host = _host(tmp_path)
    live = Live(host)
    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise hq_sql_config.SqlConfigUnavailable("verified HQ config connection unavailable")
        return live()

    assert hq_tenure_cache.read_snapshot(host, flaky, now=T0).commit_revision == "h1"
    assert len(attempts) == 3 and _isolated == [0.25, 0.5]


def test_no_cache_and_hq_unreachable_names_the_endpoint_and_the_retry_outcome(tmp_path):
    host = _host(tmp_path)
    live = Live(host)
    live.error = _outage()
    with pytest.raises(hq_sql_config.SqlConfigUnavailable) as raised:
        hq_tenure_cache.read_snapshot(host, live, now=T0)
    message = str(raised.value)
    assert "hq.example.test:3308" in message and "after 3 attempts" in message
    assert "no elected-tenure cache" in message
    assert live.calls == 3


def test_a_refusing_hq_fails_closed_at_once_even_with_a_cache(tmp_path, _isolated):
    host = _host(tmp_path)
    live = Live(host)
    policy = _policy(VERIFIED)
    hq_tenure_cache.read_snapshot(host, live, now=T0, policy=policy)
    hq_tenure_cache.reset()
    live.error = hq_sql_config.SqlConfigError("HQ configuration rollback or amended head detected")
    with pytest.raises(hq_sql_config.SqlConfigError, match="rollback"):
        hq_tenure_cache.read_snapshot(host, live, now=T0 + policy.stale_after + 1, policy=policy)
    assert live.calls == 2 and _isolated == []  # not retried, not served from the cache


def test_unreachable_hq_serves_the_cache_within_tenure_warning_once_per_hour(tmp_path):
    host = _host(tmp_path)
    live = Live(host)
    policy = _policy(OPEN)  # a 24 h tenure: room for more than one hourly warning
    hq_tenure_cache.read_snapshot(host, live, now=T0, policy=policy)
    live.error = _outage()
    warnings: list[str] = []
    original = hq_tenure_cache.warn_unreachable

    def capture(*args, **kwargs):
        return original(*args, emit=warnings.append, **{k: v for k, v in kwargs.items()})

    hq_tenure_cache.warn_unreachable = capture
    try:
        start = T0 + policy.stale_after + 1
        for offset in (0, 600, 1800, 3600 + 1):
            hq_tenure_cache.reset()
            served = hq_tenure_cache.read_snapshot(host, live, now=start + offset, policy=policy)
            assert served.commit_revision == "h1"
    finally:
        hq_tenure_cache.warn_unreachable = original
    assert len(warnings) == 2  # at start, and again an hour later
    assert warnings[0].startswith("⚠ HQ unreachable since ") and "tenure ends at" in warnings[0]


def test_the_daemon_reporting_hq_unreachable_spares_commands_the_live_read(tmp_path):
    host = _host(tmp_path)
    live = Live(host)
    clock = Clock()
    refresher = TenureRefresher(host_cfg=lambda: host, load_live=lambda _h: live(), clock=clock)
    refresher.refresh()
    live.error = _outage()
    policy = _policy(VERIFIED)
    clock.advance(policy.stale_after + 1)
    outcome = refresher.refresh()
    assert not outcome.ok and hq_tenure_cache.load().unreachable_since == clock.now
    calls = live.calls
    hq_tenure_cache.read_snapshot(host, live, now=clock.now + 1, policy=policy)
    assert live.calls == calls  # the daemon already knows: no synchronous HQ read


# ---- lapse rules (table-driven) ------------------------------------------------------------------

LAPSE_TABLE = [
    # profile,  capability, continues after the lapse
    (OPEN, AUTHOR, True),
    (OPEN, CLAIM, True),
    (OPEN, EXECUTE, False),
    (OPEN, PUBLISH, False),
    (OPEN, PLACE, False),
    (TRUSTED, AUTHOR, True),
    (TRUSTED, CLAIM, True),
    (TRUSTED, EXECUTE, False),
    (TRUSTED, PUBLISH, False),
    (TRUSTED, PLACE, False),
    (VERIFIED, AUTHOR, False),
    (VERIFIED, CLAIM, False),
    (VERIFIED, EXECUTE, False),
    (VERIFIED, PUBLISH, False),
    (VERIFIED, PLACE, False),
    (ATTESTED, AUTHOR, False),
    (ATTESTED, CLAIM, False),
    (ATTESTED, EXECUTE, False),
    (ATTESTED, PUBLISH, False),
    (ATTESTED, PLACE, False),
]


def _record_with_decisions(host, clock, *, allowed=True):
    live = Live(host)
    refresher = TenureRefresher(
        host_cfg=lambda: host,
        load_live=lambda _h: live(),
        decide=lambda _h, snapshot, now: {
            PREFIX: HiveDecisions(
                FRAME,
                now,
                snapshot.commit_revision,
                {
                    capability: (("authority_available", True), ("not_cordoned", allowed))
                    for capability in (AUTHOR, CLAIM, EXECUTE, PUBLISH, PLACE)
                },
            )
        },
        clock=clock,
    )
    refresher.refresh()
    return live, refresher


@pytest.mark.parametrize(("profile", "capability", "continues"), LAPSE_TABLE)
def test_after_the_lapse_only_author_and_claim_continue_under_open_and_trusted(
    tmp_path, profile, capability, continues
):
    host = _host(tmp_path)
    clock = Clock()
    _record_with_decisions(host, clock)
    policy = _policy(profile)
    clock.advance(policy.tenure_s + 1)  # HQ unreachable for the whole tenure
    decision = EligibilityDecision(
        hq_tenure_cache.offline_decision(
            FRAME, PREFIX, capability, host, now=clock.now, policy=policy
        )
    )
    assert decision.allowed is continues
    if not continues:
        assert decision.reason == "tenure_current"


@pytest.mark.parametrize("profile", [OPEN, TRUSTED, VERIFIED])
@pytest.mark.parametrize("capability", [AUTHOR, CLAIM, EXECUTE, PUBLISH])
def test_within_tenure_every_write_capability_works_offline_with_grace(
    tmp_path, profile, capability
):
    host = _host(tmp_path)
    clock = Clock()
    _record_with_decisions(host, clock)
    policy = _policy(profile)
    clock.advance(policy.tenure_s - 1)
    assert _holds(
        hq_tenure_cache.offline_decision(
            FRAME, PREFIX, capability, host, now=clock.now, policy=policy
        )
    )


def test_attested_has_no_offline_grace(tmp_path):
    host = _host(tmp_path)
    clock = Clock()
    _record_with_decisions(host, clock)
    policy = _policy(ATTESTED)
    clock.advance(1)
    for capability in (AUTHOR, CLAIM, EXECUTE, PUBLISH):
        decision = hq_tenure_cache.offline_decision(
            FRAME, PREFIX, capability, host, now=clock.now, policy=policy
        )
        assert not _holds(decision)


@pytest.mark.parametrize(
    ("profile", "served"), [(OPEN, True), (TRUSTED, True), (VERIFIED, False), (ATTESTED, False)]
)
def test_the_snapshot_after_the_lapse_follows_the_author_rule(tmp_path, profile, served):
    host = _host(tmp_path)
    live = Live(host)
    policy = _policy(profile)
    hq_tenure_cache.read_snapshot(host, live, now=T0, policy=policy)
    live.error = _outage()
    hq_tenure_cache.reset()
    later = T0 + policy.tenure_s + 1
    if served:
        assert hq_tenure_cache.read_snapshot(host, live, now=later, policy=policy)
    else:
        with pytest.raises(hq_sql_config.SqlConfigUnavailable, match="hq.example.test:3308"):
            hq_tenure_cache.read_snapshot(host, live, now=later, policy=policy)


def test_open_tenure_is_bounded_by_its_24h_ceiling(tmp_path):
    host = _host(tmp_path)
    clock = Clock()
    _record_with_decisions(host, clock)
    policy = _policy(OPEN)
    clock.advance(24 * 3600 - 1)  # far beyond failover_after: still within the open ceiling
    assert _holds(
        hq_tenure_cache.offline_decision(FRAME, PREFIX, PUBLISH, host, now=clock.now, policy=policy)
    )
    clock.advance(2)  # the ceiling lapses: the open after-lapse rules apply
    assert not _holds(
        hq_tenure_cache.offline_decision(FRAME, PREFIX, PUBLISH, host, now=clock.now, policy=policy)
    )
    assert _holds(
        hq_tenure_cache.offline_decision(FRAME, PREFIX, AUTHOR, host, now=clock.now, policy=policy)
    )


# ---- the daemon refresh loop -------------------------------------------------------------------


def test_the_daemon_refreshes_on_the_timer_and_a_cordon_lands_within_one_interval(tmp_path):
    host = _host(tmp_path)
    clock = Clock()
    cordoned = {"value": False}
    live = Live(host)

    def decide(_host_cfg, snapshot, now):
        return {
            PREFIX: HiveDecisions(
                FRAME,
                now,
                snapshot.commit_revision,
                {AUTHOR: (("authority_available", True), ("not_cordoned", not cordoned["value"]))},
            )
        }

    refresher = TenureRefresher(
        host_cfg=lambda: host, load_live=lambda _h: live(), decide=decide, clock=clock
    )
    policy = _policy(VERIFIED)
    published_at: list[float] = []
    honoured_at: list[float] = []

    def on_wake(now):
        if not published_at and now >= T0 + 1000:
            cordoned["value"] = True  # the operator cordons the frame at HQ
            published_at.append(now)
        if published_at and not honoured_at:
            decision = hq_tenure_cache.cached_decision(
                FRAME, PREFIX, AUTHOR, host, now=now, policy=policy
            )
            if decision is not None and not _holds(decision):
                honoured_at.append(now)

    timer = FakeTimer(clock, until=T0 + 4 * policy.refresh_s, on_wake=on_wake)
    refresher.run(timer, poll_s=60)
    assert refresher.refreshes == 4  # t0, then every refresh interval until the timer stops
    assert honoured_at and honoured_at[0] - published_at[0] <= policy.refresh_s
    assert set(timer.waits) == {60}


def test_a_successful_heartbeat_refreshes_before_the_timer(tmp_path):
    host = _host(tmp_path)
    clock = Clock()
    live = Live(host)
    refresher = TenureRefresher(host_cfg=lambda: host, load_live=lambda _h: live(), clock=clock)
    assert refresher.tick().reason == "timer"
    clock.advance(30)
    assert refresher.tick() is None  # not due
    hq_tenure_cache.mark_heartbeat(clock.now)
    outcome = refresher.tick()
    assert outcome is not None and outcome.reason == "heartbeat" and live.calls == 2
    assert refresher.tick() is None


def test_build_refresher_needs_sql_hq_and_the_cache_on(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "load_host", lambda: {"hq": {"sql": {"enabled": False}}})
    assert hq_tenure_refresh.build_refresher() is None
    monkeypatch.setattr(
        config, "load_host", lambda: {"hq": {"sql": {"enabled": True}, "tenure_cache": False}}
    )
    assert hq_tenure_refresh.build_refresher() is None
    # Unset, the cache is off until a profile is learned (bh-sfp9o.6); set, it is on.
    monkeypatch.setattr(config, "load_host", lambda: {"hq": {"sql": {"enabled": True}}})
    assert hq_tenure_refresh.build_refresher() is None
    monkeypatch.setattr(
        config, "load_host", lambda: {"hq": {"sql": {"enabled": True}, "tenure_cache": True}}
    )
    assert isinstance(hq_tenure_refresh.build_refresher(), TenureRefresher)


def test_session_renewer_reports_each_landed_renewal():
    from beadhive.hq_sql_session import SessionRenewer

    renewer = SessionRenewer.__new__(SessionRenewer)
    outcomes = iter([None, RuntimeError("blip"), None])

    def tick():
        value = next(outcomes)
        if isinstance(value, Exception):
            raise value

    renewer.tick = tick
    landed, failed, stops = [], [], iter([False, False, True])
    renewer.run(
        interval_s=1.0,
        stop=lambda _wait: next(stops),
        on_error=failed.append,
        on_success=lambda: landed.append(1),
    )
    assert len(landed) == 2 and len(failed) == 1


def test_the_heartbeat_sender_marks_a_landed_beat(monkeypatch):
    from beadhive import heartbeat_report, heartbeat_sender

    monkeypatch.setattr(heartbeat_report, "send_cached_beat", lambda free_sessions: "digest")
    # The marker is written only where the cache is on (bh-sfp9o.6).
    monkeypatch.setattr(config, "load_host", lambda: {"hq": {"sql": {"enabled": True}}})
    assert heartbeat_sender._beat(0) == "digest"
    assert hq_tenure_cache.last_heartbeat() is None
    monkeypatch.setattr(
        config, "load_host", lambda: {"hq": {"sql": {"enabled": True}, "tenure_cache": True}}
    )
    assert heartbeat_sender._beat(0) == "digest"
    assert hq_tenure_cache.last_heartbeat() is not None


# ---- the eligibility boundary --------------------------------------------------------------------


def _loads(monkeypatch, host):
    """`config.load_host` answers `host`."""
    monkeypatch.setattr(config, "load_host", lambda: host)


def _wire_boundary(monkeypatch, host, verdicts):
    """`config.load_host` and a counting live `decision_for` returning `verdicts[-1]`."""
    _loads(monkeypatch, host)
    reads = []

    def decision_for(host_id, hive=None, **_kwargs):
        reads.append(host_id)
        if verdicts[-1] is UNREACHABLE:
            frame_eligibility._note_read_failure(_outage())
        return verdicts[-1]

    monkeypatch.setattr(frame_eligibility, "decision_for", decision_for)
    return reads


ALLOWED = EligibilityDecision((("authority_available", True), ("not_cordoned", True)))
CORDONED = EligibilityDecision((("authority_available", True), ("not_cordoned", False)))
UNREACHABLE = EligibilityDecision((("authority_available", False),))
HIVE = {"prefix": PREFIX, "repo": "beadhive"}


def test_author_reads_the_daemon_decision_with_no_hq_read(tmp_path, monkeypatch):
    host = _host(tmp_path)
    clock = Clock()
    monkeypatch.setattr(hq_tenure_cache, "clock", clock)
    _learn(VERIFIED)
    _record_with_decisions(host, clock)
    reads = _wire_boundary(monkeypatch, host, [CORDONED])
    clock.advance(10)
    frame_eligibility.require_eligible(FRAME, HIVE, capability=AUTHOR)
    assert reads == []  # served by the cache; the live verdict (cordoned) was never read
    # verified keeps main's full checks for claim (bh-sfp9o.6): it reads live, as execute does
    for capability in (CLAIM, EXECUTE):
        with pytest.raises(EligibilityError, match="not_cordoned"):
            frame_eligibility.require_eligible(FRAME, HIVE, capability=capability)
    assert reads == [FRAME, FRAME]


def test_claim_reads_the_daemon_decision_under_a_profile_that_narrows_it(tmp_path, monkeypatch):
    host = _host(tmp_path)
    clock = Clock()
    monkeypatch.setattr(hq_tenure_cache, "clock", clock)
    _learn(TRUSTED)
    _record_with_decisions(host, clock)
    reads = _wire_boundary(monkeypatch, host, [CORDONED])
    clock.advance(10)
    for capability in (AUTHOR, CLAIM):
        frame_eligibility.require_eligible(FRAME, HIVE, capability=capability)
    assert reads == []


def test_attested_keeps_the_fresh_reread_so_a_cordon_lands_on_the_next_command(
    tmp_path, monkeypatch
):
    host = _host(tmp_path)
    clock = Clock()
    monkeypatch.setattr(hq_tenure_cache, "clock", clock)
    _learn(ATTESTED)
    _record_with_decisions(host, clock)
    verdicts = [ALLOWED]
    reads = _wire_boundary(monkeypatch, host, verdicts)
    clock.advance(10)
    frame_eligibility.require_eligible(FRAME, HIVE, capability=AUTHOR)
    verdicts.append(CORDONED)  # the operator cordons the frame at HQ
    with pytest.raises(EligibilityError, match="not_cordoned"):
        frame_eligibility.require_eligible(FRAME, HIVE, capability=AUTHOR)
    assert reads == [FRAME, FRAME]


def test_an_unreachable_live_read_falls_back_to_the_cached_decision(tmp_path, monkeypatch):
    host = _host(tmp_path)
    clock = Clock()
    monkeypatch.setattr(hq_tenure_cache, "clock", clock)
    _learn(TRUSTED)
    _record_with_decisions(host, clock)
    reads = _wire_boundary(monkeypatch, host, [UNREACHABLE])
    policy = _policy(TRUSTED, host)
    clock.advance(policy.tenure_s - 1)  # within tenure, the record no longer fresh
    assert frame_eligibility.require_eligible(FRAME, HIVE, capability=EXECUTE).allowed
    clock.advance(2)  # lapsed: execute refuses, author continues under trusted
    with pytest.raises(EligibilityError, match="tenure_current"):
        frame_eligibility.require_eligible(FRAME, HIVE, capability=EXECUTE)
    assert frame_eligibility.require_eligible(FRAME, HIVE, capability=AUTHOR).allowed
    assert len(reads) == 3


def test_an_explicit_clock_or_another_frame_always_reads_live(tmp_path, monkeypatch):
    host = _host(tmp_path)
    clock = Clock()
    monkeypatch.setattr(hq_tenure_cache, "clock", clock)
    _learn(VERIFIED)
    _record_with_decisions(host, clock)
    reads = _wire_boundary(monkeypatch, host, [ALLOWED])
    frame_eligibility.require_eligible(FRAME, HIVE, capability=AUTHOR, at=T0)
    frame_eligibility.require_eligible("frame-2", HIVE, capability=AUTHOR)
    frame_eligibility.require_eligible(FRAME, HIVE)
    assert reads == [FRAME, "frame-2", FRAME]


# ---- config_store: ordinary reads use the cache, publication never does ------------------------


def _sql_home(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    host = config.config_path()
    host.parent.mkdir(parents=True, exist_ok=True)
    binding = {
        "enabled": True,
        "reader": {
            "host": "sql.example.test",
            "database": "beadhive_hq_config",
            "user": "reader",
            "server_name": "sql.example.test",
            "ca_file": str(tmp_path / "ca.pem"),
            "credential": {
                "config_path": str(tmp_path / "fnox.toml"),
                "profile": "test",
                "key": "SQL_READER",
            },
        },
        "floor_path": str(tmp_path / "floor.json"),
        "backend_identity": "fixture",
        "generation": "fixture-generation",
        "initial_revision": "a" * 32,
    }
    # The cache on explicitly (no trust profile is learned here; bh-sfp9o.6).
    host.write_text(json.dumps({"hq": {"sql": binding, "tenure_cache": True}}))
    config_store.clear_load_cache()
    return {"hq": {"sql": binding, "tenure_cache": True}}


def test_eleven_effective_loads_cost_one_hq_read(tmp_path, monkeypatch):
    from beadhive import hq_control_plane

    host = _sql_home(tmp_path, monkeypatch)
    reads = []

    def attach(*, bootstrap):
        reads.append(1)
        _floor(host, "h1")
        return None, _snapshot("h1", "hq:\n  mode: dolt-server\nwork:\n  validate_cmd: central\n")

    monkeypatch.setattr(hq_control_plane, "attach_fleet_config", attach)
    for _ in range(11):
        assert config.load()["work"]["validate_cmd"] == "central"
        assert config.load_fleet()["work"]["validate_cmd"] == "central"
    assert reads == [1]
    # A fleet mutation (publication) reads HQ live even with a current cache.
    with config_store.fleet_mutation(config._facade()):
        pass
    assert reads == [1, 1]


ALLOWED_IMPORTERS = {
    "config_store",
    "frame_eligibility",
    "heartbeat_sender",
    "host_daemon",
    "hq_tenure_cache",
    "hq_tenure_refresh",
    "hq_why_layer_tenure",
}
#: Modules that own the placement CAS, state pushes and authority writes: none may consult the
#: cache (ADR section 3, "Not cached").
NEVER_CACHED = (
    "hq_sql_placement",
    "hq_placement_ops",
    "hq_placement_cli",
    "host_lease",
    "director_failover",
    "hq_authority_cli",
    "hq_authority_fleet_mode",
    "hq_sql_operator",
    "hq_seed",
    "hq_migrate_cli",
    "molecule",
    "work",
    "work_assignment",
    "push_state",
)


def _imports_tenure_cache(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names = {alias.name for alias in node.names}
            if (node.module or "").endswith("hq_tenure_cache") or "hq_tenure_cache" in names:
                return True
        elif isinstance(node, ast.Import):
            if any(alias.name.endswith("hq_tenure_cache") for alias in node.names):
                return True
    return False


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_architecture_no_cache_for_placement_pushes_or_authority_writes():
    importers = {path.stem for path in SRC.rglob("*.py") if _imports_tenure_cache(path)}
    assert importers <= ALLOWED_IMPORTERS, importers - ALLOWED_IMPORTERS
    assert not importers & set(NEVER_CACHED)
    # Inside config_store only the ordinary effective reads take the cached path: every
    # publication, seed, backend switch and readback reads HQ live.
    tree = ast.parse((SRC / "config_store.py").read_text(encoding="utf-8"))
    cached = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(
            isinstance(call, ast.Call) and getattr(call.func, "id", "") == "_effective_sql_snapshot"
            for call in ast.walk(node)
        )
    }
    assert cached == {"load_fleet", "_load_sql"}


# ---- daemon wiring -------------------------------------------------------------------------------


def test_the_daemon_component_runs_the_refresher_in_a_thread_until_shutdown():
    import asyncio

    ran = []

    class Refresher:
        def run(self, wait):
            ran.append("started")
            while not wait(60):  # woken by shutdown, never by elapsed time
                pass
            ran.append("stopped")

    component = hq_tenure_refresh.TenureLoop(Refresher()).component()
    assert component.name == "hq-tenure-cache"

    async def lifecycle():
        async with component.lifespan(None):
            while not ran:
                await asyncio.sleep(0)

    asyncio.run(lifecycle())
    assert ran == ["started", "stopped"]


def test_the_daemon_builds_no_tenure_loop_without_sql_hq(monkeypatch):
    from beadhive import host_daemon

    monkeypatch.setattr(config, "load_host", lambda: {"hq": {"sql": {"enabled": False}}})
    assert host_daemon._tenure_loop() is None
    monkeypatch.setattr(config, "load_host", lambda: {"hq": {"sql": {"enabled": True}}})
    assert host_daemon._tenure_loop() is None  # no profile learned, cache unset (bh-sfp9o.6)
    monkeypatch.setattr(
        config, "load_host", lambda: {"hq": {"sql": {"enabled": True}, "tenure_cache": True}}
    )
    assert isinstance(host_daemon._tenure_loop(), hq_tenure_refresh.TenureLoop)


# ---- bh hq why --------------------------------------------------------------------------------


def test_hq_why_reports_the_cache_and_refuses_publish_after_the_lapse(tmp_path, monkeypatch):
    from beadhive import hq_why
    from beadhive.hq_why_layer_tenure import check_tenure

    host = _host(tmp_path)
    clock = Clock()
    monkeypatch.setattr(hq_tenure_cache, "clock", clock)
    monkeypatch.setattr(config, "load_host", lambda: host)
    _learn(TRUSTED)
    assert check_tenure(hq_why.WhyContext(PREFIX, PUBLISH)).status == hq_why.SKIPPED
    live, refresher = _record_with_decisions(host, clock)
    verdict = check_tenure(hq_why.WhyContext(PREFIX, PUBLISH))
    assert verdict.status == hq_why.OK and "revision h1" in verdict.summary
    live.error = _outage()
    clock.advance(_policy(TRUSTED, host).tenure_s + 1)
    refresher.refresh()  # the daemon finds HQ unreachable past the tenure
    refused = check_tenure(hq_why.WhyContext(PREFIX, PUBLISH))
    assert (refused.status, refused.code) == (hq_why.REFUSED, "tenure_lapsed")
    assert refused.command.endswith("doctor")
    assert check_tenure(hq_why.WhyContext(PREFIX, AUTHOR)).status == hq_why.OK
    assert "tenure" in [layer.name for layer in hq_why.layers()]


# ---- a failed login is not an outage (bh-h1gt9d) -----------------------------------------------


def _packet(seq: int, payload: bytes) -> bytes:
    return len(payload).to_bytes(3, "little") + bytes([seq]) + payload


def _error_packet(seq: int, code: int) -> bytes:
    return _packet(seq, b"\xff" + code.to_bytes(2, "little") + b"#28000planted")


#: Protocol 41, secure connection, database and auth-plugin capabilities.
_CAPABILITIES = 0x0008_8208
_CLIENT_SSL = 0x0800


def _greeting(capabilities: int) -> bytes:
    return _packet(
        0,
        b"\x0a8.0.0-planted\0"
        + (1).to_bytes(4, "little")
        + b"saltsalt\0"
        + (capabilities & 0xFFFF).to_bytes(2, "little")
        + b"\x21\x02\x00"
        + (capabilities >> 16).to_bytes(2, "little")
        + b"\x15"
        + bytes(10)
        + b"saltsaltsalt\0mysql_native_password\0",
    )


class PlantedServer:
    """A MySQL server on a loopback port that answers one way: an error instead of a greeting
    (`greeting`), an error to the login (`login`), or a good login, `answered` statements and
    then `statement` (an error code) or a dropped connection. `silent` names the point from
    which it says nothing and waits for the client to leave; `hang_up` closes at once."""

    def __init__(
        self,
        *,
        greeting=None,
        login=None,
        statement=None,
        answered=1,
        tls=None,
        silent=None,
        hang_up=False,
    ):
        self.greeting, self.login, self.statement = greeting, login, statement
        self.silent, self.hang_up = silent, hang_up
        self.answered, self.tls = answered, tls
        self.connections = 0
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(16)
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.listener.close()

    def _accept(self):
        while True:
            try:
                peer, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(peer,), daemon=True).start()

    def _serve(self, peer):
        with contextlib.suppress(OSError, ssl.SSLError), peer:
            peer.settimeout(10)

            def wait_for_the_client_to_leave():
                while peer.recv(4096):
                    pass

            if self.hang_up:
                return
            if self.silent == "greeting":
                wait_for_the_client_to_leave()
                return
            if self.greeting is not None:
                peer.sendall(_error_packet(0, self.greeting))
                return
            encrypted = self.tls is not None or self.silent == "tls"
            peer.sendall(_greeting(_CAPABILITIES | (_CLIENT_SSL if encrypted else 0)))
            if self.silent == "tls":
                wait_for_the_client_to_leave()
                return
            if self.tls is not None:
                peer.recv(36)  # the client's SSL request
                with self.tls.wrap_socket(peer, server_side=True) as secured:
                    secured.recv(4096)
                return
            peer.recv(4096)
            if self.silent == "login":
                wait_for_the_client_to_leave()
                return
            if self.login is not None:
                peer.sendall(_error_packet(2, self.login))
                return
            ok = b"\x00\x00\x00\x02\x00\x00\x00"
            peer.sendall(_packet(2, ok))
            for _ in range(self.answered):
                peer.recv(4096)
                peer.sendall(_packet(1, ok))
            peer.recv(4096)
            if self.silent == "statement":
                wait_for_the_client_to_leave()
            if self.statement is not None:
                peer.sendall(_error_packet(1, self.statement))


def _certificate(directory: Path, name: str) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / f"{name}.pem", directory / f"{name}.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


class _Broker:
    def get(self, _reference, *, deadline):
        return "planted-dummy"


def _config_read(
    port: int,
    *,
    host: str = "127.0.0.1",
    ca_file: Path | None = None,
    read_timeout: int = 5,
    connect_timeout: int = 5,
    operation_timeout: int = 10,
):
    """The committed-config read through the real transport and PyMySQL."""
    binding = {
        "host": host,
        "port": port,
        "database": "hq",
        "user": "planted",
        "tls_mode": "disabled" if ca_file is None else "required",
        "credential": {"config_path": "/planted", "profile": "p", "key": "k"},
        "connect_timeout": connect_timeout,
        "read_timeout": read_timeout,
        "write_timeout": 5,
        "operation_timeout": operation_timeout,
    }
    if ca_file is not None:
        binding.update(server_name="127.0.0.1", ca_file=str(ca_file))
    store = hq_sql_config.SqlFleetConfigRevisionStore(
        {"reader": binding}, broker=_Broker(), sleep=lambda _s: None
    )
    return lambda *_: store.load_snapshot()


def _refused_port() -> int:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


def _connect_times_out(monkeypatch):
    class TimingOut(socket.socket):
        def connect(self, _address):
            raise TimeoutError("timed out")

    monkeypatch.setattr(hq_sql_transport.socket, "socket", TimingOut)


#: name -> the planted server's behaviour: HQ was reached, or the failure proves nothing.
NOT_AN_OUTAGE = {
    "wrong password (1045)": {"login": 1045},
    "no database grant (1044)": {"login": 1044},
    "unknown database (1049)": {"login": 1049},
    "account locked (3118)": {"login": 3118},
    "too many connections (1040)": {"greeting": 1040},
    "host not allowed (1130)": {"greeting": 1130},
    "host blocked (1129)": {"greeting": 1129},
    "statement denied (1142)": {"statement": 1142},
    "lost mid-query (2013)": {},
    "lost in session setup (2013)": {"answered": 0},
    "certificate": {"tls": True},
    "closed before the greeting": {"hang_up": True},
    "silent in the TLS handshake": {"silent": "tls"},
    "silent after the login": {"silent": "login"},
    "silent after a statement": {"silent": "statement"},
}
OUTAGE = (
    "refused",
    "timed out",
    "name not resolved",
    "name lookup timed out",
    "silent before the greeting",
)


@pytest.fixture
def failing_read(tmp_path, monkeypatch):
    """``name -> a real config read that fails that way``."""
    monkeypatch.setattr(hq_sql_guard, "guard_sql_open", lambda *_: None)
    servers = []

    def plant(name: str):
        if name == "refused":
            return _config_read(_refused_port())
        if name == "timed out":
            _connect_times_out(monkeypatch)
            return _config_read(3306)
        if name == "name not resolved":
            # ``.invalid`` never resolves (RFC 2606); the resolver is a real subprocess.
            return _config_read(3306, host="hq.invalid")
        if name == "name lookup timed out":

            def out_of_time(*_a, **_k):
                raise TimeoutError()

            # What the bounded resolver raises when our deadline passes first.
            monkeypatch.setattr(hq_sql_transport, "_capture_limited", out_of_time)
            return _config_read(3306, host="hq.invalid")
        if name == "silent before the greeting":
            monkeypatch.setattr(hq_sql_config, "CONFIG_READ_ATTEMPTS", 1)
            servers.append(PlantedServer(silent="greeting"))
            return _config_read(servers[-1].port, read_timeout=1)
        behaviour, ca_file, patience = dict(NOT_AN_OUTAGE[name]), None, 5
        if "silent" in behaviour:
            # Long enough that the parts it does answer are never late.
            monkeypatch.setattr(hq_sql_config, "CONFIG_READ_ATTEMPTS", 1)
            patience = 2
            if behaviour["silent"] == "tls":
                ca_file, _ = _certificate(tmp_path, "trusted")
        if behaviour.pop("tls", False):
            cert, key = _certificate(tmp_path, "served")
            ca_file, _ = _certificate(tmp_path, "trusted")
            behaviour["tls"] = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            behaviour["tls"].load_cert_chain(cert, key)
        servers.append(PlantedServer(**behaviour))
        return _config_read(servers[-1].port, ca_file=ca_file, read_timeout=patience)

    yield plant
    for server in servers:
        server.close()


def _stale_cache(tmp_path, monkeypatch, profile=TRUSTED):
    """A host under `profile` with a planted cache that is no longer current (so the next
    command reads HQ) and still within tenure."""
    host = _host(tmp_path)
    clock = Clock()
    monkeypatch.setattr(hq_tenure_cache, "clock", clock)
    _learn(profile)
    _record_with_decisions(host, clock)
    clock.advance(_policy(profile, host).stale_after + 1)
    return host, clock


def _boundary_over(monkeypatch, host, read):
    """The real ``decision_for`` over a plane whose manifest read is `read`."""

    class Plane:
        config_backend = "sql"

        def load_host_manifest(self, _host_id):
            read()
            raise AssertionError("the planted read succeeded")

    _loads(monkeypatch, host)
    monkeypatch.setattr(hq_control_plane, "control_plane", lambda *_a, **_k: Plane())


@pytest.mark.parametrize("name", [*NOT_AN_OUTAGE, *OUTAGE])
def test_the_cache_serves_the_config_read_only_when_hq_was_not_reached(
    tmp_path, monkeypatch, capsys, failing_read, name
):
    host, clock = _stale_cache(tmp_path, monkeypatch)
    read = failing_read(name)
    if name in OUTAGE:
        assert hq_tenure_cache.read_snapshot(host, read, now=clock.now).commit_revision == "h1"
        assert "HQ unreachable" in capsys.readouterr().err
        return
    with pytest.raises(hq_sql_config.SqlConfigUnavailable) as raised:
        hq_tenure_cache.read_snapshot(host, read, now=clock.now)
    message = str(raised.value)
    assert "hq.example.test:3308" in message and "elected-tenure cache is not used" in message
    assert (
        "hq.sql.reader in " in message and "config.yaml" in message and "fnox --config" in message
    )
    assert "planted" not in message  # neither the user nor the server's text
    assert "HQ unreachable" not in capsys.readouterr().err


@pytest.mark.parametrize("name", [*NOT_AN_OUTAGE, *OUTAGE])
def test_the_eligibility_boundary_uses_the_cache_only_when_hq_was_not_reached(
    tmp_path, monkeypatch, capsys, failing_read, name
):
    host, _clock = _stale_cache(tmp_path, monkeypatch)
    _boundary_over(monkeypatch, host, failing_read(name))
    if name in OUTAGE:
        assert frame_eligibility.require_eligible(FRAME, HIVE, capability=AUTHOR).allowed
        assert "HQ unreachable" in capsys.readouterr().err
        return
    with pytest.raises(EligibilityError, match="authority_available") as raised:
        frame_eligibility.require_eligible(FRAME, HIVE, capability=AUTHOR)
    assert "cached decision does not apply" in str(raised.value)
    assert "HQ unreachable" not in capsys.readouterr().err


@pytest.mark.parametrize("name", [*NOT_AN_OUTAGE, *OUTAGE])
def test_the_daemon_records_hq_unreachable_only_when_hq_was_not_reached(
    tmp_path, monkeypatch, failing_read, name
):
    host = _host(tmp_path)
    clock = Clock()
    _learn(TRUSTED)
    _live, refresher = _record_with_decisions(host, clock)
    read = failing_read(name)
    refresher.load_live = lambda _h: read()
    clock.advance(10)
    assert not refresher.refresh().ok
    assert (hq_tenure_cache.load().unreachable_since is not None) is (name in OUTAGE)


def test_a_refusal_ends_the_outage_the_daemon_recorded(tmp_path, failing_read):
    host = _host(tmp_path)
    clock = Clock()
    _learn(TRUSTED)
    _live, refresher = _record_with_decisions(host, clock)
    for name, offline in (("refused", True), ("wrong password (1045)", False)):
        read = failing_read(name)
        refresher.load_live = lambda _h, read=read: read()
        clock.advance(10)
        refresher.refresh()
        assert (hq_tenure_cache.load().unreachable_since is not None) is offline


def test_the_lapse_refusal_from_a_recorded_outage_still_counts_as_unreachable(tmp_path):
    """No live read happens then: the daemon's record is the proof, so the eligibility
    boundary still answers with the lapse rule."""
    host = _host(tmp_path)
    clock = Clock()
    _learn(VERIFIED)
    live, refresher = _record_with_decisions(host, clock)
    live.error = _outage()
    clock.advance(_policy(VERIFIED, host).tenure_s + 1)
    refresher.refresh()
    with pytest.raises(hq_sql_config.SqlConfigUnavailable) as raised:
        hq_tenure_cache.read_snapshot(host, live, now=clock.now, policy=_policy(VERIFIED, host))
    assert frame_eligibility.hq_unreachable(raised.value)


def test_nested_read_failure_blocks_hand_their_errors_outwards():
    error = _outage()
    with frame_eligibility.read_failures() as outer:
        with frame_eligibility.read_failures() as inner:
            frame_eligibility._note_read_failure(error)
    assert inner == outer == [error]


@pytest.mark.parametrize(
    "noted",
    [(), (_outage(), hq_sql_config.SqlConfigUnavailable("an answer"))],
    ids=["no-failed-read", "one-refusal-among-outages"],
)
def test_the_boundary_needs_every_failed_read_to_be_an_outage(tmp_path, monkeypatch, noted):
    host, _clock = _stale_cache(tmp_path, monkeypatch)
    _wire_boundary(monkeypatch, host, [ALLOWED])

    def decision_for(_host_id, _hive=None, **_kwargs):
        for error in noted:
            frame_eligibility._note_read_failure(error)
        return UNREACHABLE

    monkeypatch.setattr(frame_eligibility, "decision_for", decision_for)
    with pytest.raises(EligibilityError, match="authority_available"):
        frame_eligibility.require_eligible(FRAME, HIVE, capability=AUTHOR)


# ---- review of bh-h1gt9d: the deadline, judgements and retries --------------------------------


def test_our_deadline_ending_the_connect_is_an_outage(monkeypatch):
    """``_abort_at_deadline`` closes the socket, so the connect raises ``Bad file descriptor``.
    The timer is fired from inside the connect, so nothing waits."""
    monkeypatch.setattr(hq_sql_guard, "guard_sql_open", lambda *_: None)
    monkeypatch.setattr(hq_sql_config, "CONFIG_READ_ATTEMPTS", 1)
    timers = []

    class Timer:
        daemon = False

        def __init__(self, _interval, abort):
            self.abort = abort
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            pass

    class NeverAnswers(socket.socket):
        def connect(self, _address):
            timers[-1].abort()
            raise OSError(errno.EBADF, "Bad file descriptor")

    monkeypatch.setattr(hq_sql_transport.threading, "Timer", Timer)
    monkeypatch.setattr(hq_sql_transport.socket, "socket", NeverAnswers)
    binding = {"connect_timeout": 2, "operation_timeout": 2}
    with pytest.raises(hq_sql_config.SqlConfigUnavailable) as raised:
        _config_read(3306, **binding)()
    assert hq_sql_transport.hq_unreachable(raised.value)


def _server_error(code: int) -> Exception:
    packet = b"\xff" + code.to_bytes(2, "little") + b"#28000planted"
    try:
        pymysql.err.raise_mysql_exception(packet)
    except pymysql.err.Error as exc:
        return exc


def _read_failure(cause: BaseException | None) -> hq_sql_config.SqlConfigUnavailable:
    error = hq_sql_config.SqlConfigUnavailable("committed HQ configuration unavailable")
    error.__context__ = cause
    return error


JUDGED = (1044, 1045, 1049, 1129, 1130, 1142, 3118)
NOT_JUDGED = (1040, 1053, 1203, 1205, 1213, 1317, 3024, 2003, 2013)


@pytest.mark.parametrize("code", JUDGED + NOT_JUDGED)
def test_which_server_errors_are_a_judgement(code):
    assert hq_sql_transport.hq_judged(_read_failure(_server_error(code))) is (code in JUDGED)


def test_a_judgement_cancels_an_older_outage_mark():
    refusal = _server_error(1045)
    refusal.__context__ = _outage()
    assert not hq_sql_transport.hq_unreachable(_read_failure(refusal))


@pytest.mark.parametrize(("code", "attempts"), [(1045, 1), (1040, 3)])
def test_a_judged_refusal_is_not_tried_again(monkeypatch, code, attempts):
    """So an outage that follows cannot hide it; a busy server that then goes away is an
    outage."""
    store = hq_sql_config.SqlFleetConfigRevisionStore(
        {"reader": {"host": "h", "port": 1}}, sleep=lambda _s: None
    )
    script = [_read_failure(_server_error(code)), _outage(), _outage()]
    seen = []

    def once(**_kwargs):
        seen.append(1)
        raise script[len(seen) - 1]

    for read in (once, None):
        seen.clear()
        if read is None:
            attempt = lambda: hq_tenure_cache.live_with_retry(once)  # noqa: E731
        else:
            monkeypatch.setattr(store, "_load_snapshot_once", once)
            attempt = store.load_snapshot
        with pytest.raises(hq_sql_config.SqlConfigUnavailable) as raised:
            attempt()
        assert len(seen) == attempts
        assert hq_sql_transport.hq_unreachable(raised.value) is (code == 1040)


def test_a_judged_login_is_tried_once_for_a_while(tmp_path):
    host = _host(tmp_path)
    live = Live(host)
    live.error = _read_failure(_server_error(1045))
    for moment in (0, 1, hq_tenure_cache.JUDGED_MEMO_S - 1):
        with pytest.raises(hq_sql_config.SqlConfigUnavailable, match="is not used"):
            hq_tenure_cache.read_snapshot(host, live, now=T0 + moment)
    assert live.calls == 1
    with pytest.raises(hq_sql_config.SqlConfigUnavailable):
        hq_tenure_cache.read_snapshot(host, live, now=T0 + hq_tenure_cache.JUDGED_MEMO_S)
    assert live.calls == 2


def test_the_second_hive_local_read_does_not_carry_the_first_outage(tmp_path, monkeypatch):
    host = _host(tmp_path)

    def attachment(_api, _host, *, hive_local=False):
        if hive_local:
            raise _read_failure(_server_error(2013))
        raise _outage()

    monkeypatch.setattr(config_store, "_sql_attachment", attachment)
    with pytest.raises(hq_sql_config.SqlConfigUnavailable) as raised:
        config_store._effective_sql_snapshot(None, host, hive_local=True)
    assert not hq_sql_transport.hq_unreachable(raised.value)


#: ``bh`` over a planted HOST whose HQ login is refused; the credential is a planted dummy.
_PLANTED_BH = """
import sys
from beadhive import hq_sql_transport
hq_sql_transport.FnoxBroker.get = lambda self, ref, *, deadline: "planted-dummy"
from beadhive.bootstrap.cli import main
sys.argv = ["bh", *sys.argv[1:]]
sys.exit(main())
"""


@pytest.mark.parametrize(
    ("argv", "code", "says"),
    [
        (["--help"], 0, "Usage"),
        (["plugin", "--help"], 0, "Usage"),
        (["config", "get", "hq.sql.reader.host"], 0, "127.0.0.1"),
        (["config", "path"], 0, "config.yaml"),
        (["config", "get", "work.validate_cmd"], 1, "elected-tenure cache is not used"),
        (["config", "set", "hq.tenure_cache", "false"], 1, "elected-tenure cache is not used"),
        (["doctor"], 1, "elected-tenure cache is not used"),
        (["plugin", "list"], 1, "elected-tenure cache is not used"),
        (["bd", "close", "bh-1"], 1, "elected-tenure cache is not used"),
    ],
    ids=lambda value: "-".join(value) if isinstance(value, list) else "",
)
def test_a_refused_login_leaves_bh_usable(tmp_path, argv, code, says):
    server = PlantedServer(login=1045)
    home = tmp_path / "bh"
    home.mkdir()
    binding = {
        "enabled": True,
        "reader": {
            "host": "127.0.0.1",
            "port": server.port,
            "database": "hq",
            "user": "planted",
            "tls_mode": "disabled",
            "credential": {"config_path": "/planted", "profile": "p", "key": "K"},
        },
        "floor_path": str(tmp_path / "floor.json"),
        "backend_identity": "fixture",
        "generation": "g",
        "initial_revision": "a" * 32,
    }
    (home / "config.yaml").write_text(json.dumps({"hq": {"sql": binding, "tenure_cache": True}}))
    (home / ".setup-complete").write_text("")
    env = {"HOME": str(tmp_path), "BH_HOME": str(home), "PATH": os.environ["PATH"]}
    try:
        done = subprocess.run(
            [sys.executable, "-c", _PLANTED_BH, *argv],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        server.close()
    output = done.stdout + done.stderr
    assert done.returncode == code, output
    assert "Traceback" not in output
    assert says in output
    assert server.connections == 1, output
    if code:
        assert str(home / "config.yaml") in output and "fnox --config" in output


@pytest.mark.reads_repo(paths=["docs/HQ.md"])
def test_the_advice_never_prints_the_password():
    """People run it in shared terminals and recorded sessions; ``--if-missing error`` keeps a
    declared secret that cannot be resolved from reading as found."""
    advice = hq_tenure_cache.binding_advice("hq.sql.reader")
    assert "--if-missing error get <key> > /dev/null && echo credential found`" in advice
    assert advice.count(" get <key>") == 1
    doc = (Path(__file__).resolve().parents[1] / "docs" / "HQ.md").read_text(encoding="utf-8")
    refusal = " ".join(doc.split("**After a refusal.**")[1].split("\n\n")[0].split())
    assert "--if-missing error get <key> > /dev/null && echo credential found`" in refusal
    assert refusal.count(" get <key> >") == 1
