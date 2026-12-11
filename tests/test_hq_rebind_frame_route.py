"""What a frame rebind does to the frame's SQL principal (bh-vjfwrc, bh-fkuzyn).

``sql_principal`` hashes ``config_revision`` and ``bh hq authority rebind --frame`` moves it, so
the name the grant derives changes. Three hq-service shapes:

* v0.1.9 (bh-hq-2n6v) keeps the principal the incarnation was registered under and lists it as
  ``principals_kept``: bh neither refuses nor asks for a Gateway re-point, and its frames take
  the principal from ``GET /eligibility`` (bh-fkuzyn).
* v0.1.8 (bh-hq-c9s, d32e510) carries the frame's registry route to the new principal and lists
  it as ``routes_carried``: bh shows ``principal_before`` / ``principal_after`` on ``--plan`` and
  asks for the Gateway re-point.
* older ones leave the route under the old name (every renewal and registration then
  ``unprovisioned_principal``): bh refuses the apply.

Two layers: the hq-service corpus cases (v0.1.8's copied from d32e510, v0.1.9's from 42b670f)
through the real adapter, and an end-to-end run on ``hq.route: api`` against the in-process
fake, whose ``frame_rebind`` mode applies the rebind to its authority state as v0.1.9
(``"keep"``), v0.1.8 (``"carry"``) or v0.1.7 (``"orphan"``) did. No network, no SQL, no wall
clock.
"""

# ruff: noqa: F811 — the join fixtures are imported by name and requested as arguments

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest
from tests.harness.fake_hq_service import FakeHqService
from tests.test_hq_api_join import (  # noqa: F401 — fixtures resolved by name
    FRAME,
    HOST_ID,
    NOW,
    URL,
    _calls,
    _config,
    _forbid_the_rest_of_provision,
    _Frozen,
    _join,
    _manifest,
    _passthrough,
    _publish_registration,
    _registrations,
    _result,
    api_frame,
    frame_key,
    service,
    tripwires,
)
from typer.testing import CliRunner

from beadhive import fleet_roster as roster
from beadhive import hq_authority_enforce, hq_control_plane
from beadhive import hq_rebind_principal as rebind_principal
from beadhive.cli import app
from beadhive.hq_port import HqRefused
from beadhive.hq_rebind_principal import principal_of
from beadhive.hq_service_adapter import HqServiceAdapter, adapter_from_config

CORPUS = Path(__file__).parent / "fixtures/hq_service_contract/operator_v1"
BEFORE, AFTER = "frame_09dfb858e523b921bc5c", "frame_1b19ab4686d0c5927461"


def _corpus(name: str) -> dict:
    return json.loads((CORPUS / f"{name}.json").read_text())


# -- the principal hash (B-era behaviour, pinned) ----------------------------------------------


def test_sql_principal_changes_with_config_revision():
    """Documents the Option B era: the principal hashes ``config_revision``, so a frame rebind
    renames it (bh-fkuzyn will mint it once instead). The vector is hq-service's own
    (``rebind-frame-carries-route``): bh derives the names the service carries between."""
    case = _corpus("rebind-frame-carries-route")
    authority = case["given"]["frames"]["frame-a"]["active"]["authority"]
    assert authority["config_revision"] == "cfg-1"
    assert principal_of(authority) == BEFORE
    assert principal_of({**authority, "config_revision": "cfg-2"}) == AFTER
    unchanged = {key: value for key, value in authority.items() if key != "config_revision"}
    assert principal_of({**unchanged, "config_revision": "cfg-1"}) == BEFORE


# -- the corpus cases through the adapter ------------------------------------------------------


def _corpus_service(name: str, *, summary: dict | None = None) -> FakeHqService:
    """A trusted service whose rebind plan is the corpus case's record and summary."""
    case = _corpus(name)
    fake = FakeHqService(clock=lambda: 0.0)
    fake.trusted = True
    expect = case["plan"]["expect"]
    if "record" in expect:
        fake.operator_record = json.loads(
            json.dumps(expect["record"])
            .replace("$BACKEND", "svc:hq")
            .replace("$GENERATION", "g1")
            .replace("$CONFIG_HEAD", fake.config_head)
        )
        fake.operator_summary = expect["body"]["summary"] if summary is None else summary
    return fake


def _plane(fake: FakeHqService, monkeypatch) -> hq_control_plane.ApiControlPlane:
    monkeypatch.setattr(hq_authority_enforce, "enforced", lambda: False)  # a trusted fleet
    client = httpx.Client(transport=fake.transport(), base_url="http://hq")
    return hq_control_plane.ApiControlPlane(HqServiceAdapter(client, verifier=_passthrough))


def _posts(fake: FakeHqService) -> list[str]:
    return [path for method, path, _q, _b in fake.requests if method == "POST"]


def test_plan_shows_both_principals_the_carried_route_and_the_gateway_repoint(monkeypatch):
    fake = _corpus_service("rebind-frame-carries-route")
    result = _plane(fake, monkeypatch).rebind_plan(frame="frame-a")
    assert (result["principal_before"], result["principal_after"]) == (BEFORE, AFTER)
    assert result["principal_changes"] is True and result["carries_routes"] is True
    assert result["routes_carried"] == [
        {"slot": "active", "epoch": 3, "principal_before": BEFORE, "principal_after": AFTER}
    ]
    assert "hq-authn.json" in result["gateway_binding"] and AFTER in result["gateway_binding"]
    assert result["apply_refused"] is None
    assert _posts(fake) == ["/authority/rebind/plan"]


def test_a_service_that_carries_the_route_is_applied(monkeypatch):
    fake = _corpus_service("rebind-frame-carries-route")
    head = _plane(fake, monkeypatch).renew(expected=fake.head, operator_key="", frame="frame-a")
    assert head == fake.head
    assert _posts(fake) == ["/authority/rebind/plan", "/authority/rebind/apply"]


def test_a_service_without_routes_carried_is_refused_before_the_apply(monkeypatch):
    """A pre-bh-hq-c9s service (v0.1.7): the same plan, no ``routes_carried``."""
    case = _corpus("rebind-frame-carries-route")
    summary = dict(case["plan"]["expect"]["body"]["summary"])
    del summary["routes_carried"]
    fake = _corpus_service("rebind-frame-carries-route", summary=summary)
    plane = _plane(fake, monkeypatch)
    planned = plane.rebind_plan(frame="frame-a")
    assert (planned["principal_before"], planned["principal_after"]) == (BEFORE, AFTER)
    assert planned["carries_routes"] is False and planned["routes_carried"] is None
    assert "v0.1.8" in planned["apply_refused"] and "bh-hq-c9s" in planned["apply_refused"]
    head = fake.head
    with pytest.raises(hq_control_plane.ControlPlaneError) as refused:
        plane.renew(expected=fake.head, operator_key="", frame="frame-a")
    message = str(refused.value)
    assert f"{BEFORE} -> {AFTER}" in message and "predates hq-service v0.1.8" in message
    assert "Nothing was written" in message
    assert fake.head == head and "/authority/rebind/apply" not in _posts(fake)


def test_rerunning_the_rebind_repairs_an_orphaned_route(monkeypatch):
    """The grant already moved (an earlier v0.1.7 rebind): its revision no longer changes, but
    the service carries the orphaned route, so the route's own principal is the one before."""
    fake = _corpus_service("rebind-frame-repairs-orphaned-route")
    plane = _plane(fake, monkeypatch)
    planned = plane.rebind_plan(frame="frame-a")
    assert (planned["principal_before"], planned["principal_after"]) == (BEFORE, AFTER)
    assert planned["principal_changes"] is True and planned["gateway_binding"]
    assert plane.renew(expected=fake.head, operator_key="", frame="frame-a") == fake.head


def test_a_service_that_derives_another_principal_is_refused_by_plan_and_apply(monkeypatch):
    """The plan says what the apply will do: both refuse, and no Gateway re-point is offered."""
    case = _corpus("rebind-frame-carries-route")
    summary = json.loads(json.dumps(case["plan"]["expect"]["body"]["summary"]))
    summary["routes_carried"][0]["principal_after"] = "frame_" + "0" * 20
    fake = _corpus_service("rebind-frame-carries-route", summary=summary)
    plane = _plane(fake, monkeypatch)
    planned = plane.rebind_plan(frame="frame-a")
    assert "frame_" + "0" * 20 in planned["apply_refused"] and AFTER in planned["apply_refused"]
    assert planned["gateway_binding"] is None
    with pytest.raises(hq_control_plane.ControlPlaneError) as refused:
        plane.renew(expected=fake.head, operator_key="", frame="frame-a")
    assert str(refused.value) == planned["apply_refused"]
    assert "/authority/rebind/apply" not in _posts(fake)


def _two_slot_service(candidate_before: str | None) -> FakeHqService:
    """The active grant is already on the target (``cfg-2``); a candidate (another holder) is
    rebound with it. ``summary`` is a pre-bh-hq-c9s one: the first slot's revision, no
    ``routes_carried``. ``candidate_before`` is the candidate's revision in the CURRENT
    authority served by ``GET /config`` (``None``: that read is not served)."""
    fake = _corpus_service(
        "rebind-frame-carries-route",
        summary={"config_revision_before": "cfg-2", "config_revision_after": "cfg-2"},
    )
    entry = fake.operator_record["state"]["frames"]["frame-a"]
    candidate = json.loads(json.dumps(entry["active"]))
    candidate["authority"].update(holder_identity="host-c", instance_ref="inst-host-c")
    entry["candidate"] = candidate
    if candidate_before is not None:
        current = json.loads(json.dumps(fake.operator_record["state"]))
        current["frames"]["frame-a"]["candidate"]["authority"]["config_revision"] = candidate_before
        fake.reads["/config"] = {
            "authority": {"head": fake.head, "record": {"state": current}},
        }
    return fake


def test_a_candidate_behind_an_already_rebound_active_is_judged_by_its_own_revision(
    monkeypatch,
):
    """Review item 1: the summary's revision is the ACTIVE slot's; the candidate is still on
    cfg-1, so its principal changes and a pre-fix service would orphan it: refused."""
    fake = _two_slot_service("cfg-1")
    plane = _plane(fake, monkeypatch)
    planned = plane.rebind_plan(frame="frame-a")
    candidate = planned["principal_slots"][1]
    rebound = fake.operator_record["state"]["frames"]["frame-a"]["candidate"]["authority"]
    assert candidate["slot"] == "candidate" and candidate["changes"] is True
    assert candidate["principal_before"] == principal_of({**rebound, "config_revision": "cfg-1"})
    assert planned["principal_slots"][0]["changes"] is False
    assert planned["apply_refused"]
    with pytest.raises(hq_control_plane.ControlPlaneError, match="predates hq-service v0.1.8"):
        plane.renew(expected=fake.head, operator_key="", frame="frame-a")
    assert "/authority/rebind/apply" not in _posts(fake)


def test_a_candidate_whose_current_revision_cannot_be_read_is_refused(monkeypatch):
    fake = _two_slot_service(None)
    plane = _plane(fake, monkeypatch)
    planned = plane.rebind_plan(frame="frame-a")
    assert planned["principal_slots"][1]["principal_before"] is None
    with pytest.raises(hq_control_plane.ControlPlaneError, match="predates"):
        plane.renew(expected=fake.head, operator_key="", frame="frame-a")
    assert "/authority/rebind/apply" not in _posts(fake)


def test_a_candidate_already_on_the_target_renames_nothing_and_applies(monkeypatch):
    fake = _two_slot_service("cfg-2")
    plane = _plane(fake, monkeypatch)
    planned = plane.rebind_plan(frame="frame-a")
    assert planned["principal_changes"] is False and planned["apply_refused"] is None
    assert plane.renew(expected=fake.head, operator_key="", frame="frame-a") == fake.head
    assert plane.last_frame_rebind["principal_changes"] is False


def test_the_services_orphan_refusal_is_actionable(monkeypatch):
    """``rebind-frame-inbox-route``: 409 ``rebind_would_orphan_route``, nothing written."""
    case = _corpus("rebind-frame-inbox-route")
    expect = case["plan"]["expect"]
    assert (expect["status"], expect["code"]) == (409, "rebind_would_orphan_route")
    fake = _corpus_service("rebind-frame-inbox-route")
    reason = "the grant's route is a signed inbox named for its current principal"
    fake.refusals[("POST", "/authority/rebind/plan")] = ("rebind_would_orphan_route", reason)
    plane = _plane(fake, monkeypatch)
    for call in (
        lambda: plane.renew(expected=fake.head, operator_key="", frame="frame-a"),
        lambda: plane.rebind_plan(frame="frame-a"),
    ):
        with pytest.raises(hq_control_plane.ControlPlaneError) as refused:
            call()
        message = str(refused.value)
        assert "rebind_would_orphan_route" in message
        assert "signed-inbox" in message and "UPDATE on hq_principal_registry" in message
        assert "GRANT UPDATE ON hq_principal_registry" in message and "v0.1.8" in message
    assert "/authority/rebind/apply" not in _posts(fake)


# -- end to end on hq.route: api ---------------------------------------------------------------

TARGET = "cfg-policy-2"


def _routed_eligibility(service: FakeHqService) -> dict:
    """``GET /eligibility/{frame}`` as the service reads it: the route is the registry row of
    the principal the ACTIVE grant derives, ``None`` when the registry has no such row."""
    active = service.authority_state["frames"][FRAME]["active"]
    authority = active["authority"]
    principal = principal_of(authority)
    return {
        "head": service.head,
        "config_head": service.config_head,
        "frame_id": FRAME,
        "active": active,
        "principal": principal,
        "epoch": authority["epoch"],
        "route": (
            {"carrier": "service", "signer_fingerprint": authority["key_fingerprint"]}
            if principal in service.principals
            else None
        ),
        "liveness": None,
        "release": None,
    }


def _renew(service: FakeHqService, monkeypatch):
    """One renew through the real adapter and its default beat source (as in
    ``test_hq_api_join._renew``), over the routed eligibility read."""
    from beadhive import heartbeat_conformance
    from beadhive import heartbeat_report as report
    from beadhive.hq_frame_grant import ApiFrameAuthority

    monkeypatch.setattr(report, "installed_release", lambda: dict(_manifest().release.model_dump()))
    monkeypatch.setattr(report, "datetime", _Frozen)
    heartbeat_conformance.refresh(
        lambda: [{"id": name, "status": "pass"} for name in heartbeat_conformance.CACHED_CHECK_IDS],
        path=report.conformance_cache_path(),
        clock=lambda: NOW,
    )
    adapter = adapter_from_config(
        {"hq": {"route": "api", "api": {"url": URL}}},
        verifier=_passthrough,
        transport=service.transport(),
        clock=lambda: NOW,
    )
    anchor = ApiFrameAuthority(adapter, FRAME).grant().anchor
    return anchor, adapter.renew_session(anchor, deadline=time.monotonic() + 15)


@pytest.fixture
def joined(api_frame, service, tripwires):
    """A trusted fleet's frame, joined and ACTIVE, whose reads follow the service's state."""
    service.trusted = True
    service.frame_policy_revision = TARGET
    service.reads["/config"] = lambda: _config(service, yard=True)
    service.reads[f"/eligibility/{FRAME}"] = lambda: _routed_eligibility(service)
    roster.save(api_frame / "hq", _manifest())  # BH_HOME/hq, the fixture's HQ dir
    result = _join()
    assert result.exit_code == 0, result.output
    principal = _result(result.output)["principal"]
    assert service.principals[principal].grant == "active"
    authority = service.authority_state["frames"][FRAME]["active"]["authority"]
    assert authority["config_revision"] != TARGET
    return principal, principal_of({**authority, "config_revision": TARGET})


def _rebind(service: FakeHqService, *extra: str):
    return CliRunner().invoke(
        app,
        ["hq", "authority", "rebind", "--frame", FRAME, *extra],
    )


def test_rebind_frame_then_renew_and_publish_registration_under_the_new_principal(
    service, joined, tripwires, monkeypatch
):
    before, after = joined
    service.frame_rebind = "carry"

    plan = _rebind(service, "--plan")
    assert plan.exit_code == 0, plan.output
    shown = _result(plan.stdout)
    assert (shown["principal_before"], shown["principal_after"]) == (before, after)
    assert shown["routes_carried"] == [
        {"slot": "active", "epoch": 0, "principal_before": before, "principal_after": after}
    ]
    assert "re-point the frame's Gateway binding (hq-authn.json)" in plan.output
    assert service.principals.keys() == {before}  # the plan wrote nothing

    applied = _rebind(service, "--confirm", "--expected-revision", service.head)
    assert applied.exit_code == 0, applied.output
    # Review item 2: the apply itself reports the rename and the re-point, --plan or not.
    reported = _result(applied.stdout)
    assert reported["revision"] == service.head
    assert (reported["principal_before"], reported["principal_after"]) == (before, after)
    assert reported["principal_changes"] is True
    assert f"active {before} -> {after}" in applied.output
    assert f"Gateway binding (hq-authn.json) to {after} now" in applied.output
    assert service.authority_state["frames"][FRAME]["active"]["authority"]["config_revision"] == (
        TARGET
    )
    assert service.principals.keys() == {after}  # the route was carried

    anchor, renewed = _renew(service, monkeypatch)
    assert anchor.principal == after and renewed.outcome == "accepted"

    _forbid_the_rest_of_provision(monkeypatch)
    registered = _publish_registration()
    assert registered.exit_code == 0, registered.output
    assert "registration published" in registered.output
    (envelope,) = _registrations(service)
    assert envelope["request"]["principal"] == after
    assert tripwires == []


def test_a_pre_fix_service_refuses_the_apply_and_nothing_orphans(
    service, joined, tripwires, monkeypatch
):
    before, after = joined
    service.frame_rebind = "orphan"  # hq-service v0.1.7: no routes_carried

    plan = _rebind(service, "--plan")
    assert plan.exit_code == 0, plan.output
    shown = _result(plan.stdout)
    assert (shown["principal_before"], shown["principal_after"]) == (before, after)
    assert shown["carries_routes"] is False and "bh-hq-c9s" in shown["apply_refused"]
    assert "predates hq-service v0.1.8" in plan.output

    head, state = service.head, json.dumps(service.authority_state, sort_keys=True)
    refused = _rebind(service, "--confirm", "--expected-revision", service.head)
    assert refused.exit_code == 1
    assert (
        "predates hq-service v0.1.8" in refused.output and "Nothing was written" in refused.output
    )
    assert ("POST", "/authority/rebind/apply") not in _calls(service)
    assert service.head == head
    assert json.dumps(service.authority_state, sort_keys=True) == state
    assert service.principals.keys() == {before}

    anchor, renewed = _renew(service, monkeypatch)  # the frame still renews
    assert anchor.principal == before and renewed.outcome == "accepted"
    assert tripwires == []


def test_rerunning_the_frame_rebind_repairs_a_frame_an_old_service_orphaned(
    service, joined, tripwires, monkeypatch
):
    """xeno-mac's recovery: an earlier v0.1.7 rebind moved the grant and left the route behind;
    renewals are refused. Re-running the rebind on a fixed service carries the route."""
    before, after = joined
    service.authority_state["frames"][FRAME]["active"]["authority"]["config_revision"] = TARGET
    with pytest.raises(HqRefused) as orphaned:
        _renew(service, monkeypatch)
    assert orphaned.value.code == "unprovisioned_principal"

    service.frame_rebind = "carry"
    plan = _rebind(service, "--plan")
    shown = _result(plan.stdout)
    assert (shown["principal_before"], shown["principal_after"]) == (before, after)
    assert shown["gateway_binding"]

    applied = _rebind(service, "--confirm", "--expected-revision", service.head)
    assert applied.exit_code == 0, applied.output
    assert service.principals.keys() == {after}
    anchor, renewed = _renew(service, monkeypatch)
    assert anchor.principal == after and renewed.outcome == "accepted"
    assert tripwires == []


# -- hq-service v0.1.9: the principal is kept (bh-hq-2n6v, bh-fkuzyn) -------------------------


def test_v0_1_9_plan_keeps_the_principal_and_advises_no_gateway_repoint(monkeypatch):
    fake = _corpus_service("rebind-frame-keeps-principal")
    planned = _plane(fake, monkeypatch).rebind_plan(frame="frame-a")
    assert planned["keeps_principals"] is True and planned["principal_changes"] is False
    assert (planned["principal_before"], planned["principal_after"]) == (BEFORE, BEFORE)
    assert planned["principals_kept"] == [{"slot": "active", "epoch": 3, "principal": BEFORE}]
    assert planned["apply_refused"] is None and planned["gateway_binding"] is None
    assert planned["carries_routes"] is False and planned["routes_carried"] is None
    # The rebound grant derives AFTER; frames before bh-fkuzyn would re-derive it.
    assert planned["derived_moves"] == [
        {"slot": "active", "principal": BEFORE, "derived_principal": AFTER}
    ]
    notes = rebind_principal.plan_notes(planned)
    assert "keeps the frame's SQL principal" in notes[0] and "stays as it is" in notes[0]
    assert "bh 0.44.2 or later (bh-fkuzyn)" in notes[1] and f"{BEFORE} -> {AFTER}" in notes[1]
    assert not any("re-point" in line for line in notes)
    assert _posts(fake) == ["/authority/rebind/plan"]


def test_v0_1_9_apply_is_not_refused(monkeypatch):
    fake = _corpus_service("rebind-frame-keeps-principal")
    plane = _plane(fake, monkeypatch)
    assert plane.renew(expected=fake.head, operator_key="", frame="frame-a") == fake.head
    assert _posts(fake) == ["/authority/rebind/plan", "/authority/rebind/apply"]
    applied = plane.last_frame_rebind
    assert applied["keeps_principals"] is True and applied["principal_changes"] is False
    lines = rebind_principal.applied_notes("frame-a", applied)
    assert len(lines) == 1 and "unprovisioned_principal" in lines[0]
    assert "Gateway" not in lines[0]


def test_v0_1_9_keeps_a_candidates_registered_principal(monkeypatch):
    fake = _corpus_service("rebind-frame-candidate-keeps-principal")
    planned = _plane(fake, monkeypatch).rebind_plan(frame="frame-b")
    kept = "frame_4a9a5a3432f352d9d64a"
    assert planned["principal_slots"] == [
        {"slot": "candidate", "principal_before": kept, "principal_after": kept, "changes": False}
    ]
    assert planned["apply_refused"] is None and planned["gateway_binding"] is None


def test_v0_1_9_keeps_a_principal_v0_1_8_already_carried(monkeypatch):
    """A route v0.1.8 carried to the cfg-2 name stays there when v0.1.9 rebinds to cfg-3."""
    fake = _corpus_service("rebind-frame-keeps-carried-principal")
    planned = _plane(fake, monkeypatch).rebind_plan(frame="frame-a")
    assert (planned["principal_before"], planned["principal_after"]) == (AFTER, AFTER)
    assert planned["apply_refused"] is None and planned["gateway_binding"] is None
    (move,) = planned["derived_moves"]
    assert move["principal"] == AFTER and move["derived_principal"] not in (BEFORE, AFTER)


# -- plan_change over the three summary shapes (pure) -----------------------------------------


def _plan(summary: dict, *, candidate: dict | None = None) -> dict:
    case = _corpus("rebind-frame-keeps-principal")
    record = json.loads(json.dumps(case["plan"]["expect"]["record"]))
    if candidate is not None:
        record["state"]["frames"]["frame-a"]["candidate"] = candidate
    return {"record": record, "summary": summary}


V017 = {"config_revision_before": "cfg-1", "config_revision_after": "cfg-2"}
V018 = {
    **V017,
    "routes_carried": [
        {"slot": "active", "epoch": 3, "principal_before": BEFORE, "principal_after": AFTER}
    ],
}
V019 = {**V017, "principals_kept": [{"slot": "active", "epoch": 3, "principal": BEFORE}]}


def test_v0_1_7_summary_is_refused_and_names_v0_1_9():
    change = rebind_principal.plan_change(_plan(V017), "frame-a")
    assert change["principal_changes"] is True and change["keeps_principals"] is False
    refused = change["apply_refused"]
    assert "neither principals_kept nor routes_carried" in refused
    assert "predates hq-service v0.1.8 (bh-hq-c9s)" in refused
    assert "Upgrade hq-service to v0.1.9 or later (bh-hq-2n6v" in refused
    assert "no Gateway binding changes" in refused and "bh 0.44.2 or later" in refused
    assert "Upgrade hq-service to v0.1.8" not in refused
    assert change["gateway_binding"] is None


def test_v0_1_8_summary_still_carries_and_asks_for_the_gateway_repoint():
    change = rebind_principal.plan_change(_plan(V018), "frame-a")
    assert change["principal_changes"] is True and change["carries_routes"] is True
    assert change["keeps_principals"] is False and change["apply_refused"] is None
    assert (
        f"re-point the frame's Gateway binding (hq-authn.json) to {AFTER}"
        in (change["gateway_binding"])
    )
    assert "v0.1.9, bh-hq-2n6v, keeps the principal" in change["gateway_binding"]
    (line,) = rebind_principal.applied_notes("frame-a", change)
    assert "Re-point the frame's Gateway binding" in line


def test_principals_kept_wins_when_both_fields_are_present():
    change = rebind_principal.plan_change(_plan({**V018, **V019}), "frame-a")
    assert change["keeps_principals"] is True and change["principal_changes"] is False
    assert change["gateway_binding"] is None and change["apply_refused"] is None


def test_an_empty_principals_kept_list_is_a_v0_1_9_plan():
    """No slot routed yet (a frame not yet registered): it is minted under the rebound grant."""
    change = rebind_principal.plan_change(_plan({**V017, "principals_kept": []}), "frame-a")
    assert change["keeps_principals"] is True and change["apply_refused"] is None
    assert change["principal_slots"] == [
        {"slot": "active", "principal_before": None, "principal_after": AFTER, "changes": False}
    ]
    assert change["derived_moves"] == []
    assert rebind_principal.applied_notes("frame-a", change) == []
    assert "no slot is registered yet" in rebind_principal.kept_notes("frame-a", change)[0]


def test_an_unrouted_candidate_beside_a_kept_active_is_not_refused():
    """Against v0.1.8-and-older bh over-refuses an unrouted candidate; v0.1.9 says what it keeps,
    so the candidate is simply minted under the grant it registers with."""
    case = _corpus("rebind-frame-keeps-principal")
    active = case["plan"]["expect"]["record"]["state"]["frames"]["frame-a"]["active"]
    candidate = json.loads(json.dumps(active))
    candidate["authority"].update(holder_identity="host-c", instance_ref="inst-host-c")
    change = rebind_principal.plan_change(_plan(V019, candidate=candidate), "frame-a")
    assert [entry["slot"] for entry in change["principal_slots"]] == ["active", "candidate"]
    assert change["principal_slots"][1]["principal_before"] is None
    assert change["principal_slots"][1]["principal_after"] == principal_of(candidate["authority"])
    assert change["apply_refused"] is None and change["gateway_binding"] is None


def test_a_kept_principal_of_another_epoch_is_refused():
    summary = {**V017, "principals_kept": [{"slot": "active", "epoch": 2, "principal": BEFORE}]}
    change = rebind_principal.plan_change(_plan(summary), "frame-a")
    assert "epoch 2" in change["apply_refused"] and "epoch 3" in change["apply_refused"]
    assert change["gateway_binding"] is None


def test_a_rebind_that_moves_no_derived_name_needs_no_frame_client_note():
    summary = {**V017, "principals_kept": [{"slot": "active", "epoch": 3, "principal": AFTER}]}
    change = rebind_principal.plan_change(_plan(summary), "frame-a")
    assert change["derived_moves"] == []
    assert rebind_principal.applied_notes("frame-a", change) == []
    assert len(rebind_principal.kept_notes("frame-a", change)) == 1


@pytest.mark.parametrize("route", ["api", "sql"])
def test_the_caveat_no_longer_says_every_frame_rebind_needs_a_gateway_repoint(route):
    text = rebind_principal.caveat(route)
    assert "renames the frame's SQL principal" not in text
    assert "v0.1.9 or later (bh-hq-2n6v) keeps the frame's principal" in text
    assert "no Gateway binding change" in text and "bh 0.44.2 or later (bh-fkuzyn)" in text
    assert "v0.1.8 (bh-hq-c9s) renames it" in text
    assert "until bh-fkuzyn" not in text


def test_the_sql_refusal_is_bhs_own_code():
    moves = [{"slot": "active", "principal_before": BEFORE, "principal_after": AFTER}]
    text = rebind_principal.sql_refusal("frame-a", moves)
    assert text.startswith("rebind_changes_derived_principal: rebind --frame frame-a")
    assert rebind_principal.ORPHAN_CODE not in text
    assert f"active {BEFORE} -> {AFTER}" in text and "BH_HQ_REBIND_SQL_ONLY_FLEET=1" in text
    assert "only against hq-service v0.1.9 or later" in text


# -- end to end on hq.route: api against a v0.1.9 service --------------------------------------


def _registered_eligibility(service: FakeHqService) -> dict:
    """``GET /eligibility/{frame}`` as hq-service v0.1.9 reads it: the principal is the
    registered one (found by frame, holder, instance and epoch), the derived one only when the
    registry has no such row; the route names its instance."""
    active = service.authority_state["frames"][FRAME]["active"]
    authority = active["authority"]
    incarnation = (FRAME, authority["holder_identity"], authority["instance_ref"])
    registered = [
        name
        for name, held in service.principals.items()
        if (held.frame_id, held.holder, held.instance) == incarnation
        and held.epoch == authority["epoch"]
    ]
    principal = registered[0] if len(registered) == 1 else principal_of(authority)
    return {
        "head": service.head,
        "config_head": service.config_head,
        "frame_id": FRAME,
        "active": active,
        "principal": principal,
        "epoch": authority["epoch"],
        "route": (
            {
                "carrier": "service",
                "signer_fingerprint": authority["key_fingerprint"],
                "instance_ref": authority["instance_ref"],
            }
            if len(registered) == 1
            else None
        ),
        "liveness": None,
        "release": None,
    }


def test_rebind_frame_on_v0_1_9_keeps_the_principal_and_the_frame_renews_under_it(
    service, joined, tripwires, monkeypatch
):
    before, derived_after = joined
    service.frame_rebind = "keep"
    service.reads[f"/eligibility/{FRAME}"] = lambda: _registered_eligibility(service)

    plan = _rebind(service, "--plan")
    assert plan.exit_code == 0, plan.output
    shown = _result(plan.stdout)
    assert (shown["principal_before"], shown["principal_after"]) == (before, before)
    assert shown["principals_kept"] == [{"slot": "active", "epoch": 0, "principal": before}]
    assert shown["apply_refused"] is None and shown["gateway_binding"] is None
    assert "keeps the frame's SQL principal" in plan.output
    assert "re-point" not in plan.output

    applied = _rebind(service, "--confirm", "--expected-revision", service.head)
    assert applied.exit_code == 0, applied.output
    reported = _result(applied.stdout)
    assert reported["principal_changes"] is False
    assert reported["principals_kept"] == [{"slot": "active", "epoch": 0, "principal": before}]
    assert "re-point" not in applied.output
    assert f"{before} -> {derived_after}" in applied.output  # the frame-client reminder
    assert service.authority_state["frames"][FRAME]["active"]["authority"]["config_revision"] == (
        TARGET
    )
    assert service.principals.keys() == {before}  # nothing renamed

    # The frame takes the registered principal from eligibility, not the derived one.
    anchor, renewed = _renew(service, monkeypatch)
    assert anchor.principal == before != derived_after
    assert renewed.outcome == "accepted"

    _forbid_the_rest_of_provision(monkeypatch)
    registered = _publish_registration()
    assert registered.exit_code == 0, registered.output
    (envelope,) = _registrations(service)
    assert envelope["request"]["principal"] == before
    assert tripwires == []
