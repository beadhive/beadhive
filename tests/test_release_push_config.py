"""Step 2's own switch, ``work.validation_trust.<entry>.release_push`` (bh-qe5hk5.4; trust ADR
Amendment RX, RX.6, RX.8 X8 and RX.10).

A config read and nothing else, distinct from step 1's ``release-exact`` in ``accept_at``: it
holds only on top of step 1 (R5 included), only when every entry accepting ``release-exact`` sets
it, and removing it is the rollback.  Planted dummy pins only.

| Check | Expected | Tests |
|---|---|---|
| Default | off, nothing read past the raw trust section | ``test_*_reads_nothing_*`` |
| Set without step 1 accepted | refused, loudly (``problems()``) | ``test_release_push_without_*`` |
| Step 1 accepted, switch set | on | ``test_the_step_2_predicate`` |
| One accepting entry without the switch | off for the hive | ``test_every_accepting_entry_*`` |
| Rollback: the switch removed | off, step 1 unchanged | ``test_removing_the_switch_*`` |
| Keys B's run may prove (bh-nikdq5) | routing ``accepts`` and ``accept_keys`` both; ``None`` when
  step 2 reads no entry | ``test_release_push_keys_*`` |
"""

from __future__ import annotations

import pytest
from tests.test_release_exact_read import EXACT, _r5, _routing, _rule, _trust_cfg
from tests.test_validation_routed_gate import _cfg, gh, git_env, hive, local

from beadhive import selective_validation
from beadhive.modules.config.contracts import ValidationTrustConfig

_FIXTURES = (git_env, hive)

ACCEPTED = ["submit", EXACT]


def test_release_push_defaults_off():
    rule = ValidationTrustConfig.model_validate({"type": "gh-actions"})
    assert rule.release_push is False and rule.problems("gh-m") == []


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "shadow", "accept_at": ACCEPTED},
        {"mode": "off"},
        {"accept_at": ["submit"]},
        {"accept_at": ["submit"], "shadow_at": [EXACT]},
    ],
    ids=["shadow-mode", "off", "no-release-exact", "release-exact-in-shadow"],
)
def test_release_push_without_release_exact_accepted_is_refused(changes):
    rule = ValidationTrustConfig.model_validate(_rule(release_push=True, **changes))
    assert any(
        "release_push is set without release-exact accepted" in p for p in rule.problems("gh-m")
    )


def test_release_push_on_top_of_step_1_is_not_refused():
    rule = ValidationTrustConfig.model_validate(_rule(release_push=True, accept_at=ACCEPTED))
    assert rule.problems("gh-m") == []


@pytest.mark.parametrize(
    ("changes", "step1", "step2"),
    [
        ({}, False, False),
        ({"accept_at": ACCEPTED}, True, False),
        ({"accept_at": ACCEPTED, "release_push": True}, True, True),
        ({"accept_at": ACCEPTED, "release_push": False}, True, False),
        ({"shadow_at": [EXACT], "release_push": True}, False, False),  # refused config
        ({"mode": "shadow", "accept_at": ACCEPTED, "release_push": True}, False, False),
    ],
    ids=["unconfigured", "step-1-only", "step-2", "switch-false", "shadow-refused", "mode-shadow"],
)
def test_the_step_2_predicate(hive, monkeypatch, changes, step1, step2):
    entry, _repo = hive
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)
    _r5(monkeypatch)
    cfg = _trust_cfg(**changes)
    assert selective_validation.release_exact_accepted(cfg, entry) is step1
    assert selective_validation.release_push_accepted(cfg, entry) is step2


@pytest.mark.parametrize(
    "over",
    [{"validation": "conservative"}, {"landing": "pr"}, {"shared_land": True}],
    ids=["conservative", "pr", "shared-land"],
)
def test_r5_keeps_step_2_off(hive, monkeypatch, over):
    entry, _repo = hive
    _r5(monkeypatch, **over)
    cfg = _trust_cfg(accept_at=ACCEPTED, release_push=True)
    assert not selective_validation.release_push_accepted(cfg, entry)


def test_every_accepting_entry_must_set_the_switch(hive, monkeypatch):
    """A second entry accepting ``release-exact`` without the switch would count at the release
    push through the shared column, so the hive stays off until both set it."""
    entry, _repo = hive
    _r5(monkeypatch)
    routing = {
        "enabled": True,
        "backends": [
            gh("gh-m", dispatch="main-with-input"),
            gh("gh-n", dispatch="main-with-input", repository="other/other"),
            local(),
        ],
    }
    both = {"accept_at": ACCEPTED, "release_push": True}
    one = _cfg(routing, trust={"gh-m": _rule(**both), "gh-n": _rule(accept_at=ACCEPTED)})
    two = _cfg(routing, trust={"gh-m": _rule(**both), "gh-n": _rule(**both)})
    assert selective_validation.release_exact_accepted(one, entry)
    assert not selective_validation.release_push_accepted(one, entry)
    assert selective_validation.release_push_accepted(two, entry)


def test_removing_the_switch_is_the_rollback_and_leaves_step_1(hive, monkeypatch):
    entry, _repo = hive
    _r5(monkeypatch)
    on = _trust_cfg(accept_at=ACCEPTED, release_push=True)
    rule = on["work"]["validation_trust"]["gh-m"]
    assert selective_validation.release_push_accepted(on, entry)
    del rule["release_push"]
    assert not selective_validation.release_push_accepted(on, entry)
    assert selective_validation.release_exact_accepted(on, entry)  # step 1 stays as configured


def test_the_step_2_predicate_reads_nothing_past_the_raw_section_when_unset(hive, monkeypatch):
    from beadhive.bootstrap import attested_validation

    entry, _repo = hive

    def boom(*_a, **_k):
        pytest.fail("read past the config while release_push is set nowhere")

    monkeypatch.setattr(selective_validation, "hive_trust_settings", boom)
    monkeypatch.setattr(attested_validation, "trust_inputs", boom)
    for cfg in (_cfg(None), _cfg(_routing()), _trust_cfg(), _trust_cfg(accept_at=ACCEPTED)):
        assert not selective_validation.release_push_accepted(cfg, entry)


# ---- the keys B's release-exact run may prove (bh-nikdq5) ------------------------------------


@pytest.mark.parametrize(
    ("accepts", "accept_keys", "remote"),
    [
        (None, ["unit"], {"unit"}),  # accepts every key; the trust rule counts unit only
        (["docs"], ["unit", "docs"], {"docs"}),  # the routing entry takes docs only
        (["docs"], ["unit"], set()),  # routed and accepted never meet: every key is local
    ],
    ids=["accept-keys", "routing-accepts", "disjoint"],
)
def test_release_push_keys_reads_accepts_and_accept_keys(hive, accepts, accept_keys, remote):
    from beadhive.bootstrap import attested_validation

    entry, _repo = hive
    backend = gh("gh-m", dispatch="main-with-input")
    if accepts is not None:
        backend["accepts"] = {"keys": accepts}
    cfg = _cfg(
        {"enabled": True, "backends": [backend, local()]},
        trust={"gh-m": _rule(accept_at=ACCEPTED, accept_keys=accept_keys, release_push=True)},
    )
    assert attested_validation.release_push_keys(cfg, entry, ("unit", "docs")) == remote


@pytest.mark.parametrize(
    "cfg",
    [_cfg(None), _trust_cfg(accept_at=ACCEPTED), _trust_cfg(shadow_at=[EXACT], release_push=True)],
    ids=["no-routing", "switch-unset", "refused"],
)
def test_release_push_keys_is_none_when_step_2_reads_no_entry(hive, cfg):
    from beadhive.bootstrap import attested_validation

    entry, _repo = hive
    assert attested_validation.release_push_keys(cfg, entry, ("unit", "docs")) is None
