"""validate_config() (config_validate.py) — the schema validator over a loaded config dict.

Covers the three acceptance cases for bh-5cgm.2 (renamed ws-era key → actionable message
naming the new key; wrong-type value → error; clean current config → no problems) plus the
schema_version staleness + old-home-path warnings and the ws→bh rename table.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ruamel.yaml import YAML

from beadhive import config
from beadhive.config_schema import SCHEMA_VERSION
from beadhive.config_validate import (
    RENAMED_KEYS,
    renamed_key_table,
    validate_config,
)


def _load_example() -> dict:
    y = YAML()
    return dict(y.load(Path(config.template("config.example.yaml")).read_text()))


def _errors(problems) -> list[dict]:
    return [p for p in problems if p["level"] == "error"]


def _messages(problems) -> str:
    return "\n".join(p["message"] for p in problems)


# ---- clean current config ----------------------------------------------------


@pytest.mark.reads_repo(paths=["src/beadhive/templates/config.example.yaml"])
def test_clean_current_config_yields_no_problems():
    assert validate_config(_load_example()) == []


# ---- renamed ws-era keys -----------------------------------------------------


def test_renamed_keys_report_actionable_message_naming_the_new_key():
    stale = {
        "schema_version": SCHEMA_VERSION,
        "otel": {"rig": "my-hive"},
        "git_workspace": {"rig_match": "prefix"},
    }
    problems = validate_config(stale)
    msg = _messages(problems)
    # each renamed key is called out with its current name
    assert "otel.rig" in msg and "otel.hive" in msg
    assert "git_workspace.rig_match" in msg and "git_workspace.hive_match" in msg
    # a renamed key is an actionable error, not opaque pydantic "extra_forbidden"
    assert "extra_forbidden" not in msg
    assert _errors(problems), "renamed keys must gate (error-level)"


def test_renamed_key_map_matches_authoritative_rig_to_hive_renames():
    assert RENAMED_KEYS == {
        "otel.rig": "otel.hive",
        "git_workspace.rig_match": "git_workspace.hive_match",
    }


# ---- wrong-type value --------------------------------------------------------


def test_wrong_type_value_yields_error():
    # a non-boolean string for a bool field (pydantic coerces boolish "yes"/"no" but rejects
    # a genuine non-bool like "maybe" — see bh-5cgm.2 notes on lax settings coercion).
    problems = validate_config(
        {"schema_version": SCHEMA_VERSION, "worktrees": {"ephemeral": "maybe"}}
    )
    errs = _errors(problems)
    assert errs, "a wrong-type value must produce an error"
    assert any("worktrees.ephemeral" in e["message"] for e in errs)


def test_unknown_key_is_an_error():
    problems = validate_config({"schema_version": SCHEMA_VERSION, "totally_bogus": 1})
    assert any("totally_bogus" in e["message"] for e in _errors(problems))


def test_unknown_key_close_to_a_real_key_gets_a_did_you_mean():
    # A typo of a known key (`providers`) is still an error, but now carries a did-you-mean
    # suggestion routed through config_schema.suggest_key — the same helper `.4` wired into
    # config.py's get/set/unset error paths.
    problems = validate_config({"schema_version": SCHEMA_VERSION, "providrs": ["github"]})
    errs = _errors(problems)
    assert any("providrs" in e["message"] for e in errs)
    assert any("did you mean `providers`" in e["message"] for e in errs)


def test_hopelessly_wrong_unknown_key_gets_no_suggestion():
    # A key with no close match stays a bare unknown-key error — no false-positive suggestion.
    problems = validate_config({"schema_version": SCHEMA_VERSION, "totally_bogus": 1})
    assert not any("did you mean" in e["message"] for e in _errors(problems))


# ---- managed_repos.kind -------------------------------------------------------


def test_managed_repos_external_kind_is_valid():
    # regression for bh-uxam.1 review bounce: ManagedRepoEntry.kind's Literal must include
    # "external" (added for fork/dual-remote onboarding) or `bh config validate` rejects any
    # config with an external-hive managed_repos entry, even though onboarding itself succeeds.
    problems = validate_config(
        {
            "schema_version": SCHEMA_VERSION,
            "managed_repos": [
                {
                    "provider": "github",
                    "org": "acme",
                    "repo": "widgets",
                    "prefix": "wg",
                    "kind": "external",
                }
            ],
        }
    )
    assert _errors(problems) == []


# ---- schema_version staleness ------------------------------------------------


def test_missing_schema_version_is_an_error():
    # a fresh `bh config init` always stamps schema_version; its absence gates (ws-era config).
    problems = validate_config({"providers": ["github"]})
    assert any("schema_version" in e["message"] for e in _errors(problems))


def test_older_schema_version_is_an_error():
    problems = validate_config({"schema_version": SCHEMA_VERSION - 1})
    assert any("older" in e["message"] for e in _errors(problems))


def test_newer_schema_version_is_an_error():
    problems = validate_config({"schema_version": SCHEMA_VERSION + 1})
    assert any("newer" in e["message"] for e in _errors(problems))


# ---- old-home path values ----------------------------------------------------


def test_old_ws_home_path_value_warns():
    problems = validate_config(
        {"schema_version": SCHEMA_VERSION, "worktrees": {"path": "~/.ws/wt"}}
    )
    assert any(
        p["level"] == "warning"
        and "worktrees.path" in p["message"]
        and "~/.beadhive" in p["message"]
        for p in problems
    )


def test_disabled_attest_key_is_a_visible_non_gating_deviation():
    problems = validate_config(
        {
            "schema_version": SCHEMA_VERSION,
            "work": {
                "attest": {
                    "keys": [
                        {
                            "name": "stateful",
                            "cmd": "just stateful",
                            "enabled": False,
                            "disabled_reason": "host capacity incident bh-example",
                        }
                    ]
                }
            },
        }
    )

    assert _errors(problems) == []
    assert any(
        p["level"] == "warning"
        and "stateful" in p["message"]
        and "DISABLED" in p["message"]
        and "host capacity incident" in p["message"]
        for p in problems
    )


def test_expired_attest_disable_reports_fail_closed_reenablement():
    problems = validate_config(
        {
            "schema_version": SCHEMA_VERSION,
            "work": {
                "attest": {
                    "keys": [
                        {
                            "name": "stateful",
                            "cmd": "just stateful",
                            "enabled": False,
                            "disabled_reason": "past maintenance",
                            "disabled_until": "2000-01-01T00:00:00Z",
                        }
                    ]
                }
            },
        }
    )

    assert _errors(problems) == []
    assert any(
        "expired disable" in p["message"] and "fail-closed" in p["message"] for p in problems
    )


def test_invalid_attest_on_unresolved_is_reported():
    problems = validate_config(
        {
            "schema_version": SCHEMA_VERSION,
            "work": {"attest": {"impact": {"on_unresolved": "silently-ignore"}}},
        }
    )

    assert any(
        p["level"] == "error"
        and "work.attest.impact.on_unresolved" in p["message"]
        and "fallback" in p["message"]
        and "strict" in p["message"]
        for p in problems
    )


# ---- rename table ------------------------------------------------------------


def test_renamed_key_table_lists_every_rename():
    table = "\n".join(renamed_key_table())
    for token in (
        "otel.rig",
        "otel.hive",
        "rig_match",
        "hive_match",
        "~/.ws",
        "~/.beadhive",
        "WS_*",
        "BH_*",
    ):
        assert token in table


# ---- work.gate profiles (bh-3d3jb, attest-keys ADR 3.2/3.8) -------------------------------

_KEYS = [{"name": "docs", "cmd": "just docs"}, {"name": "unit", "cmd": "just unit"}]


def _gate_problems(gate, keys=_KEYS, hive_work=None):
    cfg = {"schema_version": SCHEMA_VERSION, "work": {"gate": gate, "attest": {"keys": keys}}}
    if hive_work is not None:
        cfg["managed_repos"] = [
            {"provider": "github", "org": "o", "repo": "r", "prefix": "rr", "work": hive_work}
        ]
    return _messages(_errors(validate_config(cfg)))


def test_gate_defaults_are_legacy_and_empty():
    from beadhive.modules.config.contracts import GateConfig

    gate = GateConfig()
    assert gate.model == "legacy" and gate.profiles == {} and gate.subsets == {}


def test_valid_gate_profiles_are_accepted():
    gate = {
        "model": "keys",
        "profiles": {"check": "fast", "default": "all", "review": ["unit"], "push-main": "all"},
        "subsets": {"fast": ["docs"]},
    }
    assert _gate_problems(gate) == ""


def test_unknown_gate_phase_is_rejected():
    assert "unknown gate phase" in _gate_problems({"profiles": {"lint": "all"}})


def test_unknown_gate_model_is_rejected():
    assert "work.gate.model" in _gate_problems({"model": "fast"})


def test_unknown_subset_is_rejected():
    assert "unknown subset 'fast'" in _gate_problems({"profiles": {"check": "fast"}})


def test_unknown_key_names_are_rejected_in_profiles_and_subsets():
    assert "unknown key name(s) ['ghost']" in _gate_problems({"profiles": {"check": ["ghost"]}})
    assert "work.gate.subsets.fast: unknown key name(s) ['ghost']" in _gate_problems(
        {"subsets": {"fast": ["docs", "ghost"]}}
    )


def test_every_phase_accepts_valid_named_and_explicit_profiles():
    from beadhive.modules.config.contracts import GATE_PHASES

    for phase in GATE_PHASES:
        for value in ("fast", ["docs"]):
            problems = _gate_problems({"profiles": {phase: value}, "subsets": {"fast": ["docs"]}})
            assert problems == "", (phase, value, problems)


def test_hive_profile_may_reference_a_global_subset_and_its_own_catalog():
    hive_work = {
        "gate": {"profiles": {"check": "fast"}},
        "attest": {"keys": [{"name": "lint", "cmd": "just lint"}]},
    }
    problems = _gate_problems({"subsets": {"fast": ["lint"]}}, keys=[], hive_work=hive_work)
    assert problems == ""


def test_hive_subset_naming_a_key_outside_its_catalog_is_rejected():
    hive_work = {"gate": {"subsets": {"fast": ["ghost"]}}}
    problems = _gate_problems({}, hive_work=hive_work)
    assert "hive rr: work.gate.subsets.fast: unknown key name(s) ['ghost']" in problems
