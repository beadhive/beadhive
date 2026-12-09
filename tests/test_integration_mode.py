"""``work.integration.mode``: execute and publish off the writer under ``open`` (bh-ktyvw6).

Trust-profiles ADR, amendment 2026-12-05. Fakes only: no real hive, no Dolt server, no git
remote, no network; this host's ``host.yaml`` and trust profile are injected. No clock is read:
the readiness window is fed a fixed time.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import typer

from beadhive import (
    config_store,
    frame_eligibility,
    guard,
    hq_why,
    hq_why_layer_write_policy,
    integration_mode,
    trust_profiles,
    write_policy,
)
from beadhive.config_partition import is_host_overridable
from beadhive.modules.config import contracts
from beadhive.writer_adopt import WriterRow

PREFIX = "im"
ME = "frame-me"
WRITER = "frame-w"
DAY = 86400.0


def _policy(name: str, *, profile_name: str = "open"):
    return write_policy.EffectivePolicy(name=name, profile=profile_name, resolved=name, hive=PREFIX)


def _entry(mode: str | None = None) -> dict:
    entry: dict = {"prefix": PREFIX}
    if mode is not None:
        entry["work"] = {"integration": {"mode": mode}}
    return entry


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    """One command per test; this host's own settings and readiness log are scratch."""
    write_policy.reset_warned()
    events = tmp_path / "readiness.jsonl"
    monkeypatch.setattr(write_policy, "_events_path", lambda: events)
    monkeypatch.setattr(write_policy, "_host_settings", dict)
    monkeypatch.setattr(write_policy, "_fleet_settings", dict)
    monkeypatch.setattr(
        write_policy, "trust_profile", lambda *_a, **_k: trust_profiles.resolve("open")
    )
    yield events
    write_policy.reset_warned()


def _events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# ---- resolution ----------------------------------------------------------------------------


def test_the_default_is_local():
    mode = integration_mode.resolve(trusted_authority=True)
    assert (mode.name, mode.source, mode.refusals) == ("local", "default", ())
    assert contracts.WorkConfig().integration.mode == "local"


def test_the_fleet_layer_is_honoured_under_trusted_authority_and_only_tightens_otherwise():
    honoured = integration_mode.resolve(trusted_authority=True, fleet_default="shared")
    assert (honoured.name, honoured.source) == ("shared", "work.integration.mode (fleet.yaml)")
    refused = integration_mode.resolve(trusted_authority=False, fleet_default="shared")
    assert refused.name == "local"
    assert "only under trusted authority" in refused.refusals[0].message


def test_the_per_hive_override_replaces_the_fleet_default():
    mode = integration_mode.resolve(
        trusted_authority=True, fleet_default="local", hive_override="shared", hive=PREFIX
    )
    assert mode.name == "shared"
    assert mode.source == f"managed_repos[{PREFIX}].work.integration.mode (fleet.yaml)"
    tightened = integration_mode.resolve(
        trusted_authority=False, fleet_default="shared", hive_override="local"
    )
    assert tightened.name == "local" and not tightened.refusals


def test_the_host_override_may_only_tighten():
    tightened = integration_mode.resolve(
        trusted_authority=True, fleet_default="shared", host_override="local"
    )
    assert (tightened.name, tightened.source) == ("local", "work.integration.mode (host.yaml)")
    refused = integration_mode.resolve(trusted_authority=True, host_override="shared")
    assert refused.name == "local"
    assert "a host override may only tighten" in refused.refusals[0].message
    unchanged = integration_mode.resolve(
        trusted_authority=True, fleet_default="shared", host_override="shared"
    )
    assert unchanged.name == "shared" and not unchanged.refusals


def test_an_invalid_layer_is_refused_not_applied():
    mode = integration_mode.resolve(trusted_authority=True, fleet_default="sideways")
    assert mode.name == "local" and "must be one of local, shared" in mode.refusals[0].message


def test_layers_read_the_fleet_document_only_when_the_host_sets_the_key(monkeypatch):
    reads = []
    fleet = {"work": {"integration": {"mode": "shared"}}}
    monkeypatch.setattr(write_policy, "_fleet_settings", lambda: reads.append(1) or fleet)
    merged = {"work": {"integration": {"mode": "local"}}}
    assert integration_mode.layers(_entry("shared"), merged, host={}) == {
        "fleet_default": "local",
        "hive_override": "shared",
        "host_override": None,
    }
    assert reads == []
    host = {"work": {"integration": {"mode": "local"}}}
    assert integration_mode.layers(_entry(), merged, host=host) == {
        "fleet_default": "shared",
        "hive_override": None,
        "host_override": "local",
    }
    assert reads == [1]


def test_for_entry_reads_the_authority_from_the_trust_profile():
    cfg = {"work": {"integration": {"mode": "shared"}}}
    assert integration_mode.for_entry(_entry(), cfg=cfg).name == "shared"  # open: trusted
    verified = trust_profiles.resolve("verified")
    assert integration_mode.for_entry(_entry(), cfg=cfg, profile=verified).name == "local"


def test_the_key_validates_per_hive_and_fleet_and_a_host_may_set_it():
    assert contracts.WorkConfig(integration={"mode": "shared"}).integration.mode == "shared"
    with pytest.raises(ValueError):
        contracts.WorkConfig(integration={"mode": "sideways"})
    with pytest.raises(ValueError):
        contracts.WorkConfig(integration={"mode": "shared", "other": 1})
    entry = contracts.ManagedRepoEntry(prefix=PREFIX, work={"integration": {"mode": "shared"}})
    assert entry.work.integration.mode == "shared"
    assert entry.model_dump(exclude_unset=True)["work"] == {"integration": {"mode": "shared"}}
    assert is_host_overridable("work.integration.mode")
    host = {"work": {"integration": {"mode": "local"}}}
    assert config_store.fleet_override_violations(host) == []


# ---- the guard: policy x mode x writer/non-writer x verb -------------------------------------

#: (capability, verb) as the call sites ask them (`work check` asks no capability itself).
VERBS = [
    ("execute", "work next"),
    ("execute", "work loop"),
    ("publish", "work submit"),
    ("publish", "work merge"),
    ("publish", "work finish"),
]


@pytest.fixture
def frame(monkeypatch):
    """A cut-over hive whose writer is `WRITER`; `set(policy, mode, writer=...)` picks the rest."""
    monkeypatch.setattr(guard, "forward_marker", lambda *_a, **_k: None)
    monkeypatch.setattr(frame_eligibility, "require_intake", lambda *_a, **_k: None)
    monkeypatch.setattr(frame_eligibility, "require_eligibility", lambda *_a, **_k: None)
    monkeypatch.setattr(write_policy, "_safe_cfg", dict)

    def set_frame(policy: str, mode: str | None, *, writer: str = WRITER):
        monkeypatch.setattr(
            guard, "writer_state", lambda *_a, **_k: (PREFIX, ME, WriterRow(writer, 4))
        )
        monkeypatch.setattr(write_policy, "for_hive", lambda *_a, **_k: _policy(policy))
        monkeypatch.setattr(guard, "_entry_or_none", lambda *_a, **_k: _entry(mode))

    return set_frame


@pytest.mark.parametrize(("capability", "verb"), VERBS)
def test_open_shared_lets_a_non_writer_execute_and_publish(frame, capsys, capability, verb):
    frame("open", "shared")
    guard.guard_capability(capability, PREFIX, cfg={}, verb=verb)
    err = capsys.readouterr().err
    assert err.count("⚠ im: write policy open with work.integration.mode shared") == 1
    assert "Accepted merge risk" in err and f"writer frame {WRITER}" in err
    assert "refs/dolt/frame/frame-me" in err


@pytest.mark.parametrize(("capability", "verb"), VERBS)
@pytest.mark.parametrize(
    ("policy", "mode"),
    [
        ("open", "local"),
        ("open", None),
        ("forward", "shared"),
        ("fenced", "shared"),
        ("forward", "local"),
        ("fenced", None),
    ],
)
def test_any_other_combination_refuses_a_non_writer_as_today(
    frame, capsys, policy, mode, capability, verb
):
    frame(policy, mode)
    with pytest.raises(typer.Exit):
        guard.guard_capability(capability, PREFIX, cfg={}, verb=verb)
    err = capsys.readouterr().err
    assert "Accepted merge risk" not in err
    assert f"hq why {PREFIX}" in err


@pytest.mark.parametrize(("capability", "verb"), VERBS)
@pytest.mark.parametrize("policy", ["open", "forward", "fenced"])
@pytest.mark.parametrize("mode", ["local", "shared"])
def test_the_writer_is_allowed_whatever_the_policy_and_mode(
    frame, capsys, policy, mode, capability, verb
):
    frame(policy, mode, writer=ME)
    guard.guard_capability(capability, PREFIX, cfg={}, verb=verb)
    assert "⚠" not in capsys.readouterr().err  # the writer warns about nothing


@pytest.mark.parametrize("verb", ["work outbox", "work import", "bd dolt push", ""])
def test_shared_publish_covers_the_git_verbs_only(frame, verb):
    frame("open", "shared")
    with pytest.raises(typer.Exit):
        guard.guard_capability("publish", PREFIX, cfg={}, verb=verb)
    with pytest.raises(typer.Exit):
        guard.guard_primary(PREFIX, cfg={}, verb=verb)


@pytest.mark.parametrize("verb", ["work submit", "work merge", "work finish"])
def test_guard_primary_never_grants_the_shared_git_publish(frame, capsys, verb):
    """Only an explicit guard_capability("publish", verb=<git verb>) takes the shared allow;
    guard_primary (primary_epoch, the intake lock's check) keeps publish with the writer."""
    frame("open", "shared")
    with pytest.raises(typer.Exit):
        guard.guard_primary(PREFIX, cfg={}, verb=verb)
    assert "Accepted merge risk" not in capsys.readouterr().err


def test_shared_keeps_author_and_claim_on_the_plain_open_warning(frame, capsys):
    frame("open", "shared")
    guard.guard_capability("claim", PREFIX, cfg={}, verb="work claim")
    err = capsys.readouterr().err
    assert "⚠ im: write policy open — this write lands" in err
    assert "Accepted merge risk" not in err


def test_the_passthrough_store_publish_stays_with_the_writer_under_shared(frame, monkeypatch):
    frame("open", "shared")
    monkeypatch.setattr(write_policy, "for_dir", lambda *_a, **_k: _policy("open"))
    cfg = {"managed_repos": []}
    assert guard.bd_write_refusal(["dolt", "push"], "/x", cfg=cfg)


def test_an_unresolvable_mode_is_local(frame, monkeypatch):
    frame("open", "shared")

    def boom(*_a, **_k):
        raise RuntimeError("unreadable")

    monkeypatch.setattr(integration_mode, "for_entry", boom)
    with pytest.raises(typer.Exit):
        guard.guard_capability("publish", PREFIX, cfg={}, verb="work submit")


def test_frame_eligibility_still_applies_under_shared(frame, monkeypatch):
    frame("open", "shared")
    asked = []

    def held_by_the_writer(*_a, **_k):
        raise frame_eligibility.LeaseHeldElsewhere("frame ineligible: current_hive_lease_holder")

    def refuse(*_a, capability=None, **_k):
        asked.append(capability)
        raise frame_eligibility.EligibilityError("frame ineligible: not_cordoned")

    monkeypatch.setattr(frame_eligibility, "require_intake", held_by_the_writer)
    monkeypatch.setattr(frame_eligibility, "require_eligibility", refuse)
    with pytest.raises(typer.Exit):
        guard.guard_capability("execute", PREFIX, cfg={}, verb="work next")
    assert asked == ["execute"]


class _Lease:
    host_id = WRITER
    epoch = 7

    def held_by(self, host):
        return bool(host) and host == self.host_id


class _Released(_Lease):
    host_id = ""  # a tombstone: names nobody


@pytest.mark.parametrize(("mode", "allowed"), [("shared", True), ("local", False)])
def test_a_legacy_lease_hive_decides_the_same_way(monkeypatch, mode, allowed):
    monkeypatch.setattr(guard, "forward_marker", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "writer_state", lambda *_a, **_k: None)
    monkeypatch.setattr(frame_eligibility, "require_intake", lambda *_a, **_k: None)
    monkeypatch.setattr(frame_eligibility, "require_eligibility", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "_refuse_local_only_legacy", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "primary_state", lambda *_a, **_k: (PREFIX, ME, _Lease()))
    monkeypatch.setattr(guard, "_not_primary", lambda *_a, **_k: "✗ not the primary")
    monkeypatch.setattr(write_policy, "for_hive", lambda *_a, **_k: _policy("open"))
    monkeypatch.setattr(guard, "_entry_or_none", lambda *_a, **_k: _entry(mode))
    monkeypatch.setattr(write_policy, "_safe_cfg", dict)
    if allowed:
        guard.guard_capability("publish", PREFIX, cfg={}, verb="work merge")
    else:
        with pytest.raises(typer.Exit):
            guard.guard_capability("publish", PREFIX, cfg={}, verb="work merge")


@pytest.mark.parametrize("capability", ["execute", "publish"])
def test_a_legacy_host_under_open_shared_refuses_a_released_lease(monkeypatch, capability):
    monkeypatch.setattr(guard, "forward_marker", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "writer_state", lambda *_a, **_k: None)
    monkeypatch.setattr(frame_eligibility, "require_intake", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "_refuse_local_only_legacy", lambda *_a, **_k: None)
    released = _Released()
    monkeypatch.setattr(guard, "primary_state", lambda *_a, **_k: (PREFIX, ME, released))
    monkeypatch.setattr(guard, "_refresh_expired", lambda *_a: (released, "hq"))
    monkeypatch.setattr(guard, "_not_primary", lambda *_a, **_k: "✗ not the primary")
    monkeypatch.setattr(write_policy, "for_hive", lambda *_a, **_k: _policy("open"))
    monkeypatch.setattr(guard, "_entry_or_none", lambda *_a, **_k: _entry("shared"))
    monkeypatch.setattr(write_policy, "_safe_cfg", dict)
    with pytest.raises(typer.Exit):
        guard.guard_capability(capability, PREFIX, cfg={}, verb="work merge")


def _legacy_open_allows(lease):
    return guard._open_allows(
        "execute",
        PREFIX,
        cfg={},
        prefix=PREFIX,
        writer=WRITER,
        this=ME,
        cut_over=False,
        verb="work next",
        eligible=True,
        legacy=True,
        lease=lease,
    )


@pytest.fixture
def _open_shared(monkeypatch):
    monkeypatch.setattr(write_policy, "for_hive", lambda *_a, **_k: _policy("open"))
    monkeypatch.setattr(guard, "_entry_or_none", lambda *_a, **_k: _entry("shared"))
    monkeypatch.setattr(write_policy, "_safe_cfg", dict)
    monkeypatch.setattr(write_policy, "readiness", lambda *_a, **_k: None)


def test_open_allows_declines_a_legacy_host_with_no_lease_under_shared(_open_shared):
    assert _legacy_open_allows(None) is False


def test_a_tombstone_that_hq_shows_adopted_elsewhere_is_allowed(monkeypatch, _open_shared):
    asked = []

    def refresh(prefix, lease):
        asked.append(prefix)
        return _Lease(), "hq"

    monkeypatch.setattr(guard, "_refresh_expired", refresh)
    assert _legacy_open_allows(_Released()) is True
    assert asked == [PREFIX]


def test_a_tombstone_that_hq_shows_no_lease_for_is_declined(monkeypatch, _open_shared):
    monkeypatch.setattr(guard, "_refresh_expired", lambda *_a: (None, "hq"))
    assert _legacy_open_allows(_Released()) is False


def test_a_tombstone_hq_cannot_refresh_is_declined(monkeypatch, _open_shared):
    released = _Released()
    monkeypatch.setattr(guard, "_refresh_expired", lambda *_a: (released, "cached-offline"))
    assert _legacy_open_allows(released) is False


@pytest.mark.parametrize("capability", ["execute", "publish"])
def test_a_legacy_host_with_no_cached_lease_is_admitted_under_open_shared(monkeypatch, capability):
    monkeypatch.setattr(guard, "forward_marker", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "writer_state", lambda *_a, **_k: None)
    monkeypatch.setattr(frame_eligibility, "require_intake", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "primary_state", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "_refuse_local_only_legacy", lambda *_a, **_k: None)
    kind, state = guard._admit_primary(
        PREFIX, cfg={}, verb="work merge", capability=capability, explicit=True
    )
    assert state is None
    assert kind == guard._LEGACY


# ---- a bound frame: eligible, while the writer holds the hive lease --------------------------

#: The guard's verbs on a bound frame, as their call sites ask them.
BOUND_VERBS = [
    ("claim", "work claim"),
    ("execute", "work next"),
    ("execute", "work loop"),
    ("publish", "work submit"),
    ("publish", "work merge"),
    ("publish", "work finish"),
]


@pytest.fixture
def bound(monkeypatch):
    """A bound (enrolled) frame `ME` whose eligibility passes for every capability, on a hive
    whose authoritative lease the writer `WRITER` holds. The real :func:`require_intake` runs:
    only eligibility and the lease read are faked, so its lease half refuses as on the factory.
    `set(policy, mode, cut_over=...)` picks the rest; returns the capabilities eligibility was
    asked for."""
    asked: list = []

    def eligible(*_a, capability=None, **_k):
        asked.append(capability)
        return frame_eligibility.EligibilityDecision(
            (("not_cordoned", True),), admission=(("session", "s-1"),)
        )

    monkeypatch.setattr(frame_eligibility, "require_local", eligible)
    monkeypatch.setattr(
        frame_eligibility, "authoritative_primary", lambda *_a, **_k: (PREFIX, ME, _Lease())
    )
    monkeypatch.setattr("beadhive.hq_authority_expiry.warn_if_expiring", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "forward_marker", lambda *_a, **_k: None)
    monkeypatch.setattr(write_policy, "_safe_cfg", dict)

    def set_frame(policy: str, mode: str | None, *, cut_over: bool = True):
        monkeypatch.setattr(
            guard,
            "writer_state",
            (lambda *_a, **_k: (PREFIX, ME, WriterRow(WRITER, 4)))
            if cut_over
            else (lambda *_a, **_k: None),
        )
        monkeypatch.setattr(write_policy, "for_hive", lambda *_a, **_k: _policy(policy))
        monkeypatch.setattr(write_policy, "for_dir", lambda *_a, **_k: _policy(policy))
        monkeypatch.setattr(guard, "_entry_or_none", lambda *_a, **_k: _entry(mode))
        monkeypatch.setattr("beadhive.registry.entry_for_dir", lambda *_a, **_k: _entry(mode))
        return asked

    return set_frame


@pytest.mark.parametrize("cut_over", [True, False], ids=["cut-over", "lease-gated"])
@pytest.mark.parametrize(("capability", "verb"), BOUND_VERBS)
def test_open_shared_asks_a_bound_frame_its_eligibility_not_the_lease(
    bound, capsys, capability, verb, cut_over
):
    asked = bound("open", "shared", cut_over=cut_over)
    guard.guard_capability(capability, PREFIX, cfg={}, verb=verb)
    # Cut-over or lease-gated, require_intake is asked first, exactly as the writer path does,
    # and only once its lease half refused (held by the writer) the frame's eligibility alone.
    assert asked == [capability, capability]
    err = capsys.readouterr().err
    assert "current_hive_lease_holder" not in err
    assert f"⚠ {PREFIX}: write policy open" in err
    assert frame_eligibility.last_admission()["session"] == "s-1"  # the claim record's stamps


@pytest.mark.parametrize("cut_over", [True, False], ids=["cut-over", "lease-gated"])
@pytest.mark.parametrize(("capability", "verb"), BOUND_VERBS)
def test_open_local_still_refuses_a_bound_non_writer_on_the_lease(
    bound, capsys, capability, verb, cut_over
):
    bound("open", "local", cut_over=cut_over)
    with pytest.raises(typer.Exit):
        guard.guard_capability(capability, PREFIX, cfg={}, verb=verb)
    err = capsys.readouterr().err
    if capability == "claim" or not cut_over:
        # plain open's allow (claim) and the lease-gated layer ask require_intake: its lease
        # half refuses; a cut-over hive keeps execute and publish with the writer before that
        assert "current_hive_lease_holder" in err
    else:
        assert "current_hive_lease_holder" not in err and "frame-w" in err  # the writer fence
    assert "Accepted merge risk" not in err


@pytest.mark.parametrize("verb", ["work outbox", "bd dolt push", ""])
def test_open_shared_keeps_the_lease_for_a_non_git_publish_on_a_bound_frame(bound, verb):
    bound("open", "shared", cut_over=False)
    with pytest.raises(typer.Exit):
        guard.guard_capability("publish", PREFIX, cfg={}, verb=verb)


@pytest.mark.parametrize("capability", ["claim", "execute"])
@pytest.mark.parametrize(("mode", "allowed"), [("shared", True), ("local", False)])
def test_the_in_process_recheck_waives_the_lease_only_under_open_shared(
    bound, capability, mode, allowed
):
    asked = bound("open", mode)
    if allowed:
        guard.require_capability(capability, PREFIX, cfg={}, hive_dir=Path("/hive"))
        # require_intake's eligibility, then the eligibility alone once the lease refused
        assert asked == [capability, capability]
    else:
        with pytest.raises(frame_eligibility.LeaseHeldElsewhere, match="lease_holder"):
            guard.require_capability(capability, PREFIX, cfg={}, hive_dir=Path("/hive"))


@pytest.mark.parametrize("policy", ["forward", "fenced"])
def test_the_in_process_recheck_keeps_the_lease_outside_open(bound, policy):
    bound(policy, "shared")
    with pytest.raises(frame_eligibility.LeaseHeldElsewhere):
        guard.require_capability("execute", PREFIX, cfg={}, hive_dir=Path("/hive"))


@pytest.mark.parametrize("claim", ["claim_issue", "claim_next"])
@pytest.mark.parametrize(("mode", "allowed"), [("shared", True), ("local", False)])
def test_next_claim_session_recheck_follows_the_mode(bound, claim, mode, allowed):
    asked = bound("open", mode)
    writes = []
    session = type(
        "Session",
        (),
        {
            "claim_issue": lambda self, *a, **k: writes.append("issue"),
            "claim_next": lambda self, *a, **k: writes.append("next"),
        },
    )()
    guarded = frame_eligibility.GuardedClaimSession(session, Path("/hive"))
    if allowed:
        getattr(guarded, claim)()
        assert writes and asked[-1] == "execute"
    else:
        with pytest.raises(frame_eligibility.LeaseHeldElsewhere):
            getattr(guarded, claim)()
        assert writes == []


class _ForeignKeeper:
    """The lease keeper on a frame the writer's lease is not held by."""

    def renew(self, *, active):
        from beadhive import localloop

        return localloop.LeaseStatus(held=False, detail=f"held by {WRITER}", foreign=True)


class _GoneKeeper:
    """The lease keeper once the lease record is gone."""

    def renew(self, *, active):
        from beadhive import localloop

        return localloop.LeaseStatus(held=False, detail="host lease record is gone")


@pytest.mark.parametrize(("mode", "held"), [("shared", True), ("local", False)])
def test_the_loop_lease_renewal_follows_the_mode(bound, mode, held):
    from beadhive import localloop

    bound("open", mode)
    keeper = localloop.EligibilityLeaseKeeper(_ForeignKeeper(), PREFIX, {}, Path("/hive"))
    status = keeper.renew(active=True)
    assert status.held is held
    if held:
        assert "work.integration.mode shared" in status.detail
    else:
        assert "current_hive_lease_holder" in status.detail


@pytest.mark.parametrize("mode", ["shared", "local"])
def test_the_loop_stops_when_the_lease_record_is_gone_whatever_the_mode(bound, mode):
    from beadhive import localloop

    bound("open", mode)
    keeper = localloop.EligibilityLeaseKeeper(_GoneKeeper(), PREFIX, {}, Path("/hive"))
    status = keeper.renew(active=True)
    assert status.held is False
    assert "work.integration.mode shared" not in status.detail  # never masked
    if mode == "shared":  # the recheck passed (a foreign holder); the keeper's answer stands
        assert status.detail == "host lease record is gone"


@pytest.mark.parametrize(
    ("holder", "foreign"),
    [(WRITER, True), ("", False), (ME, False)],
    ids=["writer", "released", "me"],
)
def test_the_host_lease_keeper_marks_only_a_lease_held_by_another_frame_foreign(
    tmp_path, holder, foreign
):
    from beadhive import localloop
    from beadhive.host_lease_contracts import HostLease

    lease = HostLease(holder, "x", 3, "2026-01-01T00:00:00Z", "2026-01-01T00:30:00Z")
    backend = type("Backend", (), {"read_hive_lease": lambda self, *_a, **_k: lease})()
    keeper = localloop.HostLeaseKeeper(
        prefix=PREFIX,
        host_id=ME,
        hq_dir=tmp_path,
        ttl=1800.0,
        renew_interval=600.0,
        backend=backend,
        liveness_renewal=False,
    )
    status = keeper.renew(active=False)
    assert (status.held, status.foreign) == (holder == ME, foreign)


# ---- a missing lease is refused everywhere; only a lease held elsewhere is waived -------------


def test_require_intake_tells_a_lease_held_elsewhere_from_a_missing_one(bound, monkeypatch):
    bound("open", "shared", cut_over=False)
    with pytest.raises(frame_eligibility.LeaseHeldElsewhere):
        frame_eligibility.require_intake(PREFIX, cfg={})
    for lease in (None, _Released()):
        monkeypatch.setattr(
            frame_eligibility, "authoritative_primary", lambda *_a, _l=lease, **_k: (PREFIX, ME, _l)
        )
        with pytest.raises(frame_eligibility.EligibilityError) as refused:
            frame_eligibility.require_intake(PREFIX, cfg={})
        assert not isinstance(refused.value, frame_eligibility.LeaseHeldElsewhere)
        assert "current_hive_lease_holder" in str(refused.value)


@pytest.mark.parametrize("cut_over", [True, False], ids=["cut-over", "lease-gated"])
@pytest.mark.parametrize("lease", [None, _Released()], ids=["no-lease", "released"])
@pytest.mark.parametrize(("capability", "verb"), BOUND_VERBS)
def test_open_shared_refuses_a_hive_with_no_lease(
    bound, monkeypatch, capsys, capability, verb, lease, cut_over
):
    """Only a lease held by another frame is waived: a missing or released one refuses on a
    cut-over hive too, as the in-process recheck does (bh-ktyvw6 round 3, S1)."""
    bound("open", "shared", cut_over=cut_over)
    monkeypatch.setattr(
        frame_eligibility, "authoritative_primary", lambda *_a, **_k: (PREFIX, ME, lease)
    )
    with pytest.raises(typer.Exit):
        guard.guard_capability(capability, PREFIX, cfg={}, verb=verb)
    err = capsys.readouterr().err
    assert "current_hive_lease_holder" in err and "⚠" not in err


@pytest.mark.parametrize("gone", [None, _Released()], ids=["no-lease", "released"])
def test_open_shared_refuses_when_the_lease_goes_between_the_reads(bound, monkeypatch, gone):
    """The shared fallback re-reads the lease: one that vanished is refused, never dereferenced."""
    bound("open", "shared", cut_over=False)
    reads = iter([(PREFIX, ME, _Lease()), (PREFIX, ME, gone)])
    monkeypatch.setattr(frame_eligibility, "authoritative_primary", lambda *_a, **_k: next(reads))
    with pytest.raises(typer.Exit):
        guard.guard_capability("publish", PREFIX, cfg={}, verb="work merge")


def test_open_shared_leaves_the_writer_path_on_the_lease_it_holds(bound, monkeypatch, capsys):
    bound("open", "shared", cut_over=False)
    held = (PREFIX, WRITER, _Lease())
    monkeypatch.setattr(frame_eligibility, "authoritative_primary", lambda *_a, **_k: held)
    monkeypatch.setattr(guard, "_renew_liveness_hint", lambda *_a, **_k: None)
    assert guard._admit_primary(PREFIX, cfg={}, verb="work merge", explicit=True) == (
        guard._FRAME,
        held,
    )
    assert "⚠" not in capsys.readouterr().err


@pytest.mark.parametrize("lease", [None, _Released()], ids=["no-lease", "released"])
def test_the_in_process_recheck_refuses_a_missing_lease_under_open_shared(
    bound, monkeypatch, lease
):
    bound("open", "shared")
    monkeypatch.setattr(
        frame_eligibility, "authoritative_primary", lambda *_a, **_k: (PREFIX, ME, lease)
    )
    with pytest.raises(frame_eligibility.EligibilityError, match="lease_holder"):
        guard.require_capability("execute", PREFIX, cfg={}, hive_dir=Path("/hive"))


# ---- the claim token: live_epoch on a lease-gated SQL hive --------------------------------------


@pytest.fixture
def sql_fleet(monkeypatch):
    monkeypatch.setattr(guard.config, "fleet_sql_selected", lambda: True)


@pytest.mark.parametrize(("mode", "allowed"), [("shared", True), ("local", False)])
def test_a_lease_gated_claim_mints_its_token_by_the_mode(bound, sql_fleet, mode, allowed):
    asked = bound("open", mode, cut_over=False)
    if allowed:
        assert guard.live_epoch(PREFIX, cfg={}) == _Lease.epoch  # the writer's generation
        assert asked == ["claim", "claim"]
    else:
        with pytest.raises(frame_eligibility.LeaseHeldElsewhere):
            guard.live_epoch(PREFIX, cfg={})


@pytest.mark.parametrize("mode", ["shared", "local"])
def test_a_lease_gated_claim_token_refuses_a_missing_lease(bound, sql_fleet, monkeypatch, mode):
    bound("open", mode, cut_over=False)
    monkeypatch.setattr(
        frame_eligibility, "authoritative_primary", lambda *_a, **_k: (PREFIX, ME, None)
    )
    with pytest.raises(frame_eligibility.EligibilityError, match="lease_holder"):
        guard.live_epoch(PREFIX, cfg={})


def test_a_claim_token_refuses_a_lease_gone_after_the_recheck(bound, sql_fleet, monkeypatch):
    bound("open", "shared", cut_over=False)
    reads = iter([(PREFIX, ME, _Lease()), (PREFIX, ME, None)])
    monkeypatch.setattr(frame_eligibility, "authoritative_primary", lambda *_a, **_k: next(reads))
    with pytest.raises(frame_eligibility.EligibilityError, match="lease_holder"):
        guard.live_epoch(PREFIX, cfg={})


# ---- the intake merge milestone stays with the writer ------------------------------------------


@pytest.mark.parametrize("verb", ["work merge", "work outbox"])
@pytest.mark.parametrize("cut_over", [True, False], ids=["cut-over", "lease-gated"])
def test_the_intake_lock_refuses_a_non_writer_under_open_shared(bound, cut_over, verb):
    from beadhive import intake_services

    bound("open", "shared", cut_over=cut_over)
    with pytest.raises(intake_services.IntakeRefused) as refused:
        intake_services._admitted_epoch({}, PREFIX, verb)()
    assert refused.value.reason is intake_services.RefusalReason.NOT_PRIMARY


def test_the_intake_lock_admits_the_writer_under_open_shared(frame):
    from beadhive import intake_services

    frame("open", "shared", writer=ME)
    assert intake_services._admitted_epoch({}, PREFIX, "work merge")() == 4


def test_a_plain_open_warning_does_not_swallow_the_merge_risk_line(frame, capsys):
    frame("open", "shared")
    guard.guard_capability("claim", PREFIX, cfg={}, verb="work claim")
    guard.guard_capability("publish", PREFIX, cfg={}, verb="work submit")
    guard.guard_capability("publish", PREFIX, cfg={}, verb="work merge")
    err = capsys.readouterr().err
    assert err.count("this write lands") == 1
    assert err.count("Accepted merge risk") == 1


# ---- the readiness warning ------------------------------------------------------------------


def test_the_merge_risk_is_named_once_per_command_and_counted(_isolated):
    where = write_policy.OffPrimary(PREFIX, WRITER, ME, True)
    write = write_policy.OpenWrite(_policy("open"), where, _entry("shared"), shared=True)
    printed = []
    assert write_policy.readiness(
        write, cfg={}, verb="work submit", now=lambda: 5.0, echo=printed.append
    )
    assert not write_policy.readiness(
        write, cfg={}, verb="work merge", now=lambda: 6.0, echo=printed.append
    )
    assert len(printed) == 1
    assert "`bh work submit` runs off the hive's writer frame frame-w" in printed[0]
    assert integration_mode.MERGE_RISK in printed[0]
    assert [(e["hive"], e["verb"], e["integration"]) for e in _events(_isolated)] == [
        (PREFIX, "work submit", "shared")
    ]


def test_the_shared_warning_is_suppressible_but_still_counted(_isolated):
    where = write_policy.OffPrimary(PREFIX, WRITER, ME, True)
    entry = {**_entry("shared"), "hive": {"readiness_warning": "off"}}
    printed = []
    write = write_policy.OpenWrite(_policy("open"), where, entry, shared=True)
    write_policy.readiness(write, cfg={}, verb="work next", now=lambda: 1.0, echo=printed.append)
    assert printed == []
    assert [(e["warned"], e["integration"]) for e in _events(_isolated)] == [(False, "shared")]


# ---- bh doctor ------------------------------------------------------------------------------


def _doctor(cfg, profile_name, events, *, host=None):
    return write_policy.doctor_data(
        cfg,
        profile=trust_profiles.resolve(profile_name),
        host=host or {},
        now=lambda: 8 * DAY,
        events=events,
        hive_dir=lambda _e: None,
        frame_state=events.parent / "frames.json",
        sync_state=events.parent / "sync.json",
    )


def test_doctor_shows_the_mode_and_reports_shared_inert_outside_open(_isolated):
    for at, extra in ((7.5 * DAY, {"integration": "shared"}), (7.6 * DAY, {})):
        write_policy.record_event({"at": at, "hive": "aa", **extra}, path=_isolated)
    cfg = {
        "managed_repos": [
            {"prefix": "aa", "work": {"integration": {"mode": "shared"}}},
            {
                "prefix": "bb",
                "hive": {"write_policy": "forward"},
                "work": {"integration": {"mode": "shared"}},
            },
            {"prefix": "cc"},
        ]
    }
    data = _doctor(cfg, "open", _isolated)
    rows = {item["hive"]: item["integration_mode"] for item in data["hives"]}
    assert (rows["aa"]["mode"], rows["aa"]["active"], rows["aa"]["inert"]) == (
        "shared",
        True,
        False,
    )
    assert rows["aa"]["readiness_warnings"] == 1
    assert (rows["bb"]["mode"], rows["bb"]["active"], rows["bb"]["inert"]) == (
        "shared",
        False,
        True,
    )
    assert (rows["cc"]["mode"], rows["cc"]["inert"]) == ("local", False)
    assert data["level"] == "ok"
    lines = "\n".join(write_policy.doctor_lines(data))
    assert "work.integration.mode shared (managed_repos[aa]" in lines
    assert "1 merge-risk warning(s) in 7d" in lines
    assert "inert: the write policy is fenced, not open · changes no decision" in lines
    assert "work.integration.mode local (default)" in lines


def test_doctor_warns_on_a_refused_host_override(_isolated):
    host = {"work": {"integration": {"mode": "shared"}}}
    data = _doctor({"managed_repos": [{"prefix": "aa"}]}, "open", _isolated, host=host)
    assert data["level"] == "warn"
    mode = data["hives"][0]["integration_mode"]
    assert mode["mode"] == "local" and "may only tighten" in mode["refused_overrides"][0]
    assert any("refused: work.integration.mode" in line for line in write_policy.doctor_lines(data))


# ---- bh hq why ------------------------------------------------------------------------------


def _ctx(capability: str, mode: str | None):
    ctx = hq_why.WhyContext(PREFIX, capability, cfg={})
    ctx.memo.update(entry=_entry(mode), hive_dir=Path("/nowhere"))
    return ctx


@pytest.fixture
def why(monkeypatch):
    where = write_policy.OffPrimary(PREFIX, WRITER, ME, True)
    monkeypatch.setattr(write_policy, "off_primary", lambda **_k: where)

    def set_policy(name: str, profile_name: str = "open"):
        monkeypatch.setattr(
            write_policy, "for_entry", lambda *_a, **_k: _policy(name, profile_name=profile_name)
        )

    return set_policy


@pytest.mark.parametrize("capability", ["execute", "publish"])
def test_why_decides_execute_and_publish_under_open_shared(why, capability):
    why("open")
    verdict = hq_why_layer_write_policy.check_write_policy(_ctx(capability, "shared"))
    assert (verdict.status, verdict.code) == (hq_why.DECIDED, "open_shared_integration")
    assert "merge risk" in verdict.summary
    assert verdict.detail["integration_mode"]["active"] is True
    if capability == "publish":
        assert "git verbs only" in verdict.summary and "refs/dolt/frame/frame-me" in verdict.summary


@pytest.mark.parametrize("capability", ["execute", "publish"])
def test_why_keeps_execute_and_publish_with_the_writer_under_open_local(why, capability):
    why("open")
    verdict = hq_why_layer_write_policy.check_write_policy(_ctx(capability, "local"))
    assert (verdict.status, verdict.code) == (hq_why.OK, "open_writer_only")
    assert verdict.detail["integration_mode"] == {
        "mode": "local",
        "source": "default",  # an explicit local equals the default: nothing moved
        "active": False,
        "inert": False,
        "line": "local (default)",
        "refused_overrides": [],
    }
    assert "integration.mode" not in verdict.summary  # the plain default adds no sentence


@pytest.mark.parametrize(
    ("policy", "profile_name", "status"),
    [("forward", "verified", hq_why.SKIPPED), ("fenced", "trusted", hq_why.REFUSED)],
)
def test_why_names_shared_inert_outside_open_and_changes_no_decision(
    why, policy, profile_name, status
):
    why(policy, profile_name)
    shared = hq_why_layer_write_policy.check_write_policy(_ctx("publish", "shared"))
    local = hq_why_layer_write_policy.check_write_policy(_ctx("publish", "local"))
    assert (shared.status, shared.code) == (local.status, local.code)
    assert shared.status == status
    assert f"inert: the write policy is {policy}, not open" in shared.summary
    assert "it changes no decision" in shared.summary
    assert shared.detail["integration_mode"]["inert"] is True
    assert "inert" not in local.summary
