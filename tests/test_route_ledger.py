"""The route ledger, capacity, orphans, circuit breaker and producer cross-check.

Routing ADR D6 and D7; failure-mode rows 2, 9-13, 16, 18, 27 (the ledger's share of each)."""

from __future__ import annotations

import json
import threading
from dataclasses import replace

import pytest

from beadhive.modules.config.contracts import ValidationRoutingConfig
from beadhive.modules.work.application import route_ledger as rl
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.application.route_ledger import (
    HealthCache,
    LedgerEntry,
    Owner,
    RouteLedger,
    attest_checked,
    current_owner,
    owner_verifiable,
    producer_problem,
    run_binding_problem,
)
from beadhive.modules.work.application.validation_routing import (
    Durations,
    NoRoute,
    Route,
    RouteJob,
    route,
)
from beadhive.modules.work.contracts.remote_backend import RemoteBackendError
from beadhive.modules.work.contracts.trust_seam import (
    Accepted,
    Advisory,
    AdvisoryOnly,
    BackendEntry,
    RemoteResult,
)
from beadhive.modules.work.domain.remote_validation import KeyRequest, RemoteRequest

TREE = "a" * 40
COMMIT = "b" * 40
HASH = "c" * 16
ME = Owner(pid=100, start="linux:1")
DEAD = Owner(pid=200, start="linux:2")


class Clock:
    def __init__(self, at: float = 1000.0) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at


def table(*entries: dict, **top) -> ValidationRoutingConfig:
    return ValidationRoutingConfig.model_validate(
        {"enabled": True, "backends": list(entries), **top}
    )


def gh(name="gh", **kw) -> dict:
    kw.setdefault("repository", "o/r")
    kw.setdefault("dispatch", "main-with-input")
    return {"name": name, "type": "gh-actions", **kw}


def loc(name="loc", **kw) -> dict:
    return {"name": name, "type": "local", **kw}


class Counts:
    """A trust policy that counts every entry and accepts every attestation."""

    def __init__(self) -> None:
        self.attested = 0

    def counts(self, entry, key, boundary):
        return True

    def attest(self, entry, key, boundary, tree, cmd_hash, result):
        self.attested += 1
        return Accepted(entry=entry, key=key, boundary=boundary, tree=tree, cmd_hash=cmd_hash)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def ledger(tmp_path, clock):
    return RouteLedger(
        tmp_path / "routes",
        now=clock,
        owner=lambda: ME,
        alive=lambda o: o == ME,
        verifiable=lambda o: True,
    )


@pytest.fixture
def fake(tmp_path):
    return FakeRemoteBackend(workdir=tmp_path / "work", name="gh", repository="o/r")


def submit(fake, ledger, *keys, bead="bh-x", purpose="gate", jobs=1):
    request = RemoteRequest(
        tree=TREE,
        commit=COMMIT,
        bead=bead,
        requester="dev",
        keys=keys or (KeyRequest("unit"),),
        max_parallel=4,
    )
    ref = fake.submit(request)
    return ledger.open(
        ref, type="gh-actions", purpose=purpose, keys=[k.key for k in request.keys], jobs=jobs
    )


def routed(tbl, obs, key="unit", purpose="gate"):
    return route(RouteJob(key, "submit", purpose=purpose), tbl, obs, Counts(), Durations())


# --- the ledger -----------------------------------------------------------------------------


def test_open_records_the_request_and_survives_a_restart(ledger, fake, tmp_path, clock):
    entry = submit(fake, ledger, KeyRequest("unit", 2), jobs=3)
    assert entry.owner == ME and entry.opened_at == 1000.0 and entry.state == "open"
    path = tmp_path / "routes" / "gh" / f"{entry.job}.json"
    data = json.loads(path.read_text())
    assert data["ref"]["head_sha"] == entry.ref.head_sha and data["jobs"] == 3
    assert data["keys"] == ["unit"] and data["type"] == "gh-actions"
    # a new process (a new RouteLedger on the same root) sees it
    again = RouteLedger(tmp_path / "routes", now=clock, owner=lambda: DEAD)
    assert again.entries() == [entry]
    assert again.find(entry.ref) == entry
    assert again.in_flight() == {"gh": 3}


def test_close_removes_the_entry_and_frees_capacity(ledger, fake):
    entry = submit(fake, ledger, jobs=2)
    ledger.close(entry)
    ledger.close(entry)  # idempotent
    assert ledger.entries() == [] and ledger.in_flight() == {}
    assert ledger.find(entry.ref) is None


def test_gate_and_shadow_of_one_run_are_separate_entries(ledger, fake):
    gate = submit(fake, ledger)
    shadow = submit(fake, ledger, purpose="shadow")
    assert gate.job != shadow.job
    assert ledger.in_flight() == {"gh": 2}


def test_in_flight_sums_per_entry_across_backends(ledger, tmp_path):
    other = FakeRemoteBackend(workdir=tmp_path / "w2", name="gh2", repository="o/r")
    submit(FakeRemoteBackend(workdir=tmp_path / "w1", name="gh", repository="o/r"), ledger, jobs=4)
    submit(other, ledger, jobs=2)
    assert ledger.in_flight() == {"gh": 4, "gh2": 2}


def test_open_rejects_zero_jobs(ledger, fake):
    with pytest.raises(ValueError):
        submit(fake, ledger, jobs=0)


def test_a_malformed_file_is_not_an_entry(ledger, fake, tmp_path):
    submit(fake, ledger)
    (tmp_path / "routes" / "gh" / "junk.json").write_text("{not json")
    assert len(ledger.entries()) == 1


# --- capacity (D6, row 2) -------------------------------------------------------------------


def test_ledger_in_flight_makes_a_remote_skip_not_queue(ledger, fake):
    tbl = table(gh(max_parallel=4, shards={"unit": 2}), loc())
    submit(fake, ledger, jobs=2)  # 2 of 4 used; a 2-shard key charges 3 -> 5 > 4
    decision = routed(tbl, ledger.observation(tbl))
    assert isinstance(decision, Route) and decision.backend.name == "loc"
    assert [(s.name, s.reason) for s in decision.skipped] == [("gh", "at capacity")]


def test_remote_with_room_still_takes_the_key(ledger, fake):
    tbl = table(gh(max_parallel=4, shards={"unit": 2}), loc())
    submit(fake, ledger, jobs=1)  # 1 + 3 == 4
    decision = routed(tbl, ledger.observation(tbl))
    assert isinstance(decision, Route) and decision.backend.name == "gh"


def test_local_max_queued_reads_the_engine_count(ledger):
    tbl = table(loc("a", max_queued=2), loc("b"))
    full = routed(tbl, ledger.observation(tbl, local_queued={"a": 2}))
    assert isinstance(full, Route) and full.backend.name == "b"
    room = routed(tbl, ledger.observation(tbl, local_queued={"a": 1}))
    assert isinstance(room, Route) and room.backend.name == "a"


def test_every_entry_full_or_unhealthy_is_dynamic_exhaustion(ledger, fake):
    tbl = table(gh(max_parallel=1), loc(max_queued=1))
    submit(fake, ledger, jobs=1)
    obs = ledger.observation(tbl, local_queued={"loc": 1})
    decision = routed(tbl, obs)
    assert isinstance(decision, NoRoute)
    assert "gh: at capacity" in decision.explain() and "loc: at capacity" in decision.explain()


def test_observation_charges_compose_with_the_ledger(ledger, fake):
    tbl = table(gh(max_parallel=2), loc())
    submit(fake, ledger, jobs=1)
    obs = ledger.observation(tbl).charged("gh", 1)
    decision = routed(tbl, obs)
    assert isinstance(decision, Route) and decision.backend.name == "loc"


def test_a_released_entry_still_counts_until_it_is_terminal(ledger, fake):
    entry = submit(fake, ledger, jobs=2)
    ledger.release(entry, "timeout")
    assert ledger.in_flight() == {"gh": 2}


# --- circuit breaker (D6, rows 9-12, 16) ----------------------------------------------------


def test_breaker_trips_after_unhealthy_after_consecutive_75s(ledger, clock):
    tbl = table(gh(), loc(), unhealthy_after=2, cooldown_s=300)
    ledger.record_outcome("gh", "unknown", tbl)
    assert "gh" not in ledger.observation(tbl).unhealthy
    ledger.record_outcome("gh", "unknown", tbl)
    obs = ledger.observation(tbl)
    assert "consecutive exit-75" in obs.unhealthy["gh"] and "300s" in obs.unhealthy["gh"]
    decision = routed(tbl, obs)
    assert isinstance(decision, Route) and decision.backend.name == "loc"


def test_a_pass_or_a_red_resets_the_count(ledger):
    tbl = table(gh(), loc(), unhealthy_after=2)
    for outcome in ("ok", "red"):
        ledger.record_outcome("gh", "unknown", tbl)
        ledger.record_outcome("gh", outcome, tbl)
        ledger.record_outcome("gh", "unknown", tbl)
        assert "gh" not in ledger.observation(tbl).unhealthy


def test_advisory_trust_answers_never_count_toward_the_breaker(ledger):
    tbl = table(gh(), loc(), unhealthy_after=2)
    for _ in range(5):
        ledger.record_outcome("gh", "advisory", tbl)
    assert "gh" not in ledger.observation(tbl).unhealthy


def test_breaker_state_is_host_wide_and_survives_restart(ledger, tmp_path, clock):
    tbl = table(gh(), loc(), unhealthy_after=1)
    ledger.record_outcome("gh", "unknown", tbl)
    again = RouteLedger(tmp_path / "routes", now=clock)
    assert "gh" in again.observation(tbl).unhealthy


def test_the_cooldown_ends_healthy_with_a_fresh_count(ledger, clock):
    tbl = table(gh(), loc(), unhealthy_after=2, cooldown_s=100)
    ledger.record_outcome("gh", "unknown", tbl)
    ledger.record_outcome("gh", "unknown", tbl)
    clock.at += 99
    assert "gh" in ledger.observation(tbl).unhealthy
    clock.at += 2
    assert "gh" not in ledger.observation(tbl).unhealthy
    ledger.record_outcome("gh", "unknown", tbl)  # one is below the threshold again
    assert "gh" not in ledger.observation(tbl).unhealthy


def test_breaker_is_per_entry(ledger):
    tbl = table(gh("a"), gh("b"), loc(), unhealthy_after=1)
    ledger.record_outcome("a", "unknown", tbl)
    assert set(ledger.observation(tbl).unhealthy) == {"a"}


def test_probe_health_and_breaker_both_make_a_remote_unhealthy(ledger):
    tbl = table(gh("a"), gh("b"), loc(), unhealthy_after=1)
    ledger.record_outcome("a", "unknown", tbl)
    obs = ledger.observation(tbl, health={"b": "gh is not authenticated", "a": None})
    assert set(obs.unhealthy) == {"a", "b"} and obs.unhealthy["b"] == "gh is not authenticated"


def test_local_entries_have_no_breaker_or_probe(ledger):
    tbl = table(loc(), unhealthy_after=1)
    assert ledger.observation(tbl, health={"loc": "boom"}).unhealthy == {}


def test_health_cache_probes_once_per_ttl():
    now = Clock(0.0)
    cache = HealthCache(60, now=now)
    calls = []

    def probe():
        calls.append(1)
        return "down"

    assert cache.check("gh", probe) == "down" and cache.check("gh", probe) == "down"
    assert len(calls) == 1
    now.at = 61
    cache.check("gh", probe)
    assert len(calls) == 2


def test_a_raising_probe_is_unhealthy_without_its_message():
    def probe():
        raise RuntimeError("ghp_PLANTEDDUMMYSECRET")

    reason = HealthCache(60, now=Clock()).check("gh", probe)
    assert reason is not None and "PLANTED" not in reason


# --- orphans (D7, rows 11, 18, 27) ----------------------------------------------------------


def kill_owner(ledger, entry):
    """Rewrite ``entry`` as owned by a dead process (the requesting bh died)."""
    path = ledger.root / entry.name / f"{entry.job}.json"
    data = json.loads(path.read_text())
    data["owner"] = DEAD.to_json()
    path.write_text(json.dumps(data))


def test_an_orphaned_gate_run_is_cancelled_recorded_and_cleared(ledger, fake):
    entry = submit(fake, ledger)
    kill_owner(ledger, entry)
    seen = []
    report = ledger.reclaim({"gh": fake}, lambda e, v: seen.append((e, v)), max_age_s=1e9)
    assert fake.cancels == 1
    assert [(r.action, r.cancel) for r in report] == [("closed", "cancelled")]
    assert ledger.entries() == [] and ledger.in_flight() == {} and seen == []


def test_an_unsupported_cancel_is_recorded_abandoned_then_ingested_once_terminal(ledger, fake):
    fake.can_cancel = False
    entry = submit(fake, ledger)
    kill_owner(ledger, entry)
    ingested = []
    first = ledger.reclaim({"gh": fake}, lambda e, v: ingested.append((e, v)), max_age_s=1e9)
    assert [(r.action, r.cancel) for r in first] == [("pending", "abandoned")]
    [kept] = ledger.entries()
    assert kept.state == "released" and kept.cancel == "abandoned" and fake.cancels == 0
    fake.complete(entry.ref)
    second = ledger.reclaim({"gh": fake}, lambda e, v: ingested.append((e, v)), max_age_s=1e9)
    assert [r.action for r in second] == ["ingested"]
    assert len(ingested) == 1 and ingested[0][1] and ledger.entries() == []


def test_the_cancel_is_attempted_once(ledger, fake):
    fake.can_cancel = False
    entry = submit(fake, ledger)
    kill_owner(ledger, entry)
    ledger.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    fake.can_cancel = True
    ledger.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    assert fake.cancels == 0  # already recorded abandoned; never re-tried


def test_an_orphaned_shadow_finishes_and_is_ingested_never_cancelled(ledger, fake):
    entry = submit(fake, ledger, purpose="shadow")
    kill_owner(ledger, entry)
    ingested = []
    first = ledger.reclaim({"gh": fake}, lambda e, v: ingested.append(e.purpose), max_age_s=1e9)
    assert fake.cancels == 0 and [r.action for r in first] == ["pending"]
    fake.complete(entry.ref)
    second = ledger.reclaim({"gh": fake}, lambda e, v: ingested.append(e.purpose), max_age_s=1e9)
    assert [r.action for r in second] == ["ingested"] and ingested == ["shadow"]
    assert ledger.entries() == []


def test_a_live_owners_entry_is_left_alone(ledger, fake):
    submit(fake, ledger)
    report = ledger.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    assert [r.action for r in report] == ["skipped"] and fake.cancels == 0
    assert len(ledger.entries()) == 1


def test_a_released_entry_is_reclaimed_even_with_a_live_owner(ledger, fake):
    """A timeout (row 11): the gate stopped waiting; the run is cancelled and cleared later."""
    entry = submit(fake, ledger)
    ledger.release(entry, "timeout")
    report = ledger.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    assert fake.cancels == 1 and [r.action for r in report] == ["closed"]


def test_a_run_not_found_keeps_its_ref_and_a_later_pass_ingests_it(ledger, fake):
    """Row 10: the run id is unset; a later pass finds it by correlation and ingests it."""
    entry = submit(fake, ledger, purpose="shadow")
    ledger.release(entry, "run not found within 300s")
    assert ledger.find(entry.ref).ref.run_id is None
    ingested = []
    assert (
        ledger.reclaim({"gh": fake}, lambda e, v: ingested.append(e), max_age_s=1e9)[0].action
        == "pending"
    )
    fake.complete(entry.ref)
    ledger.reclaim({"gh": fake}, lambda e, v: ingested.append(e), max_age_s=1e9)
    assert len(ingested) == 1 and ledger.entries() == []


def test_the_run_id_found_by_a_poll_is_kept_on_the_entry(ledger, fake):
    entry = submit(fake, ledger, purpose="shadow")
    kill_owner(ledger, entry)
    fake.advance(entry.ref)
    fake.advance(entry.ref)
    ledger.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    [kept] = ledger.entries()
    assert kept.ref.run_id is not None


def test_an_entry_past_max_age_is_dropped_so_nothing_leaks(ledger, fake, clock):
    entry = submit(fake, ledger, purpose="shadow")
    kill_owner(ledger, entry)
    clock.at += 10_000
    report = ledger.reclaim({"gh": fake}, lambda e, v: None, max_age_s=100)
    assert [r.action for r in report] == ["expired"] and ledger.entries() == []


def test_an_entry_for_a_backend_this_host_no_longer_has_expires(ledger, fake, clock):
    entry = submit(fake, ledger)
    kill_owner(ledger, entry)
    assert ledger.reclaim({}, lambda e, v: None, max_age_s=100)[0].action == "pending"
    clock.at += 101
    assert ledger.reclaim({}, lambda e, v: None, max_age_s=100)[0].action == "expired"
    assert ledger.entries() == []


def test_a_malformed_file_is_discarded_by_a_pass(ledger, fake, tmp_path):
    submit(fake, ledger)
    junk = tmp_path / "routes" / "gh" / "junk.json"
    junk.write_text("{")
    report = ledger.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    assert "discarded" in [r.action for r in report] and not junk.exists()


def test_a_backend_failure_leaves_the_entry_for_the_next_pass(ledger, fake):
    entry = submit(fake, ledger)
    kill_owner(ledger, entry)

    from beadhive.modules.work.contracts.remote_backend import RemoteBackendError

    class Down:
        def cancel(self, ref):
            raise RemoteBackendError("network down")

        def poll(self, ref):
            raise RemoteBackendError("network down")

    report = ledger.reclaim({"gh": Down()}, lambda e, v: None, max_age_s=1e9)
    assert [r.action for r in report] == ["pending"] and len(ledger.entries()) == 1
    again = ledger.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    assert fake.cancels == 1 and [r.action for r in again] == ["closed"]


def test_reclaim_reads_the_real_process_table(tmp_path, fake):
    """No injected probes: this process is alive; a never-existing pid is dead."""
    real = RouteLedger(tmp_path / "real")
    submit(fake, real)
    assert [r.action for r in real.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)] == [
        "skipped"
    ]
    [entry] = real.entries()
    path = real.root / entry.name / f"{entry.job}.json"
    data = json.loads(path.read_text())
    data["owner"] = {"pid": 2**22 + 12345, "start": "linux:1"}
    path.write_text(json.dumps(data))
    assert [r.action for r in real.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)] == [
        "closed"
    ]


def test_ledger_entry_round_trips(ledger, fake):
    entry = submit(fake, ledger)
    entry = replace(entry, state="released", reason="x", cancel="cancelled")
    assert LedgerEntry.from_json(entry.to_json()) == entry


# --- producer cross-check (D7 row 13; trust ADR) --------------------------------------------


def result_for(entry, attestation=None):
    return RemoteResult(ref=entry.ref, verdicts=(), attestation=attestation)


def attest(ledger, policy, entry, result, routed="gh", typ="gh-actions"):
    backend = BackendEntry(name=routed, type=typ, dispatch_shape="main-with-input")
    return attest_checked(ledger, policy, backend, "unit", "submit", TREE, HASH, result)


def test_a_matching_producer_reaches_the_verifier(ledger, fake):
    entry = submit(fake, ledger)
    entry = ledger.update_ref(entry, entry.ref.with_run(9, 1))
    policy = Counts()
    producer = {"backend": "gh", "type": "gh-actions"}
    decision = attest(ledger, policy, entry, result_for(entry, {"producer": producer}))
    assert isinstance(decision, Accepted) and policy.attested == 1


# --- run binding (bh-1f99cy): the signed result's run is the ledger's run --------------------


@pytest.mark.parametrize(
    "ledger_run,result_run,why",
    [
        (None, (9, 1), "never recorded the run"),
        ((9, 1), (10, 1), "not the route ledger's run 9 attempt 1"),
        ((9, 2), (9, 1), "not the route ledger's run 9 attempt 2"),
    ],
)
def test_a_signed_result_of_another_run_is_refused_before_the_verifier(
    ledger, fake, ledger_run, result_run, why
):
    entry = submit(fake, ledger)
    if ledger_run is not None:
        entry = ledger.update_ref(entry, entry.ref.with_run(*ledger_run))
    policy = Counts()
    producer = {"backend": "gh", "type": "gh-actions"}
    result = RemoteResult(
        ref=entry.ref.with_run(*result_run), verdicts=(), attestation={"producer": producer}
    )
    decision = attest(ledger, policy, entry, result)
    assert isinstance(decision, Advisory) and "identity refused" in decision.reason
    assert why in decision.reason and policy.attested == 0


def test_run_binding_problem_is_none_for_the_same_run(ledger, fake):
    entry = submit(fake, ledger)
    entry = ledger.update_ref(entry, entry.ref.with_run(9, 1))
    assert run_binding_problem(entry, entry.ref) is None


@pytest.mark.parametrize(
    "producer",
    [
        {"backend": "other", "type": "gh-actions"},
        {"backend": "gh", "type": "gitea-act"},
        {"backend": "gh"},
        None,
    ],
)
def test_a_producer_mismatch_is_refused_before_the_verifier_runs(ledger, fake, producer):
    entry = submit(fake, ledger)
    policy = Counts()
    attestation = {} if producer is None else {"producer": producer}
    decision = attest(ledger, policy, entry, result_for(entry, attestation))
    assert isinstance(decision, Advisory) and "identity refused" in decision.reason
    assert policy.attested == 0


def test_a_signed_result_with_no_ledger_entry_is_refused(ledger, fake):
    entry = submit(fake, ledger)
    ledger.close(entry)
    policy = Counts()
    producer = {"backend": "gh", "type": "gh-actions"}
    decision = attest(ledger, policy, entry, result_for(entry, {"producer": producer}))
    assert isinstance(decision, Advisory) and "no route ledger entry" in decision.reason
    assert policy.attested == 0


def test_the_routed_entry_must_be_the_ledgers(ledger, fake):
    entry = submit(fake, ledger)
    policy = Counts()
    producer = {"backend": "gh", "type": "gh-actions"}
    decision = attest(
        ledger, policy, entry, result_for(entry, {"producer": producer}), routed="elsewhere"
    )
    assert isinstance(decision, Advisory) and policy.attested == 0


def test_an_unsigned_result_has_no_producer_and_goes_to_the_policy(ledger, fake):
    entry = submit(fake, ledger)
    decision = attest(ledger, AdvisoryOnly(), entry, result_for(entry))
    assert isinstance(decision, Advisory) and "advisory" in decision.reason
    assert producer_problem(None, None) is None


def test_producer_problem_names_both_sides(ledger, fake):
    entry = submit(fake, ledger)
    text = producer_problem(entry, {"producer": {"backend": "x", "type": "gh-actions"}})
    assert text is not None and "'x'" in text and "'gh'" in text


def test_producer_echoes_are_truncated(ledger, fake):
    entry = submit(fake, ledger)
    text = producer_problem(entry, {"producer": {"backend": "x" * 5000, "type": "gh-actions"}})
    assert text is not None and len(text) < 300 and "..." in text
    text = producer_problem(entry, {"producer": {"backend": "gh", "type": "y" * 5000}})
    assert text is not None and len(text) < 300


def test_find_selects_by_purpose(ledger, fake):
    gate = submit(fake, ledger)
    shadow = submit(fake, ledger, purpose="shadow")
    assert ledger.find(gate.ref, purpose="shadow") == shadow
    assert ledger.find(gate.ref, purpose="gate") == gate
    ledger.close(gate)
    assert ledger.find(gate.ref, purpose="gate") is None
    assert ledger.find(gate.ref) == shadow


# --- pid reuse, unverifiable owners ----------------------------------------------------------


def test_a_reused_pid_with_a_different_start_token_is_reclaimed(tmp_path, fake):
    """The pid is alive (it is this process) but its start token differs: another process."""
    real = RouteLedger(tmp_path / "real")
    entry = submit(fake, real)
    me = current_owner()
    assert me.start != "unavailable"
    path = real.root / entry.name / f"{entry.job}.json"
    data = json.loads(path.read_text())
    data["owner"] = {"pid": me.pid, "start": me.start + "-before-reuse"}
    path.write_text(json.dumps(data))
    report = real.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    assert [r.action for r in report] == ["closed"] and fake.cancels == 1


def test_a_matching_start_token_is_the_same_process(tmp_path, fake):
    real = RouteLedger(tmp_path / "real")
    submit(fake, real)
    [report] = real.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    assert report.action == "skipped" and owner_verifiable(real.entries()[0].owner)


def test_start_token_falls_back_to_ps_off_linux(monkeypatch):
    class Done:
        returncode = 0
        stdout = "Mon Dec 14 02:00:00 2026\n"

    monkeypatch.setattr(
        rl.Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(OSError())
    )
    monkeypatch.setattr(rl.subprocess, "run", lambda *a, **k: Done())
    assert rl._start_token(4242) == "ps:Mon Dec 14 02:00:00 2026"
    Done.returncode = 1
    assert rl._start_token(4242) == "unavailable"

    def boom(*a, **k):
        raise OSError

    monkeypatch.setattr(rl.subprocess, "run", boom)
    assert rl._start_token(4242) == "unavailable"


def test_an_unverifiable_live_owner_expires_at_max_age(tmp_path, clock, fake):
    """No start token on this platform: a live pid may be a reused one, so the entry is trusted
    only until max_age_s, then reclaimed (and so stops counting toward capacity)."""
    unverified = Owner(pid=100, start="unavailable")
    led = RouteLedger(
        tmp_path / "u",
        now=clock,
        owner=lambda: unverified,
        alive=lambda o: True,
        verifiable=lambda o: False,
    )
    submit(fake, led)
    [young] = led.reclaim({"gh": fake}, lambda e, v: None, max_age_s=100)
    assert young.action == "skipped" and led.in_flight() == {"gh": 1}
    clock.at += 101
    [old] = led.reclaim({"gh": fake}, lambda e, v: None, max_age_s=100)
    assert old.action in ("closed", "expired") and fake.cancels == 1
    assert led.in_flight() == {}


def test_a_verifiable_live_owner_never_expires(ledger, fake, clock):
    submit(fake, ledger)
    clock.at += 10**6
    [report] = ledger.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1)
    assert report.action == "skipped"


# --- concurrent passes ----------------------------------------------------------------------


def test_two_passes_cannot_both_cancel_or_ingest_one_entry(tmp_path, clock, fake):
    """Pass A is held inside ``cancel``; pass B (another ledger object, so another file
    description, as another process would be) must skip the entry instead of cancelling too."""
    mk = lambda: RouteLedger(  # noqa: E731
        tmp_path / "shared", now=clock, owner=lambda: ME, alive=lambda o: o == ME
    )
    first, second = mk(), mk()
    entry = submit(fake, first)
    kill_owner(first, entry)
    inside, go = threading.Event(), threading.Event()
    real_cancel = fake.cancel

    def held_cancel(ref):
        inside.set()
        assert go.wait(10)
        real_cancel(ref)

    fake.cancel = held_cancel
    ingested: list = []
    done: list = []
    worker = threading.Thread(
        target=lambda: done.extend(
            first.reclaim({"gh": fake}, lambda e, v: ingested.append(e), max_age_s=1e9)
        )
    )
    worker.start()
    assert inside.wait(10)
    raced = second.reclaim({"gh": fake}, lambda e, v: ingested.append(e), max_age_s=1e9)
    assert [r.action for r in raced] == ["skipped"] and fake.cancels == 0
    go.set()
    worker.join(10)
    assert fake.cancels == 1 and [r.action for r in done] == ["closed"] and ingested == []
    assert second.entries() == [] and not list((second.root / "gh").glob(".*.lock"))
    assert second.reclaim({"gh": fake}, lambda e, v: None, max_age_s=1e9) == []


def test_a_pass_that_lost_the_race_to_a_finished_one_finds_nothing(ledger, fake):
    entry = submit(fake, ledger)
    kill_owner(ledger, entry)
    path = ledger.root / entry.name / f"{entry.job}.json"
    stale = ledger.reclaim  # first pass finishes the entry ...
    stale({"gh": fake}, lambda e, v: None, max_age_s=1e9)
    # ... a second pass that listed the file earlier re-reads under the lock and does nothing.
    [again] = [ledger._reclaim_entry(path, {"gh": fake}, lambda e, v: None, 1e9)]
    assert again.action == "skipped" and fake.cancels == 1


def test_release_never_resets_a_recorded_cancel_from_a_stale_copy(ledger, fake):
    stale = submit(fake, ledger)
    kill_owner(ledger, stale)
    fake.can_cancel = True
    ledger.reclaim({"gh": FailingPoll(fake)}, lambda e, v: None, max_age_s=1e9)
    [stored] = ledger.entries()
    assert stored.cancel == "cancelled"
    kept = ledger.release(stale, "timeout")  # the owner's stale copy says cancel == none
    assert kept.cancel == "cancelled" and ledger.entries()[0].cancel == "cancelled"
    assert ledger.update_ref(stale, stale.ref).cancel == "cancelled"


def test_release_and_update_ref_on_a_vanished_entry_write_nothing(ledger, fake):
    entry = submit(fake, ledger)
    ledger.close(entry)
    ledger.release(entry, "timeout")
    ledger.update_ref(entry, entry.ref)
    assert ledger.entries() == []


class FailingPoll:
    """Delegates to the fake but fails ``poll``, leaving the entry pending after its cancel."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def cancel(self, ref):
        return self._inner.cancel(ref)

    def poll(self, ref):
        raise RemoteBackendError("network down")
