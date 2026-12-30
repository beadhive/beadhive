"""`work.validation_routing` and `work.validation_trust` (bh-nr83ti): the routing ADR's D1 and D3
and the trust ADR's section 8, as config.

One test per refusal: every refusal of trust ADR section 8 and routing ADR D3, each asserting the
message names the field and the rule. Offline, clock-free, no git, network or hive. Every
credential-shaped value here is a planted dummy.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from beadhive import config_store
from beadhive.config_partition import host_override_value_allowed, partition_of
from beadhive.config_validate import (
    validate_config,
    validation_routing_notes,
    validation_routing_problems,
)
from beadhive.fleet_reader_guard import KEY_MIN_READER
from beadhive.modules.config import contracts as config_contracts
from beadhive.modules.config.application import validation_routing as checks
from beadhive.modules.config.contracts import (
    GhActionsRoutingBackend,
    LocalRoutingBackend,
    ValidationRoutingConfig,
    ValidationTrustConfig,
    WorkConfig,
)

#: Planted dummies only: never a real token, digest, identity or repository id.
DIGEST = "a" * 64
IDENTITY = "https://github.com/example/example/.github/workflows/verdict.yml@refs/heads/main"
SEED_IDENTITY = "https://github.com/example/example/.github/workflows/seed.yml@refs/heads/main"
DUMMY_TOKEN = "ghp_" + "Z" * 36


def _gh(name: str = "gh-actions", **fields) -> dict:
    return {"name": name, "type": "gh-actions", "repository": "example/example", **fields}


def _local(name: str = "factory-local-any", **fields) -> dict:
    return {"name": name, "type": "local", **fields}


def _routing(*backends: dict, **fields) -> dict:
    return {"enabled": True, "backends": list(backends), **fields}


def _trust(**fields) -> dict:
    return {"type": "gh-actions", **fields}


def _refused(model, data: dict) -> str:
    with pytest.raises(ValidationError) as caught:
        model.model_validate(data)
    return str(caught.value)


def _findings(global_work: dict, hive_work: dict | None = None, **kw) -> checks.RoutingFindings:
    return checks.check_scope(global_work, hive_work, **kw)


# ---- defaults: off, and existing configs load unchanged --------------------------------------


def test_defaults_are_routing_disabled_and_no_trust():
    work = WorkConfig()
    assert work.validation_routing.enabled is False
    assert work.validation_routing.backends == []
    assert work.validation_routing.problems() == []
    assert work.validation_trust == {}
    entry = ValidationTrustConfig.model_validate(_trust())
    assert entry.mode == "off" and entry.accept_at == [] and entry.accept_keys == []
    assert entry.validator_digests == [] and entry.problems("gh-actions") == []
    assert not entry.accepts_at("submit")


@pytest.mark.parametrize(
    "bad",
    [
        {"dispatch_lookup_attempts": 0},
        {"dispatch_lookup_attempts": 201},
        {"dispatch_lookup_delay_seconds": -1},
        {"dispatch_lookup_delay_seconds": 61},
    ],
)
def test_the_dispatch_lookup_budget_is_bounded(bad):
    entry = GhActionsRoutingBackend.model_validate(_gh())
    assert (entry.dispatch_lookup_attempts, entry.dispatch_lookup_delay_seconds) == (40, 3.0)
    assert "dispatch_lookup" in _refused(GhActionsRoutingBackend, _gh(**bad))
    assert GhActionsRoutingBackend.model_validate(
        _gh(dispatch_lookup_attempts=200, dispatch_lookup_delay_seconds=0)
    )


def test_routing_defaults_match_the_adr():
    section = ValidationRoutingConfig()
    assert (section.advisory_shadow, section.retry_unknown, section.unhealthy_after) == (
        True,
        1,
        3,
    )
    assert (section.health_ttl_s, section.cooldown_s, section.fnox_config) == (60, 600, "")
    entry = GhActionsRoutingBackend.model_validate(_gh())
    assert entry.dispatch == "candidate-ref" == entry.dispatch_shape
    assert entry.workflow == ".github/workflows/validate.yml"
    assert (entry.workflow_name, entry.max_parallel, entry.timeout_seconds) == (
        "validate",
        17,
        3600,
    )
    assert (entry.ref_base, entry.ref_prefix, entry.prune_after_days) == (
        "refs/heads/bh/validate/",
        "refs/heads/bh/validate/",
        7,
    )
    assert entry.token_ref is None and entry.runner_labels == [] and entry.shards == {}
    assert entry.accepts.keys is None and entry.accepts.unknown_duration == "skip"
    local = LocalRoutingBackend.model_validate(_local())
    assert local.max_queued is None and local.dispatch_shape == "in-process"
    assert not local.is_remote and entry.is_remote


def test_an_existing_config_loads_unchanged():
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {
            "validation": "relaxed",
            "validation_remote": {"enabled": True, "repository": "example/example", "keys": ["a"]},
        },
        "managed_repos": [{"repo": "example", "prefix": "ex", "work": {"validation": "loose"}}],
    }
    assert validate_config(cfg) == []
    assert validation_routing_problems(cfg) == []
    assert validation_routing_notes(cfg) == []
    dumped = WorkConfig.model_validate(cfg["work"]).model_dump()
    assert dumped["validation_routing"]["enabled"] is False
    assert dumped["validation_trust"] == {}


def test_a_complete_routing_and_trust_config_validates_with_no_findings():
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {
            "validation_routing": _routing(
                _local("factory-local", accepts={"max_expected_s": 120}),
                _gh(
                    dispatch="main-with-input",
                    shards={"stateful": 4},
                    accepts={"keys": ["stateful", "docs"]},
                    token_ref="fnox:github/VALIDATE_TOKEN",
                    timeout="45m",
                    runner_labels=["ubuntu-24.04"],
                ),
                _local(),
                fnox_config="/etc/beadhive/fnox.toml",
            ),
            "validation_trust": {
                "gh-actions": _trust(
                    mode="accept",
                    accept_at=["submit", "merge"],
                    accept_keys=["docs"],
                    validator_digests=[DIGEST],
                    pins={
                        "repository_id": 1,
                        "identity": IDENTITY,
                        "source_ref": "refs/heads/main",
                        "trusted_root_sha256": DIGEST,
                        "seed_identity": SEED_IDENTITY,
                    },
                )
            },
        },
    }
    assert validate_config(cfg) == []
    assert validation_routing_problems(cfg) == []
    assert validation_routing_notes(cfg) == []


# ---- trust ADR section 8: refusals -----------------------------------------------------------


@pytest.mark.parametrize("column", ["molecule", "union", "postland", "deploy"])
def test_trust_refuses_a_column_outside_the_accept_columns(column):
    message = _refused(ValidationTrustConfig, _trust(accept_at=["submit", column]))
    assert (
        "accept_at" in message
        and "['submit', 'merge', 'finish', 'finish-exact', 'release-exact']" in message
    )
    assert "refused at index [1]" in message
    assert "finish-exact" in message  # names a main-bound column


# ---- Amendment S1B: finish-exact and shadow_at (outcome table) ---------------------------------


def _problems(**fields) -> list[str]:
    return ValidationTrustConfig.model_validate(_trust(**fields)).problems("e")


@pytest.mark.parametrize(
    ("fields", "refused"),
    [
        ({}, False),  # nothing configured
        ({"accept_at": ["submit", "finish-exact"]}, False),
        ({"accept_at": ["finish-exact", "submit"]}, False),
        ({"accept_at": ["finish-exact"]}, True),  # decision 6: needs submit
        ({"accept_at": ["merge", "finish-exact"]}, True),
        ({"accept_at": ["submit"], "shadow_at": ["finish-exact"]}, False),
        ({"accept_at": ["release-exact"]}, True),  # RX decision 5: needs submit
        ({"accept_at": ["merge", "release-exact"]}, True),
        ({"accept_at": ["submit", "release-exact"]}, False),
        ({"shadow_at": ["release-exact"]}, False),  # shadow needs no submit
        ({"shadow_at": ["finish-exact"]}, False),  # shadow needs no submit
        ({"accept_at": ["submit"], "shadow_at": ["submit"]}, True),  # overlap
        ({"accept_at": ["submit", "finish-exact"], "shadow_at": ["finish-exact"]}, True),
    ],
)
def test_finish_exact_and_shadow_at_problems(fields, refused):
    found = _problems(**fields)
    assert bool(found) is refused, found


def test_accept_at_release_exact_without_submit_names_submit():
    (message,) = _problems(accept_at=["release-exact"])
    assert "release-exact without submit" in message


def test_accept_at_finish_exact_without_submit_names_submit():
    (message,) = _problems(accept_at=["finish-exact"])
    assert "finish-exact without submit" in message


@pytest.mark.parametrize("column", ["molecule", "union", "postland", "deploy"])
@pytest.mark.parametrize("field", ["accept_at", "shadow_at"])
def test_molecule_and_unknown_columns_stay_refused(field, column):
    message = _refused(ValidationTrustConfig, _trust(**{field: [column]}))
    assert field in message and "finish-exact" in message


def test_shadow_at_refuses_a_repeated_column():
    message = _refused(ValidationTrustConfig, _trust(shadow_at=["merge", "merge"]))
    assert "shadow_at must not repeat" in message


def test_shadow_at_defaults_empty():
    assert ValidationTrustConfig.model_validate(_trust()).shadow_at == []


def test_trust_refuses_local_as_a_type():
    message = _refused(ValidationTrustConfig, _trust(type="local"))
    assert "type local is refused" in message and "may not have one" in message


def test_trust_refuses_seed_identity_equal_to_identity():
    entry = ValidationTrustConfig.model_validate(
        _trust(pins={"identity": IDENTITY, "seed_identity": IDENTITY})
    )
    (problem,) = entry.problems("gh-actions")
    assert "work.validation_trust.gh-actions.pins.seed_identity equals pins.identity" in problem
    assert "condition 9" in problem


@pytest.mark.parametrize(
    "seed_identity",
    [
        "https://github.com/example/example/.github/workflows/seed.yml@refs/heads/feature",
        "https://github.com/example/example/.github/workflows/seed.yml@refs/heads/main-x",
        "https://github.com/example/example/.github/workflows/seed.yml@refs/heads/mainline",
        # two refs: the source ref must be main and only main (bh-envkyx review note)
        "https://github.com/example/example/.github/workflows/seed.yml@refs/heads/x@refs/heads/main",
    ],
)
def test_trust_refuses_a_seed_identity_off_main(seed_identity):
    message = _refused(ValidationTrustConfig, _trust(pins={"seed_identity": seed_identity}))
    assert "pins.seed_identity must name exactly one ref, ending @refs/heads/main" in message
    assert "Amendment LC, LC.1" in message


def test_trust_takes_the_seed_workflows_identity_on_main():
    seed = "https://github.com/example/example/.github/workflows/validate-seed.yml@refs/heads/main"
    entry = ValidationTrustConfig.model_validate(
        _trust(pins={"identity": IDENTITY, "seed_identity": seed})
    )
    assert entry.pins.seed_identity == seed
    assert entry.problems("gh-actions") == []
    empty = ValidationTrustConfig.model_validate(_trust(pins={"identity": IDENTITY}))
    assert empty.pins.seed_identity == ""  # the LC.5 rollback: only cache none qualifies


def test_trust_refuses_accept_mode_with_empty_validator_digests():
    entry = ValidationTrustConfig.model_validate(_trust(mode="accept", accept_at=["submit"]))
    (problem,) = entry.problems("gh-actions")
    assert "work.validation_trust.gh-actions.validator_digests is empty with mode accept" in problem
    shadow = ValidationTrustConfig.model_validate(_trust(mode="shadow"))
    assert shadow.problems("gh-actions") == []  # an empty allow-list allows shadow


def test_trust_set_in_a_hive_layer_is_refused_loudly():
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "managed_repos": [
            {
                "repo": "example",
                "prefix": "ex",
                "work": {"validation_trust": {"gh-actions": _trust()}},
            }
        ],
    }
    assert validate_config(cfg) == []  # schema-valid: the refusal is the layer rule
    (problem,) = validation_routing_problems(cfg)
    assert problem["level"] == "error"
    assert "managed_repos[0] (ex)" in problem["message"]
    assert "work.validation_trust is set in a per-hive layer" in problem["message"]
    assert "global layer only" in problem["message"]


def test_trust_set_in_the_host_layer_is_refused_loudly():
    host = {"work": {"validation_trust": {"gh-actions": {"type": "gh-actions", "mode": "accept"}}}}
    violations = config_store.fleet_override_violations(host)
    assert violations == [
        "work.validation_trust.gh-actions.type",
        "work.validation_trust.gh-actions.mode",
    ]
    assert partition_of("work.validation_trust") == "fleet"


def test_trust_refuses_gitea_act_with_the_deferral_message():
    message = _refused(ValidationTrustConfig, _trust(type="gitea-act"))
    assert "'gitea-act' is refused" in message and "deferred to a later molecule" in message


def test_trust_refuses_a_malformed_validator_digest_and_entry_name():
    assert "64 lowercase hex" in _refused(
        ValidationTrustConfig, _trust(validator_digests=["not-a-digest"])
    )
    message = _refused(WorkConfig, {"validation_trust": {"bad name": _trust()}})
    assert "work.validation_trust entry names" in message


def test_trust_reads_a_yaml_1_1_off_as_off():
    assert ValidationTrustConfig.model_validate(_trust(mode=False)).mode == "off"
    assert "mode" in _refused(ValidationTrustConfig, _trust(mode=True))


def test_trust_accepts_at_needs_accept_mode():
    entry = ValidationTrustConfig.model_validate(
        _trust(mode="shadow", accept_at=["submit"], validator_digests=[DIGEST])
    )
    assert not entry.accepts_at("submit")
    accept = entry.model_copy(update={"mode": "accept"})
    assert accept.accepts_at("submit") and not accept.accepts_at("merge")


# ---- trust: per-hive checks on the effective config ------------------------------------------


def test_a_trust_name_matching_a_routed_entry_of_another_type_is_refused():
    work = {
        "validation_routing": _routing(_local("factory-local")),
        "validation_trust": {"factory-local": _trust()},
    }
    (problem,) = _findings(work).problems
    assert "work.validation_trust.factory-local.type is 'gh-actions'" in problem
    assert "routes 'factory-local' as type 'local'" in problem and "re-approved" in problem


def test_an_unmatched_trust_name_is_inert_with_a_doctor_note_and_no_refusal():
    work = {
        "validation_routing": _routing(_local()),
        "validation_trust": {"gh-actions": _trust(mode="shadow")},
    }
    found = _findings(work)
    assert found.problems == ()
    (note,) = found.notes
    assert "work.validation_trust.gh-actions is inert here" in note and "never consulted" in note


def test_a_hive_narrows_trust_by_leaving_the_entry_out_of_its_backends():
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {
            "validation_routing": _routing(_gh(), _local()),
            "validation_trust": {"gh-actions": _trust(mode="shadow")},
        },
        "managed_repos": [
            {
                "repo": "narrow",
                "prefix": "nw",
                "work": {"validation_routing": {"backends": [_local()]}},
            }
        ],
    }
    assert validation_routing_problems(cfg) == []
    (note,) = validation_routing_notes(cfg)
    assert note.startswith("`managed_repos[0] (nw)`:") and "gh-actions is inert here" in note


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        ({"validation": "loose"}, "work.validation is loose"),
        ({"landing": "pr"}, "work.landing is pr"),
    ],
)
def test_od1_an_accept_mode_remote_entry_in_a_loose_or_pr_hive_is_inert_not_refused(
    setting, reason
):
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {
            "validation_routing": _routing(_gh(dispatch="main-with-input"), _local()),
            "validation_trust": {
                "gh-actions": _trust(
                    mode="accept",
                    accept_at=["submit"],
                    accept_keys=["docs"],
                    validator_digests=[DIGEST],
                )
            },
        },
        "managed_repos": [{"repo": "lax", "prefix": "lx", "work": setting}],
    }
    assert validate_config(cfg) == []  # it loads
    assert validation_routing_problems(cfg) == []  # no condition-13 refusal (OD1 = A)
    (note,) = validation_routing_notes(cfg)
    assert note.startswith("`managed_repos[0] (lx)`:")
    assert "work.validation_trust.gh-actions (mode accept) is inert here" in note
    assert reason in note and "OD1 = A" in note


def test_od1_has_no_note_for_a_non_accept_entry_or_a_relaxed_local_hive():
    work = {
        "validation": "loose",
        "validation_routing": _routing(_gh(), _local()),
        "validation_trust": {"gh-actions": _trust(mode="shadow")},
    }
    assert _findings(work) == checks.RoutingFindings()
    work["validation"] = "relaxed"
    work["validation_trust"]["gh-actions"] = _trust(mode="accept", validator_digests=[DIGEST])
    assert _findings(work) == checks.RoutingFindings()


def test_routing_off_has_no_per_hive_trust_findings():
    work = {
        "validation_routing": {"backends": [_local("factory-local")]},
        "validation_trust": {"factory-local": _trust(), "elsewhere": _trust()},
    }
    assert _findings(work) == checks.RoutingFindings()


# ---- routing ADR D3: load-time refusals -------------------------------------------------------


def test_routing_refuses_gitea_act_with_the_deferral_message():
    message = _refused(ValidationRoutingConfig, _routing(_gh(type="gitea-act"), _local()))
    assert "work.validation_routing.backends[0].type 'gitea-act' is refused" in message
    assert "deferred to a later molecule" in message


@pytest.mark.parametrize("kind", ["hyperqueue", "k8s-kueue"])
def test_routing_refuses_a_reserved_type_as_not_implemented(kind):
    message = _refused(ValidationRoutingConfig, _routing(_local(), {"name": "x", "type": kind}))
    assert f"backends[1].type '{kind}' is refused" in message and "not implemented" in message


def test_routing_refuses_an_unknown_type():
    message = _refused(ValidationRoutingConfig, _routing({"name": "x", "type": "buildkite"}))
    assert "backends[0].type must be one of ['local', 'gh-actions']" in message


def test_routing_refuses_repeated_names():
    message = _refused(ValidationRoutingConfig, _routing(_local("a"), _gh("a")))
    assert "work.validation_routing.backends names must be unique: ['a']" in message


def test_routing_refuses_a_bad_name():
    assert "backends[].name must match" in _refused(ValidationRoutingConfig, _routing(_local("-x")))


def test_routing_refuses_host_brake_in_v1():
    message = _refused(ValidationRoutingConfig, _routing(_local(accepts={"host_brake": ["green"]})))
    assert "accepts.host_brake is not implemented in v1" in message and "bh-6a76l.3" in message


def test_routing_refuses_an_empty_accepts_keys():
    message = _refused(ValidationRoutingConfig, _routing(_local(accepts={"keys": []})))
    assert "accepts.keys must not be empty" in message


def test_routing_refuses_shards_on_a_local_entry():
    message = _refused(ValidationRoutingConfig, _routing(_local(shards={"stateful": 4})))
    assert "shards is refused on a local routing entry" in message


@pytest.mark.parametrize(
    ("prefix", "rule"),
    [
        ("refs/bh/validate/", "must start with refs/heads/"),
        ("refs/heads/bh/validate", "must end with '/'"),
        ("refs/heads/main/", "must not equal, contain or sit under refs/heads/main"),
        ("refs/heads/wt/x/", "must not equal, contain or sit under refs/heads/wt"),
    ],
)
def test_routing_refuses_a_ref_prefix_outside_the_field_limits_at_load(prefix, rule):
    """bh-am7yv4: a prefix is a base or a namespace inside one, so the base hard limits refuse
    it at load, whatever layer it is in."""
    message = _refused(ValidationRoutingConfig, _routing(_gh(ref_prefix=prefix)))
    assert "backends[].ref_prefix" in message and rule in message


def test_a_ref_prefix_outside_the_effective_ref_base_is_a_merged_config_problem():
    """bh-am7yv4: whether ``ref_prefix`` sits under ``ref_base`` is judged on the effective
    section (problems()), not per layer: it loads, and the enabled section is refused."""
    section = ValidationRoutingConfig.model_validate(_routing(_gh(ref_prefix="refs/heads/x/")))
    assert any(
        "entry 'gh-actions'.ref_prefix (refs/heads/x/) must be the effective ref_base "
        "(refs/heads/bh/validate/)" in problem
        for problem in section.problems()
    )
    narrowed = ValidationRoutingConfig.model_validate(
        _routing(_gh(ref_base="refs/heads/alice/ci/", ref_prefix="refs/heads/alice/ci/x/"))
    )
    assert narrowed.problems() == []


def test_a_legacy_ref_prefix_alone_keeps_the_legacy_base():
    """bh-am7yv4: an entry written before ``ref_base`` existed (``ref_prefix:
    refs/heads/validate/``, no ``ref_base``) keeps loading, and keeps pushing there."""
    section = ValidationRoutingConfig.model_validate(
        _routing(_gh(ref_prefix="refs/heads/validate/"))
    )
    entry = section.backends[0]
    assert (entry.ref_base, entry.ref_prefix) == ("refs/heads/validate/", "refs/heads/validate/")
    assert section.problems() == []
    sub = GhActionsRoutingBackend.model_validate(_gh(ref_prefix="refs/heads/validate/team/"))
    assert sub.ref_base == "refs/heads/validate/"


def test_routing_accepts_a_validate_sub_prefix():
    section = ValidationRoutingConfig.model_validate(
        _routing(_gh(ref_prefix="refs/heads/bh/validate/gh/"))
    )
    assert section.backends[0].ref_prefix == "refs/heads/bh/validate/gh/"


def test_a_routed_entry_takes_the_same_ref_base_rules_and_defaults():
    """bh-am7yv4: a gh-actions entry carries ``ref_base`` with the section's rules."""
    entry = GhActionsRoutingBackend.model_validate(_gh(ref_base="refs/heads/alice/ci/"))
    assert entry.ref_prefix == "refs/heads/alice/ci/"
    narrowed = GhActionsRoutingBackend.model_validate(
        _gh(ref_base="refs/heads/alice/ci/", ref_prefix="refs/heads/alice/ci/m/")
    )
    assert narrowed.ref_prefix == "refs/heads/alice/ci/m/"
    outside = ValidationRoutingConfig.model_validate(
        _routing(_gh(ref_base="refs/heads/alice/ci/", ref_prefix="refs/heads/bh/validate/"))
    )
    assert any("must be the effective ref_base" in problem for problem in outside.problems())
    for base in (
        "refs/heads/",
        "refs/heads/main/",
        "refs/heads/wt/",
        "refs/tags/x/",
        "refs/heads/x",
        "refs/heads/a..b/",
    ):
        message = _refused(ValidationRoutingConfig, _routing(_gh(ref_base=base)))
        assert "backends[].ref_base must" in message, base


@pytest.mark.parametrize(
    ("workflow", "fine"),
    [
        ('on:\n  push:\n    branches: ["bh/validate/**"]\n', True),
        ('on:\n  push:\n    branches: ["bh/**"]\n', True),
        ("on: push\n", True),
        ('on:\n  push:\n    branches: ["validate/**"]\n', False),
        ('on:\n  push:\n    branches: ["bh/validate/*"]\n', False),
        ('on:\n  push:\n    branches: ["**", "!bh/validate/**"]\n', False),
        ('on:\n  push:\n    branches-ignore: ["bh/**"]\n', False),
        ("on:\n  workflow_dispatch: {}\n", False),
        ("on: [\n", False),
    ],
)
def test_a_validate_workflow_trigger_not_matching_the_base_is_flagged_with_the_fix(workflow, fine):
    found = checks.validate_trigger_problems(workflow, "refs/heads/bh/validate/")
    if fine:
        assert found == []
        return
    (problem,) = found
    assert '(set its on.push.branches to ["bh/validate/**"])' in problem


def test_trigger_checks_name_each_push_triggered_workflow_the_scope_relies_on():
    remote = {"enabled": True, "repository": "example/example", "keys": ["docs"]}
    assert checks.trigger_checks({"validation_remote": remote}) == [
        (".github/workflows/validate.yml", "refs/heads/bh/validate/")
    ]
    routed = _routing(
        _gh("a", ref_base="refs/heads/alice/ci/", max_parallel=5),
        _gh("b", dispatch="main-with-input", workflow=".github/workflows/vd.yml", max_parallel=5),
        _local(),
    )
    assert checks.trigger_checks({"validation_routing": {**routed, "enabled": True}}) == [
        (".github/workflows/validate.yml", "refs/heads/alice/ci/")
    ]
    assert checks.trigger_checks({}) == []


def test_a_legacy_ref_prefix_config_checks_its_trigger_against_the_legacy_base():
    """bh-am7yv4 review: a pre-upgrade config (``ref_prefix: refs/heads/validate/``, no
    ``ref_base``) is checked against the legacy base it still pushes under, so its unchanged
    ``validate/**`` trigger is clean and a moved ``bh/validate/**`` one is flagged."""
    remote = {
        "enabled": True,
        "repository": "example/example",
        "keys": ["docs"],
        "ref_prefix": "refs/heads/validate/",
    }
    [(workflow, base)] = checks.trigger_checks({"validation_remote": remote})
    assert (workflow, base) == (".github/workflows/validate.yml", "refs/heads/validate/")
    legacy_trigger = 'on:\n  push:\n    branches: ["validate/**"]\n'
    assert checks.validate_trigger_problems(legacy_trigger, base) == []
    moved = 'on:\n  push:\n    branches: ["bh/validate/**"]\n'
    assert checks.validate_trigger_problems(moved, base) != []
    assert _findings({"validation_remote": remote}).problems == ()


def test_routing_refuses_a_malformed_token_ref_without_echoing_it():
    message = _refused(ValidationRoutingConfig, _routing(_gh(token_ref=DUMMY_TOKEN)))
    assert "backends[].token_ref must be fnox:<profile>/<KEY>" in message
    assert DUMMY_TOKEN not in message
    hyphen_key = _refused(
        ValidationRoutingConfig, _routing(_gh(token_ref="fnox:gh/validate-token"))
    )
    assert "token_ref must be fnox:<profile>/<KEY>" in hyphen_key


_CREDENTIAL_SHAPED_ROUTING = (
    # (the refused field as the message names it, a routing section carrying the dummy)
    ("backends[].name", _routing(_gh(name=DUMMY_TOKEN))),
    ("backends[].name", _routing(_local(name=DUMMY_TOKEN))),
    ("backends[].repository", _routing(_gh(repository=f"example/{DUMMY_TOKEN}"))),
    ("backends[].workflow", _routing(_gh(workflow=f"x/{DUMMY_TOKEN}.yml"))),
    ("backends[].workflow_name", _routing(_gh(workflow_name=DUMMY_TOKEN))),
    ("backends[].runner_labels", _routing(_gh(runner_labels=[DUMMY_TOKEN]))),
    ("backends[].accepts.keys", _routing(_gh(accepts={"keys": [DUMMY_TOKEN]}))),
    ("backends[].accepts.keys", _routing(_local(accepts={"keys": ["unit", DUMMY_TOKEN]}))),
    ("backends[].shards", _routing(_gh(shards={DUMMY_TOKEN: 2}))),
    ("backends[].ref_prefix", _routing(_gh(ref_prefix=f"refs/heads/bh/validate/{DUMMY_TOKEN}/"))),
    ("backends[].ref_base", _routing(_gh(ref_base=f"refs/heads/{DUMMY_TOKEN}/"))),
    ("fnox_config", {"fnox_config": f"/etc/{DUMMY_TOKEN}.toml"}),
)

_CREDENTIAL_SHAPED_TRUST = (
    ("fence_mechanisms", _trust(fence_mechanisms=[DUMMY_TOKEN])),
    ("accept_keys", _trust(accept_keys=[DUMMY_TOKEN])),
    ("fence_exempt_keys", _trust(fence_exempt_keys=[DUMMY_TOKEN])),
    ("pins.source_ref", _trust(pins={"source_ref": f"refs/heads/{DUMMY_TOKEN}"})),
    ("pins.identity", _trust(pins={"identity": f"{IDENTITY}{DUMMY_TOKEN}"})),
    ("pins.seed_identity", _trust(pins={"seed_identity": f"{SEED_IDENTITY}{DUMMY_TOKEN}"})),
)


@pytest.mark.parametrize(("field", "section"), _CREDENTIAL_SHAPED_ROUTING)
def test_no_routing_field_takes_a_credential_shaped_value(field, section):
    message = _refused(ValidationRoutingConfig, section)
    assert f"work.validation_routing.{field} holds a value shaped like a credential" in message
    assert DUMMY_TOKEN not in message
    through_root = _refused(
        config_contracts.BeadhiveConfig, {"work": {"validation_routing": section}}
    )
    assert DUMMY_TOKEN not in through_root


@pytest.mark.parametrize(("field", "entry"), _CREDENTIAL_SHAPED_TRUST)
def test_no_trust_field_takes_a_credential_shaped_value(field, entry):
    message = _refused(ValidationTrustConfig, entry)
    assert f"work.validation_trust.<name>.{field} holds a value shaped like a credential" in message
    assert DUMMY_TOKEN not in message
    through_root = _refused(
        config_contracts.BeadhiveConfig, {"work": {"validation_trust": {"gh-actions": entry}}}
    )
    assert DUMMY_TOKEN not in through_root


def test_a_credential_shaped_trust_entry_name_is_refused_without_echo():
    message = _refused(
        config_contracts.BeadhiveConfig, {"work": {"validation_trust": {DUMMY_TOKEN: _trust()}}}
    )
    assert "work.validation_trust.<name> (an entry name) holds a value shaped like" in message
    assert DUMMY_TOKEN not in message


DUMMY_GITLAB_TOKEN = "glpat-" + "Y" * 20


@pytest.mark.parametrize("bad_name", [DUMMY_TOKEN, DUMMY_GITLAB_TOKEN])
def test_validate_config_never_prints_a_credential_shaped_trust_name_in_a_schema_error(bad_name):
    # The entry body is invalid too (a bad enum, an unknown key, an old-home value), so pydantic
    # reports errors located *under* the name, in the global section and in a managed repo's.
    body = {"type": "gh-actions", "mode": "sometimes", "bogus": "~/.ws/x"}
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {"validation_trust": {bad_name: body}},
        "managed_repos": [
            {"repo": "example", "prefix": "ex", "work": {"validation_trust": {bad_name: body}}},
        ],
    }
    messages = [p["message"] for p in validate_config(cfg)]
    for where in ("work.validation_trust", "managed_repos.0.work.validation_trust"):
        assert any(f"`{where}.<name>.mode`" in m for m in messages), messages
        assert any(f"`{where}.<name>.bogus`" in m for m in messages), messages
    assert any("`work.validation_trust.<name>.bogus` points under" in m for m in messages)
    assert not any(bad_name in m for m in messages)


@pytest.mark.parametrize("bad_name", [DUMMY_TOKEN, "-" + DUMMY_TOKEN])
def test_a_credential_shaped_trust_entry_name_never_reaches_a_routing_finding(bad_name):
    # Mode accept with no digests, unrouted, in a loose hive: every path that could name the
    # entry (problems(), the unrouted note, the condition-13 note) would fire on a valid name.
    trust = {bad_name: _trust(mode="accept", accept_at=["submit"])}
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {"validation_routing": _routing(_gh(), _local()), "validation_trust": trust},
        "managed_repos": [
            {"repo": "example", "prefix": "ex", "work": {"validation": "loose"}},
        ],
    }
    findings = [p["message"] for p in validation_routing_problems(cfg)]
    findings += validation_routing_notes(cfg)
    assert not any(DUMMY_TOKEN in finding for finding in findings)
    assert findings == []  # the name is reported by schema validation only
    assert checks.check_scope(cfg["work"]).problems == ()
    assert not any(
        DUMMY_TOKEN in problem
        for problem in config_contracts.validation_trust_problems(
            {bad_name: ValidationTrustConfig.model_validate(trust[bad_name])}
        )
    )


@pytest.mark.parametrize(
    ("model", "data", "rule"),
    [
        (ValidationRoutingConfig, _routing(_gh(name="-secretish")), "backends[].name must match"),
        (
            ValidationRoutingConfig,
            _routing(_gh(repository="secretish")),
            "backends[].repository must be owner/name",
        ),
        (
            ValidationRoutingConfig,
            _routing(_gh(accepts={"keys": ["-secretish"]})),
            "accepts.keys has invalid name(s) at index [0]",
        ),
        (
            ValidationRoutingConfig,
            _routing(_gh(ref_prefix="refs/heads/secretish")),
            "backends[].ref_prefix must end with '/'",
        ),
        (
            ValidationRoutingConfig,
            _routing(_gh(workflow="/secretish.yml")),
            "backends[].workflow must be a repository-relative path",
        ),
        (ValidationRoutingConfig, _routing(_gh(timeout="secretish")), "not a duration"),
        (
            ValidationRoutingConfig,
            _routing({"name": "x", "type": "secretish"}),
            "backends[0].type must be one of",
        ),
        (
            ValidationTrustConfig,
            _trust(pins={"source_ref": "secretish"}),
            "pins.source_ref must be a full branch ref",
        ),
        (ValidationTrustConfig, _trust(max_age="secretish"), "max_age is not an ISO-8601"),
        (ValidationTrustConfig, _trust(accept_at=["secretish"]), "refused at index [0]"),
        (
            config_contracts.BeadhiveConfig,
            {"work": {"validation_trust": {"-secretish": _trust()}}},
            "entry names must be",
        ),
    ],
)
def test_refusals_name_the_field_and_rule_never_the_value(model, data, rule):
    message = _refused(model, data)
    assert rule in message
    assert "secretish" not in message


def test_routing_refuses_a_missing_repository_and_a_bad_one():
    entry = _gh()
    del entry["repository"]
    assert "repository" in _refused(ValidationRoutingConfig, _routing(entry))
    assert "repository must be owner/name" in _refused(
        ValidationRoutingConfig, _routing(_gh(repository="example"))
    )


@pytest.mark.parametrize("timeout", ["0m", "10", "1d", -5, 0, True])
def test_routing_refuses_a_bad_timeout(timeout):
    assert "duration" in _refused(ValidationRoutingConfig, _routing(_gh(timeout=timeout)))


def test_routing_timeout_forms():
    assert GhActionsRoutingBackend.model_validate(_gh(timeout=90)).timeout_seconds == 90
    assert GhActionsRoutingBackend.model_validate(_gh(timeout="2h")).timeout_seconds == 7200


@pytest.mark.parametrize(
    ("field", "value"),
    [("max_parallel", 21), ("max_parallel", 0), ("shards", {"stateful": 33})],
)
def test_routing_refuses_out_of_bounds_remote_fields(field, value):
    assert field in _refused(ValidationRoutingConfig, _routing(_gh(**{field: value})))


def test_routing_refuses_a_relative_fnox_config():
    message = _refused(ValidationRoutingConfig, {"fnox_config": "fnox.toml"})
    assert "work.validation_routing.fnox_config must be an absolute path" in message


def test_routing_refuses_a_workflow_outside_the_repository():
    message = _refused(ValidationRoutingConfig, _routing(_gh(workflow="../validate.yml")))
    assert "backends[].workflow must be a repository-relative path" in message


# ---- routing ADR D3: problems() on the effective section --------------------------------------


def test_problems_refuses_enabled_with_no_enabled_backend():
    section = ValidationRoutingConfig.model_validate(_routing(_local(enabled=False)))
    assert section.problems() == [
        "work.validation_routing.enabled is true but no backend entry is enabled"
    ]
    assert ValidationRoutingConfig.model_validate({"enabled": True}).problems() == [
        "work.validation_routing.enabled is true but no backend entry is enabled"
    ]


def test_problems_refuses_validation_remote_also_enabled():
    section = ValidationRoutingConfig.model_validate(_routing(_local()))
    (problem,) = section.problems(validation_remote_enabled=True)
    assert "work.validation_routing and work.validation_remote are both enabled" in problem
    work = {
        "validation_remote": {"enabled": True, "repository": "example/example", "keys": ["a"]},
        "validation_routing": _routing(_local()),
    }
    assert "both enabled" in _findings(work).problems[0]


def test_problems_refuses_shards_outside_accepts_keys():
    section = ValidationRoutingConfig.model_validate(
        _routing(_gh(accepts={"keys": ["docs"]}, shards={"stateful": 4}), _local())
    )
    (problem,) = section.problems()
    assert "entry 'gh-actions': shards names key(s) not in accepts.keys: ['stateful']" in problem


def test_problems_refuses_gh_actions_max_parallel_above_twenty_per_owner():
    b = _gh("b", max_parallel=9, ref_prefix="refs/heads/bh/validate/b/")
    section = ValidationRoutingConfig.model_validate(
        _routing(_gh("a", max_parallel=12), b, _local())
    )
    (problem,) = section.problems()
    assert "owner 'example' sum max_parallel to 21" in problem and "account-wide 20" in problem
    other_owner = _gh("b", max_parallel=9, repository="other/example")
    section = ValidationRoutingConfig.model_validate(
        _routing(_gh("a", max_parallel=12), other_owner, _local())
    )
    assert section.problems() == []
    disabled = _gh("b", max_parallel=9, enabled=False)
    section = ValidationRoutingConfig.model_validate(
        _routing(_gh("a", max_parallel=12), disabled, _local())
    )
    assert section.problems() == []


@pytest.mark.parametrize(
    ("second", "shared"),
    [
        ({}, "refs/heads/bh/validate/"),  # both at the default prefix
        ({"ref_prefix": "refs/heads/bh/validate/shadow/"}, "refs/heads/bh/validate/shadow/"),
        ({"ref_prefix": "refs/heads/bh/validate/b/"}, None),
        ({"ref_base": "refs/heads/b/validate/"}, None),  # another base: other refs
        ({"repository": "example/other"}, None),  # another repository: other refs
        ({"enabled": False}, None),  # a disabled entry pushes nothing
    ],
)
def test_problems_refuses_two_entries_that_would_push_the_same_validate_refs(second, shared):
    """bh-gbbdbz: gate refs live under ``ref_prefix`` and shadow refs under
    ``<ref_prefix>shadow/``; two enabled entries on one repository may share neither."""
    section = ValidationRoutingConfig.model_validate(
        _routing(_gh("a", max_parallel=5), _gh("b", max_parallel=5, **second), _local())
    )
    found = section.problems()
    if shared is None:
        assert found == []
        return
    (problem,) = found
    assert f"entries 'a' and 'b' both push validate refs under {shared}" in problem
    assert "give each its own ref_prefix" in problem


def test_problems_refuses_a_token_ref_with_no_fnox_config():
    section = ValidationRoutingConfig.model_validate(
        _routing(_gh(token_ref="fnox:github/VALIDATE_TOKEN"), _local())
    )
    (problem,) = section.problems()
    assert "token_ref is set but this host has no work.validation_routing.fnox_config" in problem
    assert "VALIDATE_TOKEN" not in problem


def test_problems_refuses_accepts_keys_outside_the_hive_catalog():
    section = ValidationRoutingConfig.model_validate(
        _routing(_gh(accepts={"keys": ["docs", "nope"]}), _local())
    )
    (problem,) = section.problems(catalog=["docs", "unit"])
    assert "accepts.keys names key(s) not in this hive's attest catalog: ['nope']" in problem
    assert section.problems() == []  # no catalog, no catalog check


def test_problems_is_empty_when_routing_is_off():
    section = ValidationRoutingConfig.model_validate(
        {"backends": [_gh(token_ref="fnox:github/VALIDATE_TOKEN")]}
    )
    assert section.problems(validation_remote_enabled=True) == []


# ---- D1: layering, and the fleet/host partition ----------------------------------------------


def test_hive_routing_merges_field_by_field_and_backends_replace_whole():
    global_work = {"validation_routing": {"backends": [_gh(), _local()], "retry_unknown": 2}}
    hive_work = {"validation_routing": {"enabled": True, "backends": [_local("only")]}}
    effective = checks.effective_routing(global_work, hive_work)
    assert effective.enabled is True and effective.retry_unknown == 2
    assert [entry.name for entry in effective.backends] == ["only"]
    inherited = checks.effective_routing(global_work, {"validation_routing": {"enabled": True}})
    assert [entry.name for entry in inherited.backends] == ["gh-actions", "factory-local-any"]


def test_a_host_off_switch_wins_over_a_hive_that_turns_routing_on():
    global_work = {"validation_routing": {"enabled": False, "backends": [_gh(), _local()]}}
    hive_work = {"validation_routing": {"enabled": True}}
    host_off = {"validation_routing": {"enabled": False}}
    assert checks.effective_routing(global_work, hive_work).enabled is True
    assert checks.effective_routing(global_work, hive_work, host_work=host_off).enabled is False
    on_globally = {"validation_routing": {"enabled": True, "backends": [_local()]}}
    assert checks.effective_routing(on_globally, None, host_work=host_off).enabled is False
    # One way only: a host `enabled: true` never turns routing on.
    host_on = {"validation_routing": {"enabled": True}}
    assert checks.effective_routing(global_work, None, host_work=host_on).enabled is False


def test_config_validate_reads_the_host_off_switch_in_every_hive():
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {"validation_routing": {"backends": [_gh(enabled=False)]}},
        "managed_repos": [
            {"repo": "example", "prefix": "ex", "work": {"validation_routing": {"enabled": True}}}
        ],
    }
    (problem,) = validation_routing_problems(cfg)  # the hive turned routing on: it is checked
    assert problem["message"].startswith("`managed_repos[0] (ex)`:")
    assert "enabled is true but no backend entry is enabled" in problem["message"]
    host = {"work": {"validation_routing": {"enabled": False}}}
    assert validation_routing_problems(cfg, host=host) == []
    assert validation_routing_notes(cfg, host=host) == []


def test_a_host_may_only_turn_routing_off_and_set_its_fnox_config():
    assert host_override_value_allowed("work.validation_routing.enabled", False)
    assert not host_override_value_allowed("work.validation_routing.enabled", True)
    assert partition_of("work.validation_routing.fnox_config") == "host"
    assert partition_of("work.validation_routing.backends") == "fleet"
    assert (
        config_store.fleet_override_violations(
            {"work": {"validation_routing": {"enabled": False, "fnox_config": "/etc/fnox.toml"}}}
        )
        == []
    )
    assert config_store.fleet_override_violations(
        {"work": {"validation_routing": {"enabled": True, "retry_unknown": 0}}}
    ) == ["work.validation_routing.enabled", "work.validation_routing.retry_unknown"]
    assert config_store.fleet_override_violations(
        {"work": {"validation_routing": {"backends": [_local()]}}}
    ) == ["work.validation_routing.backends"]


def test_the_reader_guard_knows_both_new_fleet_keys():
    assert KEY_MIN_READER["work.validation_routing"] == "0.49.0"
    assert KEY_MIN_READER["work.validation_trust"] == "0.49.0"


def test_the_reader_guard_floors_the_new_ref_base_keys_above_their_sections():
    """bh-am7yv4: a v0.49.0 reader forbids ``ref_base`` (extra keys are refused), so publishing
    it needs the next release on every reader, on the lane and inside a routing entry."""
    from beadhive.fleet_reader_guard import minimum_for

    assert minimum_for("work.validation_remote.ref_base") == "0.50.0"
    assert minimum_for("work.validation_routing.backends[].ref_base") == "0.50.0"
    assert minimum_for("work.validation_remote.ref_prefix") == "0.48.0"


def test_trust_problems_surface_through_config_validate_at_the_global_scope():
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {"validation_trust": {"gh-actions": _trust(mode="accept")}},
        "managed_repos": [{"repo": "example", "prefix": "ex"}],
    }
    (problem,) = validation_routing_problems(cfg)  # reported once, not once per hive
    assert problem["message"].startswith("`work`: work.validation_trust.gh-actions.validator")


def test_the_catalog_check_uses_each_hives_attest_keys():
    cfg = {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {"validation_routing": _routing(_gh(accepts={"keys": ["docs"]}), _local())},
        "managed_repos": [
            {
                "repo": "example",
                "prefix": "ex",
                "work": {"attest": {"keys": [{"name": "unit", "cmd": "just attest-unit"}]}},
            }
        ],
    }
    (problem,) = validation_routing_problems(cfg)
    assert problem["message"].startswith("`managed_repos[0] (ex)`:")
    assert "not in this hive's attest catalog: ['docs']" in problem["message"]


# ---- runner_labels against the workflow's pinned runs-on --------------------------------------


def test_runner_labels_are_checked_against_the_workflows_runs_on():
    workflow = """
name: validate
on: push
jobs:
  key:
    runs-on: ubuntu-24.04
  collect:
    runs-on: [ubuntu-24.04, "${{ matrix.os }}"]
"""
    pinned = checks.runner_labels(workflow)
    assert pinned == {"ubuntu-24.04"}
    entry = GhActionsRoutingBackend.model_validate(_gh(runner_labels=["ubuntu-latest"]))
    (problem,) = entry.runner_label_problems(sorted(pinned))
    assert "runner label 'ubuntu-latest' is not a runs-on label" in problem
    assert GhActionsRoutingBackend.model_validate(_gh()).runner_label_problems([]) == []


@pytest.mark.parametrize("name", ["container:docker", "bwrap:x", "has space", "-lead", ""])
def test_fence_mechanism_refuses_names_that_break_the_name_rule(name):
    message = _refused(ValidationTrustConfig, _trust(fence_mechanisms=[name]))
    assert "mechanism name rule" in message
    assert "container-<runtime>" in message


@pytest.mark.parametrize("name", ["bwrap", "container-docker", "sysctl", "apparmor"])
def test_fence_mechanism_accepts_names_that_keep_the_name_rule(name):
    entry = ValidationTrustConfig.model_validate(_trust(fence_mechanisms=[name]))
    assert entry.fence_mechanisms == [name]


def test_fence_mechanism_rule_is_the_port_name_rule():
    from beadhive.modules.work.domain import remote_validation

    assert config_contracts._MECHANISM_NAME_RE.pattern == remote_validation.NAME_PATTERN


def test_accept_at_finish_without_submit_names_submit():
    (message,) = _problems(accept_at=["finish"])
    assert "finish without submit" in message
    assert _problems(accept_at=["submit", "finish"]) == []


@pytest.mark.parametrize("seconds,ok", [(1, True), (900, True), (901, False), (0, False)])
def test_merge_wait_seconds_is_bounded(seconds, ok):
    if ok:
        assert (
            ValidationTrustConfig.model_validate(
                _trust(merge_wait_seconds=seconds)
            ).merge_wait_seconds
            == seconds
        )
    else:
        assert "merge_wait_seconds" in _refused(
            ValidationTrustConfig, _trust(merge_wait_seconds=seconds)
        )


def test_predispatch_needs_finish_in_accept_at():
    assert ValidationTrustConfig.model_validate(_trust()).predispatch is False
    (message,) = _problems(predispatch=True, accept_at=["submit"])
    assert "predispatch needs finish" in message
    assert _problems(predispatch=True, accept_at=["submit", "finish"]) == []
