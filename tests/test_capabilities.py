"""The capability model: one capability per write verb, predicates per capability (bh-b3ebg).

Trust-profiles ADR section 1 (docs/design/hq-trust-profiles-and-capabilities-adr.md). Pins the
registry to the ADR's table, then runs every write capability against a fixture fleet of frames
that each fail one class of predicate: a frame that fails only execution predicates (heartbeat,
release, conformance, capacity, dispatch) still authors, while execute and publish refuse; a
frame that fails identity, admission, cordon or role refuses everything.

``claim`` follows ADR section 10 rollout step 1 (bh-sfp9o.6): with no trust profile (the default
``verified``) it keeps main's full checks, so the execution-down frames refuse it exactly as
main does; under a profile that lets it go on without fresh execution state (``open``,
``trusted``) it is narrowed to its own row and those frames claim.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from typer import Exit
from typer.testing import CliRunner

from beadhive import (
    capabilities,
    config,
    guard,
    host,
    hosts,
    hq_authority_expiry,
    registry,
    trust_profiles,
)
from beadhive import frame_eligibility as policy
from beadhive.host_heartbeat_core import HeartbeatLease, VerifiedObservation

# ---- the registry is the ADR table ----------------------------------------------------------


def test_the_registry_is_the_adr_section_1_table():
    table = {name: (cap.verbs, cap.predicates) for name, cap in capabilities.REGISTRY.items()}
    identity = ("current_frame_incarnation", "beadyard_binding")
    author = (*identity, "admitted_active", "not_cordoned")
    claim = (*author, "writer_reachable")
    execute = (
        *claim,
        "authenticated_fresh_heartbeat",
        "release_matches",
        "conformance_pass",
        "capabilities_match_admission",
        "hive_requirements",
        "available_capacity",
        "dispatch_enabled",
    )
    assert table == {
        "author": (
            (
                "bd create",
                "bd update",
                "bd comment",
                "bd dep",
                "bd label",
                "bd close",
                "plan file",
                "plan approve",
            ),
            author,
        ),
        "claim": (("work claim", "work resume", "work abandon", "work assign"), claim),
        "execute": (("work check", "dispatch", "validation runs", "work next"), execute),
        "publish": (
            ("work submit", "work merge", "work finish", "push_state"),
            (*execute, "bh_writer"),
        ),
        "place": (
            ("host lease adopt", "host lease release", "failover"),
            ("admitted_active", "placement_rights"),
        ),
        "admin": (
            ("hq authority", "fleet-config publish", "admission of other frames"),
            ("hq_write_access",),
        ),
    }


def test_every_predicate_is_a_frame_predicate_or_decided_by_a_named_layer():
    known = set(capabilities.FRAME_PREDICATES) | set(capabilities.LAYER_PREDICATES)
    for cap in capabilities.REGISTRY.values():
        assert set(cap.predicates) <= known, cap.name
    assert set(capabilities.IMPLIED) <= set(capabilities.FRAME_PREDICATES)


def test_author_consults_identity_admission_and_cordon_only():
    assert capabilities.frame_predicates("author") == (
        "authority_available",
        "admitted_active",
        "not_cordoned",
        "reviewed_admission_or_emergency",
        "current_frame_incarnation",
        "beadyard_binding",
        "local_only_owner",  # main's bh-sj2bf owner rule, on every capability (bh-sfp9o.6)
        "executor_role",
    )
    assert capabilities.frame_predicates("claim") == capabilities.frame_predicates("author")
    assert capabilities.layer_predicates("claim") == ("writer_reachable",)


@pytest.mark.parametrize("name", ["execute", "publish"])
def test_execute_and_publish_consult_every_frame_predicate(name):
    assert capabilities.frame_predicates(name) == capabilities.FRAME_PREDICATES


def test_publish_names_the_in_data_writer_fence():
    assert capabilities.layer_predicates("publish") == ("writer_reachable", "bh_writer")


def test_an_unknown_capability_is_refused_by_name():
    with pytest.raises(capabilities.UnknownCapability, match="known: author"):
        capabilities.frame_predicates("write")


# ---- a fixture fleet ------------------------------------------------------------------------

RELEASE = {"id": "release", "digest": "sha256:" + "1" * 64}
CAPS = dict(
    isolation="kvm", trust_zone="self-hosted", arch="x86_64", harnesses=["codex"], max_sessions=2
)


def _healthy():
    frame = hosts.HostManifest(
        host_id="host",
        frame_id="frame",
        state="active",
        release=RELEASE,
        capabilities=CAPS,
        instance_ref="vm",
        label="fixture",
        os="linux",
        arch="x86_64",
        role="executor",
        identity={"kind": "none"},
    )
    lease = HeartbeatLease(
        frame_id="frame",
        holderIdentity="host",
        instance_ref="vm",
        key_id="key",
        epoch=9,
        audience="fleet",
        config_revision="config",
        seq=1,
        renewTime=datetime.now(UTC).isoformat(),
        release=RELEASE,
        state_seen="active",
        conformance={
            "profile": "profile",
            "status": "conformant",
            "checks": [{"id": "required", "status": "pass"}],
        },
        report_digest="sha256:" + "2" * 64,
    )
    desired = dict(
        declared=True,
        state="active",
        cordoned=False,
        release=RELEASE,
        caps=CAPS,
        profile="profile",
        authority={"holder_identity": "host", "instance_ref": "vm"},
    )
    beat = VerifiedObservation("fresh", True, True, 1.0, lease)
    return frame, policy.EligibilityFacts(beat, desired)


def _desired(facts, **changes):
    return replace(facts, desired={**facts.desired, **changes})


def _stale(frame, facts):
    return frame, replace(facts, observation=replace(facts.observation, verified=False))


def _release_drift(frame, facts):
    return frame, _desired(facts, release={"id": "other", "digest": "sha256:" + "3" * 64})


def _nonconformant(frame, facts):
    return frame, _desired(facts, profile="other-profile")


def _no_capacity(frame, facts):
    caps = {**CAPS, "max_sessions": 0}
    frame = frame.model_copy(update={"capabilities": hosts.FrameCapabilities(**caps)})
    return frame, _desired(facts, caps=caps)


def _dispatch_disabled(frame, facts):
    return frame, replace(facts, dispatch_enabled=False)


def _execution_down(frame, facts):
    for fail in (_stale, _release_drift, _nonconformant, _no_capacity, _dispatch_disabled):
        frame, facts = fail(frame, facts)
    return frame, facts


def _parked(frame, facts):
    return frame, _desired(facts, state="parked")


def _cordoned(frame, facts):
    return frame, _desired(facts, cordoned=True)


def _foreign_incarnation(frame, facts):
    return frame, _desired(facts, authority={"holder_identity": "host", "instance_ref": "vm-2"})


def _viewer(frame, facts):
    return frame.model_copy(update={"role": "viewer"}), facts


#: member -> (the mutation of a healthy frame it applies, the capabilities it may exercise
#: under a profile that narrows ``claim``: ``open`` or ``trusted``)
FLEET = {
    "healthy": (lambda f, x: (f, x), {"author", "claim", "execute", "publish"}),
    "stale-heartbeat": (_stale, {"author", "claim"}),
    "release-drift": (_release_drift, {"author", "claim"}),
    "nonconformant": (_nonconformant, {"author", "claim"}),
    "no-capacity": (_no_capacity, {"author", "claim"}),
    "dispatch-disabled": (_dispatch_disabled, {"author", "claim"}),
    "execution-down": (_execution_down, {"author", "claim"}),
    "parked": (_parked, set()),
    "cordoned": (_cordoned, set()),
    "foreign-incarnation": (_foreign_incarnation, set()),
    "viewer": (_viewer, set()),
}


#: ``None`` is no trust profile learned (the default ``verified``); the others are explicit.
PROFILES = (None, *trust_profiles.PROFILES)


def _narrows_claim(profile):
    return "claim" not in trust_profiles.resolve(profile).full_intake()


def _member(name, profile=None):
    """`name`'s frame and facts under `profile`, and the capabilities it may exercise there:
    where the profile keeps ``claim`` at main's full checks, ``claim`` holds only when
    ``execute`` does (every predicate, as main decides)."""
    mutate, allowed = FLEET[name]
    frame, facts = mutate(*_healthy())
    facts = replace(facts, full_intake=trust_profiles.resolve(profile).full_intake())
    if not _narrows_claim(profile) and "execute" not in allowed:
        allowed = allowed - {"claim"}
    return frame, facts, allowed


def _consulted(capability, profile):
    if capability == "claim" and not _narrows_claim(profile):
        return set(capabilities.FRAME_PREDICATES)
    return set(capabilities.frame_predicates(capability))


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("member", sorted(FLEET))
@pytest.mark.parametrize("capability", capabilities.WRITE_CAPABILITIES)
def test_fleet_decision_per_capability(member, capability, profile):
    frame, facts, allowed = _member(member, profile)
    decision = policy.eligible(frame, {}, facts).for_capability(capability)
    assert decision.allowed is (capability in allowed), decision.reason
    consulted = {name for name, _ in decision.predicates}
    assert consulted == _consulted(capability, profile)


def test_only_open_and_trusted_narrow_claim():
    """ADR section 2: ``author`` and ``claim`` go on without fresh execution state only under
    ``open`` and ``trusted``; no profile and ``verified`` (rollout step 2: no behaviour change)
    and ``attested`` keep main's checks for ``claim``. ``author`` is narrowed everywhere."""
    narrows = {profile: _narrows_claim(profile) for profile in PROFILES}
    assert narrows == {
        None: False,
        "open": True,
        "trusted": True,
        "verified": False,
        "attested": False,
    }
    assert all("author" not in trust_profiles.resolve(p).full_intake() for p in PROFILES)
    assert policy.EligibilityFacts(None, {}).full_intake == frozenset({"claim"})
    assert policy.EligibilityDecision(()).full_intake == frozenset({"claim"})


@pytest.mark.parametrize(
    "member", ["stale-heartbeat", "nonconformant", "release-drift", "execution-down"]
)
def test_a_claim_with_no_profile_is_refused_exactly_like_main(member):
    """(a) No trust profile: a claim on a stale or non-conformant frame is the full decision,
    the one main makes for every write, with the same refusal reason."""
    frame, facts, _allowed = _member(member)
    full = policy.eligible(frame, {}, facts)
    claim = full.for_capability("claim")
    assert claim.predicates == full.predicates
    assert not claim.allowed
    assert claim.reason == full.reason


@pytest.mark.parametrize(
    "member", ["stale-heartbeat", "nonconformant", "release-drift", "execution-down"]
)
def test_an_author_write_with_no_profile_is_still_allowed(member):
    """(b) No trust profile, the same frames: ``author`` consults only its own row (rollout
    step 1), so an operator host files and edits beads."""
    frame, facts, _allowed = _member(member)
    assert policy.eligible(frame, {}, facts).for_capability("author").allowed


@pytest.mark.parametrize("profile", ["open", "trusted"])
@pytest.mark.parametrize(
    "member", ["stale-heartbeat", "nonconformant", "release-drift", "execution-down"]
)
def test_a_claim_under_a_profile_that_grants_it_is_narrowed(member, profile):
    """(c) ``open`` / ``trusted``: the same claim consults only ``author`` + the writer layer."""
    frame, facts, _allowed = _member(member, profile)
    claim = policy.eligible(frame, {}, facts).for_capability("claim")
    assert claim.allowed, claim.reason
    assert {name for name, _ in claim.predicates} == set(capabilities.frame_predicates("claim"))


def test_execution_down_frame_names_each_failed_execution_predicate():
    frame, facts, _allowed = _member("execution-down")
    reason = policy.eligible(frame, {}, facts).for_capability("execute").reason
    for name in (
        "authenticated_fresh_heartbeat",
        "release_matches",
        "conformance_pass",
        "available_capacity",
        "dispatch_enabled",
    ):
        assert name in reason


def test_full_intake_is_unchanged_without_a_capability():
    frame, facts, _allowed = _member("stale-heartbeat")
    decision = policy.eligible(frame, {}, facts)
    assert decision.for_capability(None) is decision
    assert not decision.allowed


@pytest.mark.parametrize(
    "predicates",
    [
        (("authority_available", False),),  # the read itself failed: nothing evaluated
        (("beadyard_binding", False),),  # a foreign HQ pin short-circuits
    ],
)
@pytest.mark.parametrize("capability", sorted(capabilities.REGISTRY))
def test_a_short_circuit_refusal_is_never_narrowed_into_an_allow(predicates, capability):
    decision = policy.EligibilityDecision(predicates)
    assert not decision.for_capability(capability).allowed


def test_narrowing_keeps_predicates_it_does_not_know():
    frame, facts, _allowed = _member("healthy")
    full = policy.eligible(frame, {}, facts)
    decision = policy.EligibilityDecision((*full.predicates, ("some_adapter_check", False)))
    assert decision.for_capability("author").reason == "some_adapter_check"


# ---- the guard: one capability per verb, through every layer --------------------------------


@pytest.fixture
def fleet_host(monkeypatch, tmp_path):
    """Route the real guard layers to one fleet member holding the hive lease."""
    state = SimpleNamespace(held=True)

    def use(name, *, held=True, profile=None, role=None):
        frame, facts, _allowed = _member(name, profile)
        if role is not None:
            frame = frame.model_copy(update={"role": role})
        state.held = held
        monkeypatch.setattr(
            policy, "decision_for", lambda _id, hive=None, **_kw: policy.eligible(frame, {}, facts)
        )

    lease = SimpleNamespace(held_by=lambda identity: state.held and identity == "host", epoch=3)
    monkeypatch.setattr(guard, "forward_marker", lambda *a, **kw: None)
    monkeypatch.setattr(guard, "writer_state", lambda *a, **kw: None)
    monkeypatch.setattr(guard, "_renew_liveness_hint", lambda *a, **kw: None)
    monkeypatch.setattr(hq_authority_expiry, "warn_if_expiring", lambda *a, **kw: None)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    monkeypatch.setattr(registry, "hive_dir_for", lambda *_a, **_kw: tmp_path)
    entry = {"prefix": "bh", "path": str(tmp_path)}
    monkeypatch.setattr(registry, "entry_for_dir", lambda *_a, **_kw: entry)
    monkeypatch.setattr(policy, "authoritative_primary", lambda *a, **kw: ("bh", "host", lease))
    return use


@pytest.mark.parametrize("profile", [None, "trusted"])
@pytest.mark.parametrize("member", sorted(FLEET))
@pytest.mark.parametrize("capability", capabilities.WRITE_CAPABILITIES)
def test_guard_capability_on_the_fixture_fleet(fleet_host, member, capability, profile, capsys):
    fleet_host(member, profile=profile)
    _frame, _facts, allowed = _member(member, profile)
    if capability in allowed:
        guard.guard_capability(capability, "bh", cfg={}, verb="fixture")
        assert guard.require_capability(capability, "bh", cfg={}) is not None
        return
    with pytest.raises(Exit):
        guard.guard_capability(capability, "bh", cfg={}, verb="fixture")
    assert "ineligible" in capsys.readouterr().err
    with pytest.raises(policy.EligibilityError):
        guard.require_capability(capability, "bh", cfg={})


def test_guard_primary_is_the_publish_check(fleet_host):
    fleet_host("stale-heartbeat")
    guard.guard_capability("author", "bh", cfg={})
    with pytest.raises(Exit):
        guard.guard_primary("bh", cfg={})


@pytest.mark.parametrize("capability", capabilities.WRITE_CAPABILITIES)
def test_the_fenced_write_policy_still_needs_the_lease_for_every_capability(
    fleet_host, capability, capsys
):
    fleet_host("healthy", held=False)
    with pytest.raises(Exit):
        guard.guard_capability(capability, "bh", cfg={})
    assert "current_hive_lease_holder" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["admin", "write", ""])
def test_guard_capability_refuses_a_non_write_capability(name):
    with pytest.raises(capabilities.UnknownCapability):
        guard.guard_capability(name, "bh", cfg={})
    with pytest.raises(capabilities.UnknownCapability):
        guard.require_capability(name, "bh", cfg={})


def test_place_is_the_self_placement_check_never_a_bead_write(monkeypatch):
    """``place`` (bh-vl0r3): guard_capability delegates it to the registered self-placement
    check; require_capability (the in-process bead-write recheck) still refuses it."""
    seen = []
    monkeypatch.setattr(
        guard, "_PLACE_GUARD", lambda hive, **kw: seen.append((hive, kw["verb"])) or "decision"
    )
    assert guard.guard_capability("place", "bh", cfg={}, verb="host lease adopt") == "decision"
    assert seen == [("bh", "host lease adopt")]
    with pytest.raises(capabilities.UnknownCapability):
        guard.require_capability("place", "bh", cfg={})


@pytest.mark.parametrize(
    ("args", "capability"),
    [
        (["create", "--title", "x"], "author"),
        (["update", "bh-1", "--status", "blocked"], "author"),
        (["comments", "add", "bh-1", "note"], "author"),
        (["dep", "add", "bh-1", "bh-2"], "author"),
        (["label", "add", "bh-1", "x"], "author"),
        (["close", "bh-1"], "author"),
        (["update", "bh-1", "--claim"], "claim"),
        (["claim", "bh-1"], "claim"),
        (["dolt", "push"], "publish"),
        (["dolt", "--remote", "origin", "push"], "publish"),
        (["sync"], "publish"),
        (["federation", "sync"], "publish"),
        (["sql", "CALL DOLT_PUSH('origin')"], "publish"),
    ],
)
def test_each_passthrough_write_names_one_capability(args, capability):
    assert guard.bd_capability(args) == capability


def test_a_passthrough_author_write_passes_on_a_stale_frame(fleet_host, tmp_path):
    fleet_host("execution-down")
    cfg = {"hq": {}}
    assert guard.bd_write_refusal(["update", "bh-1", "--status", "x"], tmp_path, cfg=cfg) == ""
    refusal = guard.bd_write_refusal(["dolt", "push"], tmp_path, cfg=cfg)
    assert "authenticated_fresh_heartbeat" in refusal


@pytest.mark.parametrize(("profile", "refused"), [(None, True), ("trusted", False)])
def test_a_passthrough_claim_keeps_main_checks_unless_the_profile_narrows_it(
    fleet_host, tmp_path, profile, refused
):
    fleet_host("execution-down", profile=profile)
    refusal = guard.bd_write_refusal(["update", "bh-1", "--claim"], tmp_path, cfg={"hq": {}})
    assert ("authenticated_fresh_heartbeat" in refusal) is refused


# ---- the open write policy and forwarded checkouts ask this frame's eligibility too ----------
# (bh-sfp9o.6 review round 1.) Neither allow may skip the frame-eligibility read every other
# write path makes: ``claim`` keeps main's full checks with no profile, ``author`` its narrowed
# row (identity, admission, cordon, ...).

#: member -> the predicate its refusal names
INELIGIBLE_AUTHORS = {"cordoned": "not_cordoned", "parked": "admitted_active"}


@pytest.fixture
def open_replica(fleet_host, monkeypatch):
    """`fleet_host` on a cut-over hive whose writer is another frame, under ``open``. The hive
    lease is NOT held by default: under open a non-writer writes on its own replica and is asked
    its eligibility only, never the lease (ADR §4; bh-sfp9o.6 review round 2)."""
    from beadhive import write_policy
    from beadhive.writer_adopt import WriterRow

    open_policy = write_policy.EffectivePolicy(
        name="open", profile="open", resolved="open", hive="bh"
    )
    monkeypatch.setattr(guard, "writer_state", lambda *a, **kw: ("bh", "me", WriterRow("w", 4)))
    monkeypatch.setattr(write_policy, "for_dir", lambda *a, **kw: open_policy)
    monkeypatch.setattr(write_policy, "for_hive", lambda *a, **kw: open_policy)
    monkeypatch.setattr(write_policy, "readiness", lambda *a, **kw: None)

    def use(name, *, held=False, **kwargs):
        fleet_host(name, held=held, **kwargs)

    return use


@pytest.fixture
def forwarded(fleet_host, monkeypatch):
    """`fleet_host` in a checkout forwarded to the primary ``p``. The hive lease is NOT held:
    a forwarded write never asks it, only this frame's eligibility."""
    marker = SimpleNamespace(state="forwarding", prefix="bh", epoch=9, frame="p", reason="")
    monkeypatch.setattr(guard, "forward_marker", lambda *a, **kw: marker)

    def use(name, **kwargs):
        fleet_host(name, held=False, **kwargs)

    return use


def test_an_open_passthrough_claim_on_an_ineligible_frame_is_refused_like_work_claim(
    open_replica, tmp_path, capsys
):
    """No profile: ``bh bd update --claim`` under ``open`` makes the full eligibility read that
    ``bh work claim`` (``_open_allows``) makes on the same frame, and refuses the same way."""
    open_replica("execution-down")
    refusal = guard.bd_write_refusal(["update", "bh-1", "--claim"], tmp_path, cfg={"hq": {}})
    assert "authenticated_fresh_heartbeat" in refusal
    with pytest.raises(Exit):
        guard.guard_capability("claim", "bh", cfg={}, verb="work claim")
    assert "authenticated_fresh_heartbeat" in capsys.readouterr().err


@pytest.mark.parametrize(("member", "predicate"), sorted(INELIGIBLE_AUTHORS.items()))
def test_an_open_passthrough_author_write_is_refused_on_a_cordoned_or_unadmitted_frame(
    open_replica, tmp_path, member, predicate
):
    open_replica(member)
    refusal = guard.bd_write_refusal(["update", "bh-1", "--notes", "n"], tmp_path, cfg={"hq": {}})
    assert predicate in refusal


def test_an_eligible_open_passthrough_author_write_is_still_allowed(open_replica, tmp_path):
    open_replica("execution-down")  # author consults neither heartbeat nor release (B1)
    assert (
        guard.bd_write_refusal(["update", "bh-1", "--notes", "n"], tmp_path, cfg={"hq": {}}) == ""
    )


@pytest.mark.parametrize(
    "args", [["update", "bh-1", "--notes", "n"], ["create", "--title", "t"]], ids=str
)
def test_a_healthy_non_holder_open_passthrough_author_write_passes(open_replica, tmp_path, args):
    """Under open a non-writer authors on its own replica without the hive lease (ADR §4)."""
    open_replica("healthy")
    assert guard.bd_write_refusal(args, tmp_path, cfg={"hq": {}}) == ""


@pytest.mark.parametrize("args", [["update", "bh-1", "--claim"], ["claim", "bh-1"]], ids=str)
def test_a_healthy_non_holder_open_passthrough_claim_passes(open_replica, tmp_path, args):
    """Under open a non-writer claims on its own replica without the hive lease (ADR §4); with
    no profile the claim still makes every eligibility read, and a healthy frame passes them."""
    open_replica("healthy")
    assert guard.bd_write_refusal(args, tmp_path, cfg={"hq": {}}) == ""


@pytest.mark.parametrize(("member", "predicate"), sorted(INELIGIBLE_AUTHORS.items()))
@pytest.mark.parametrize(
    "args", [["update", "bh-1", "--notes", "n"], ["update", "bh-1", "--claim"]], ids=str
)
def test_an_ineligible_non_holder_open_passthrough_write_is_still_refused(
    open_replica, tmp_path, member, predicate, args
):
    """Dropping the lease does not drop eligibility: a cordoned / unadmitted non-holder is
    refused its author write and its claim, naming the failed predicate, not the lease."""
    open_replica(member)
    refusal = guard.bd_write_refusal(args, tmp_path, cfg={"hq": {}})
    assert predicate in refusal
    assert "current_hive_lease_holder" not in refusal


def test_a_forwarded_claim_from_an_ineligible_frame_is_refused(forwarded, tmp_path, capsys):
    forwarded("execution-down")
    with pytest.raises(Exit):
        guard.guard_capability("claim", "bh", cfg={}, verb="work claim")
    assert "authenticated_fresh_heartbeat" in capsys.readouterr().err
    refusal = guard.bd_write_refusal(["update", "bh-1", "--claim"], tmp_path, cfg={"hq": {}})
    assert "authenticated_fresh_heartbeat" in refusal


@pytest.mark.parametrize("role", ["operator", "planner"])
def test_a_forwarded_author_write_from_an_eligible_operator_or_planner_frame_is_allowed(
    forwarded, tmp_path, role, capsys
):
    """The operator / planner case bh-7yuny exists for, with a stale heartbeat and release
    drift: ``author`` holds; ``claim`` does not (the role does not hold it)."""
    forwarded("execution-down", role=role)
    guard.guard_capability("author", "bh", cfg={}, verb="plan file")
    assert (
        guard.bd_write_refusal(["update", "bh-1", "--notes", "n"], tmp_path, cfg={"hq": {}}) == ""
    )
    assert guard.bd_write_refusal(["create", "--title", "t"], tmp_path, cfg={"hq": {}}) == ""
    with pytest.raises(Exit):
        guard.guard_capability("claim", "bh", cfg={}, verb="work claim")
    assert "executor_role" in capsys.readouterr().err


@pytest.mark.parametrize(("member", "predicate"), sorted(INELIGIBLE_AUTHORS.items()))
def test_a_forwarded_author_write_from_a_cordoned_or_unadmitted_frame_is_refused(
    forwarded, tmp_path, member, predicate, capsys
):
    forwarded(member, role="operator")
    with pytest.raises(Exit):
        guard.guard_capability("author", "bh", cfg={}, verb="plan file")
    assert predicate in capsys.readouterr().err
    refusal = guard.bd_write_refusal(["comments", "add", "bh-1", "c"], tmp_path, cfg={"hq": {}})
    assert predicate in refusal


def test_a_forwarded_write_still_refuses_a_refused_marker_first(fleet_host, monkeypatch, capsys):
    fleet_host("healthy", held=False)
    marker = SimpleNamespace(state="refused", prefix="bh", epoch=9, frame="p", reason="demoted")
    monkeypatch.setattr(guard, "forward_marker", lambda *a, **kw: marker)
    with pytest.raises(Exit):
        guard.guard_capability("author", "bh", cfg={})
    assert "forwarding is refused (demoted)" in capsys.readouterr().err


# ---- bh host eligible reports the decision per capability -----------------------------------


def test_host_eligible_reports_each_capability(tmp_path, monkeypatch):
    from beadhive.cli import app

    frame, facts, _allowed = _member("execution-down")
    hosts.save(tmp_path, frame)
    monkeypatch.setattr(config, "load", lambda: {})
    monkeypatch.setattr(config, "load_host", lambda: {})
    monkeypatch.setattr(config, "hq_dir", lambda: tmp_path)
    monkeypatch.setattr(policy, "load_facts", lambda *a, **kw: facts)
    result = CliRunner().invoke(app, ["host", "eligible", "host", "--json"])
    assert result.exit_code == 1  # the all-up bit still evaluates every predicate
    payload = json.loads(result.output)
    report = payload["capabilities"]
    assert list(report) == list(capabilities.REGISTRY)
    assert report["author"]["allowed"]
    # no trust profile: claim keeps main's full checks (bh-sfp9o.6)
    assert not report["claim"]["allowed"]
    assert set(report["claim"]["predicates"]) == set(capabilities.FRAME_PREDICATES)
    assert not report["execute"]["allowed"] and not report["publish"]["allowed"]
    assert set(report["author"]["predicates"]) == set(capabilities.frame_predicates("author"))
    assert "dispatch_enabled" in report["publish"]["reason"]
    assert set(report["publish"]["deferred"]) == {"writer_reachable", "bh_writer"}
    assert "deferred" not in report["author"]

    table = CliRunner().invoke(app, ["host", "eligible", "host"])
    assert "CAPABILITY" in table.output and "author" in table.output


def test_host_eligible_hive_lease_applies_to_every_write_capability(tmp_path, monkeypatch):
    from beadhive import host_cli

    frame, facts, _allowed = _member("healthy")
    decision = policy.eligible(frame, {}, facts)
    report = host_cli.capability_decisions(decision, held=False)
    for name in capabilities.WRITE_CAPABILITIES:
        assert not report[name]["allowed"]
        assert report[name]["reason"] == "current_hive_lease_holder"
    assert report["place"]["allowed"]
    assert "current_hive_lease_holder" not in report["place"]["predicates"]
    legacy = host_cli.capability_decisions(None, held=True)
    assert all(row["allowed"] for row in legacy.values())
