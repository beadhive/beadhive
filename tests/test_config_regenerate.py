"""``work.conflict.regenerate``: the regenerate tier's entries (bh-fyfgpg).

Generated-artifacts ADR, Amendment 1: A1.3 (the entry's fields and load-time refusals) and A1.7
(per hive only, like ``work.validation_bypass``: a global value is ignored and ``bh config
validate`` warns). The tier that runs the entries is bh-eceyr0; the reader floor is in
``tests/test_fleet_reader_guard.py``. Pure model validation: no checkout, clock or subprocess.
"""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from beadhive.config_consumer_ports import work_settings as config
from beadhive.config_validate import validate_config
from beadhive.modules.config.contracts import (
    SCHEMA_VERSION,
    BeadhiveConfig,
    ConflictConfig,
    RegenerateEntry,
)

GENERATOR = {
    "name": "contract-release",
    "kind": "generator",
    "paths": ["src/beadhive/schemas/contracts/v2.0.0/**"],
    "run": ["uv", "run", "--frozen", "python", "scripts/generate_contract_release.py", "--write"],
    "check": ["uv", "run", "--frozen", "python", "scripts/generate_contract_release.py", "--check"],
    "pythonpath": ["src"],
}
RESOLVER = {
    "name": "ledger",
    "kind": "resolver",
    "paths": ["docs/design/*-ledger.json"],
    "run": ["merge-ledger", "{base}", "{ours}", "{theirs}", "--path={path}"],
    "check": ["merge-ledger", "--check"],
}


@pytest.fixture(autouse=True)
def _no_ambient_settings(monkeypatch):
    # BeadhiveConfig is a pydantic-settings class (env_prefix BH_): keep the host env out of it.
    import os

    for name in [name for name in os.environ if name.startswith("BH_")]:
        monkeypatch.delenv(name)


def _entry(**changes) -> dict:
    return {**copy.deepcopy(GENERATOR), **changes}


def _hive(regenerate) -> dict:
    return {
        "provider": "github",
        "org": "acme",
        "repo": "widget",
        "prefix": "wid",
        "work": {"conflict": {"regenerate": regenerate}},
    }


# ---- the model (A1.3) ----------------------------------------------------------------------


def test_default_is_empty_and_union_globs_is_unchanged():
    assert ConflictConfig().regenerate == []
    assert BeadhiveConfig.model_validate({}).work.conflict.regenerate == []
    assert ConflictConfig(union_globs=["CHANGELOG*"]).union_globs == ["CHANGELOG*"]


def test_a_generator_and_a_resolver_load_with_their_defaults():
    parsed = ConflictConfig.model_validate({"regenerate": [GENERATOR, RESOLVER]}).regenerate
    generator, resolver = parsed
    assert (generator.name, generator.kind, generator.timeout) == (
        "contract-release",
        "generator",
        300,
    )
    assert generator.pythonpath == ["src"]
    assert resolver.kind == "resolver" and resolver.pythonpath == []
    assert resolver.run[1:4] == ["{base}", "{ours}", "{theirs}"]


@pytest.mark.parametrize("timeout", [1, 1800])
def test_timeout_bounds_are_inclusive(timeout):
    assert RegenerateEntry.model_validate(_entry(timeout=timeout)).timeout == timeout


@pytest.mark.parametrize(
    ("changes", "needle"),
    [
        ({"name": "Contract_Release"}, "name must match"),
        ({"name": ""}, "name must match"),
        ({"kind": "merger"}, "kind"),
        ({"paths": []}, "paths must not be empty"),
        ({"paths": ["*"]}, "whole tree"),
        ({"paths": ["**"]}, "whole tree"),
        ({"paths": ["**/*"]}, "whole tree"),
        ({"paths": ["/etc/passwd"]}, "repo-relative"),
        ({"paths": ["docs/../src/**"]}, "'..'"),
        ({"paths": [" "]}, "blank"),
        ({"run": "uv run python gen.py --write"}, "run"),  # a shell string, not an argv list
        ({"run": []}, "non-empty argv"),
        ({"check": [""]}, "non-empty argv"),
        ({"timeout": 0}, "timeout"),
        ({"timeout": 1801}, "timeout"),
        ({"pythonpath": ["/opt/src"]}, "repo-relative"),
        ({"pythonpath": ["../other/src"]}, "'..'"),
        ({"run": ["gen", "{ours}"]}, "only a resolver's run"),
        ({"check": ["gen", "--check", "{path}"]}, "only a resolver's run"),
        ({"shell": True}, "shell"),  # extra="forbid", like every section
    ],
)
def test_an_invalid_entry_is_refused_at_load(changes, needle):
    with pytest.raises(ValidationError) as exc:
        RegenerateEntry.model_validate(_entry(**changes))
    assert needle in str(exc.value)


@pytest.mark.parametrize("field", ["name", "kind", "paths", "run", "check"])
def test_required_fields(field):
    entry = _entry()
    del entry[field]
    with pytest.raises(ValidationError, match=field):
        RegenerateEntry.model_validate(entry)


def test_a_resolver_check_may_not_use_placeholders():
    with pytest.raises(ValidationError, match="its check uses"):
        RegenerateEntry.model_validate({**RESOLVER, "check": ["merge-ledger", "{ours}"]})


def test_names_are_unique_but_globs_may_overlap():
    with pytest.raises(ValidationError, match="unique"):
        ConflictConfig.model_validate({"regenerate": [GENERATOR, _entry(paths=["x/**"])]})
    overlapping = _entry(name="other", paths=list(GENERATOR["paths"]))
    assert (
        len(ConflictConfig.model_validate({"regenerate": [GENERATOR, overlapping]}).regenerate) == 2
    )


# ---- per hive only (A1.7) ------------------------------------------------------------------


def test_the_resolver_reads_only_the_hive_entry():
    entries = config.regenerate_entries({}, _hive([GENERATOR]))
    assert [type(e) for e in entries] == [RegenerateEntry]
    assert entries[0].name == "contract-release"


def test_a_global_value_is_ignored():
    global_cfg = {"work": {"conflict": {"regenerate": [GENERATOR]}}}
    assert config.regenerate_entries(global_cfg, None) == []
    assert config.regenerate_entries(global_cfg, {}) == []
    assert config.regenerate_entries(global_cfg, {"work": {"conflict": {}}}) == []
    hive = config.regenerate_entries(global_cfg, _hive([RESOLVER]))
    assert [e.name for e in hive] == ["ledger"]


@pytest.mark.parametrize(
    "entry",
    [None, {}, {"work": None}, {"work": {"conflict": None}}, _hive(None), _hive([])],
)
def test_absent_is_empty(entry):
    assert config.regenerate_entries({}, entry) == []


def test_an_invalid_hand_edited_list_degrades_to_empty():
    assert config.regenerate_entries({}, _hive([_entry(paths=["**"])])) == []
    assert config.regenerate_entries({}, _hive([GENERATOR, GENERATOR])) == []
    assert config.regenerate_entries({}, _hive("not-a-list")) == []


def test_validate_warns_about_a_global_value_and_accepts_a_hive_value():
    hive_only = {"schema_version": SCHEMA_VERSION, "managed_repos": [_hive([GENERATOR])]}
    assert validate_config(hive_only) == []

    global_value = {
        "schema_version": SCHEMA_VERSION,
        "work": {"conflict": {"regenerate": [GENERATOR]}},
    }
    problems = validate_config(global_value)
    assert [p["level"] for p in problems] == ["warning"]
    assert "per-hive only" in problems[0]["message"]
    assert "hives.<id>.work.conflict.regenerate" in problems[0]["message"]

    unset = {"schema_version": SCHEMA_VERSION, "work": {"conflict": {"union_globs": ["*.jsonl"]}}}
    assert validate_config(unset) == []


@pytest.mark.parametrize(
    "work",
    [
        pytest.param({"conflict": {"regenerate": []}}, id="explicit-empty"),
        pytest.param({"conflict": {}}, id="absent"),
        pytest.param(None, id="no-work-section"),
    ],
)
def test_an_empty_or_absent_global_value_validates_clean(work):
    cfg = {"schema_version": SCHEMA_VERSION}
    if work is not None:
        cfg["work"] = work
    assert validate_config(cfg) == []


def test_a_default_model_dump_validates_clean():
    # model_dump() always carries the default ``regenerate: []``; that is not a global value.
    dump = BeadhiveConfig.model_validate({"schema_version": SCHEMA_VERSION}).model_dump()
    assert dump["work"]["conflict"]["regenerate"] == []
    assert validate_config(dump) == []


def test_validate_reports_an_invalid_hive_entry_as_an_error():
    bad = {"schema_version": SCHEMA_VERSION, "managed_repos": [_hive([_entry(paths=["*"])])]}
    problems = validate_config(bad)
    assert [p["level"] for p in problems] == ["error"]
    assert "managed_repos" in problems[0]["message"] and "whole tree" in problems[0]["message"]
