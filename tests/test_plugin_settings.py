"""Settings of a third-party runtime plugin, host-wide and per hive (bh-ztn8n).

The fake plugins below are real installed distributions (a ``dist-info`` on ``sys.path``), so
discovery goes through ``importlib.metadata`` exactly as it does for a pip-installed package.
Every refusal is checked against ``MARKER``, a distinctive value that must appear nowhere:
not in output, logs or any exception chain.

The fake plugin's id is ``toycity`` (``PLUGIN_ID``), one no real package declares. A gate can run
these tests with every workspace package installed, including optional plugins such as
``beadhive-gascity`` (id ``gascity``); a fake sharing a real id then meets the product's
duplicate-declaration refusal instead of the behaviour under test (bh-ckxwpy). The autouse guard
below fails with one clear message if an installed package ever declares this id.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import logging
import subprocess
import sys
import traceback
from importlib.metadata import EntryPoint
from itertools import count
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import config, config_validate, hq, hq_fleet_config, hq_sql_config, runtime
from beadhive.cli import app
from beadhive.hq_document_validation import (
    DocumentValidationError,
    check_publication_plugin_settings,
    validate_document,
    validate_documents,
    with_fleet_json,
)
from beadhive.kernel.plugins import builtin_manifest_documents
from beadhive.modules.config import contracts
from beadhive.modules.config.application import plugin_settings
from beadhive.modules.config.domain import runtime_names
from beadhive.modules.config.domain.ports import FleetConfigDocument
from beadhive.runtime import PluginSettingsError
from beadhive.work_dispatch import LoopRuntimeError, loop_runtime

MARKER = "zq81MARKERf3a"
PLUGIN_ID = "toycity"

SCHEMA = {
    "type": "object",
    "properties": {
        "city_path": {"type": "string", "pattern": "^/"},
        "provider": {"enum": ["tmux", "subprocess"]},
        "limits": {
            "type": "object",
            "properties": {"sessions": {"type": "integer", "minimum": 1}},
            "additionalProperties": False,
        },
        "env": {"type": "object", "additionalProperties": {"type": "string"}},
        "tags": {"type": "array", "items": {"type": "string"}},
        "enabled": {"type": "boolean"},
    },
    "additionalProperties": False,
}

_MODULES = count()
runner = CliRunner()


@pytest.fixture(autouse=True)
def _fake_id_is_declared_by_no_installed_package():
    """These tests own ``PLUGIN_ID``: no installed distribution may declare it in either group."""
    for group in (plugin_settings.ENTRY_POINT_GROUP, runtime_names.ENTRY_POINT_GROUP):
        clash = sorted(
            ep.value for ep in importlib.metadata.entry_points(group=group) if ep.name == PLUGIN_ID
        )
        assert not clash, (
            f"an installed package declares {group} {PLUGIN_ID!r} ({clash}); "
            "pick another fake id for these tests"
        )


@pytest.fixture
def install(tmp_path, monkeypatch):
    """Install a distribution declaring ``plugin_id``'s settings check as ``module:CHECK``."""

    def _install(source: str, *, plugin_id: str = PLUGIN_ID, attribute: str = "CHECK") -> str:
        number = next(_MODULES)
        module = f"fake_settings_{number}_{tmp_path.name}".replace("-", "_")
        root = tmp_path / f"dist{number}"
        info = root / f"{module}-1.0.dist-info"
        info.mkdir(parents=True)
        (root / f"{module}.py").write_text(source)
        (info / "METADATA").write_text(f"Name: {module}\nVersion: 1.0\n")
        (info / "entry_points.txt").write_text(
            f"[beadhive.plugin_settings]\n{plugin_id} = {module}:{attribute}\n"
        )
        monkeypatch.syspath_prepend(str(root))
        importlib.invalidate_caches()
        return module

    yield _install
    for name in [n for n in sys.modules if n.startswith("fake_settings_")]:
        del sys.modules[name]


@pytest.fixture
def toycity(install):
    return install(f"CHECK = {SCHEMA!r}\n")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throwaway BH_HOME; returns ``write(host=..., fleet=...)``."""
    root = tmp_path / "bh-home"
    (root / "hq").mkdir(parents=True)
    monkeypatch.setenv("BH_HOME", str(root))
    for name in ("BH_CONFIG", "BH_HQ"):
        monkeypatch.delenv(name, raising=False)

    def _write(host: str = "schema_version: 1\n", fleet: str | None = None) -> Path:
        (root / "config.yaml").write_text(host)
        if fleet is not None:
            (root / "hq" / "fleet.yaml").write_text(fleet)
        return root

    return _write


def _hive(**plugins):
    entry = {"provider": "github", "org": "acme", "repo": "tool", "prefix": "tl"}
    if plugins:
        entry["plugins"] = plugins
    return entry


def _fleet(host=None, hive=None, **extra) -> str:
    document = {"schema_version": 1, "managed_repos": [_hive()], **extra}
    if host is not None:
        document["plugins"] = {"toycity": host}
    if hive is not None:
        document["managed_repos"] = [_hive(toycity=hive)]
    return json.dumps(document)  # JSON is YAML


def _documents(fleet: str):
    return (FleetConfigDocument("fleet.yaml", fleet),)


def _assert_value_free(*texts) -> None:
    for text in texts:
        assert MARKER not in str(text)


def _assert_chain_free(error: BaseException) -> None:
    _assert_value_free(error, repr(error), "".join(traceback.format_exception(error)))
    seen = [error]
    while seen:
        current = seen.pop()
        _assert_value_free(current, repr(current), current.args)
        seen.extend(e for e in (current.__cause__, current.__context__) if e is not None)


# ---- the documented public call --------------------------------------------------


def test_host_settings_and_the_hive_value_wins() -> None:
    cfg = {
        "plugins": {
            "toycity": {"city_path": "/srv/city", "limits": {"sessions": 2}, "tags": ["a", "b"]}
        }
    }
    entry = _hive(toycity={"limits": {"burst": 9}, "tags": ["c"], "city_path": "/srv/hive"})

    assert runtime.plugin_settings(cfg, None, "toycity") == cfg["plugins"]["toycity"]
    assert runtime.plugin_settings(cfg, _hive(), "toycity") == cfg["plugins"]["toycity"]
    assert runtime.plugin_settings(cfg, entry, "toycity") == {
        "city_path": "/srv/hive",
        "limits": {"sessions": 2, "burst": 9},
        "tags": ["c"],
    }
    assert runtime.plugin_settings(None, entry, "toycity")["tags"] == ["c"]


def test_the_call_returns_a_copy_and_empty_when_absent() -> None:
    cfg = {"plugins": {"toycity": {"limits": {"sessions": 2}}}}
    runtime.plugin_settings(cfg, None, "toycity")["limits"]["sessions"] = 99
    assert cfg["plugins"]["toycity"]["limits"]["sessions"] == 2
    for empty in (None, {}, {"plugins": None}, {"plugins": {"toycity": None}}):
        assert runtime.plugin_settings(empty, None, "toycity") == {}


@pytest.mark.parametrize("plugin_id", ["herdr", "tracker-github", "pants", "Gas_City", ""])
def test_the_call_refuses_an_id_a_third_party_cannot_own(plugin_id) -> None:
    with pytest.raises(ValueError, match="third-party plugin id"):
        runtime.plugin_settings({}, None, plugin_id)


@pytest.mark.parametrize("cfg_value, hive_value", [(MARKER, None), ({}, [MARKER])])
def test_a_block_that_is_not_a_mapping_is_refused_by_key(cfg_value, hive_value) -> None:
    entry = _hive(toycity=hive_value) if hive_value else None
    with pytest.raises(PluginSettingsError, match="plugins.toycity: must be a mapping") as caught:
        runtime.plugin_settings({"plugins": {"toycity": cfg_value}}, entry, "toycity")
    _assert_chain_free(caught.value)


def test_reserved_ids_cover_every_builtin_plugin() -> None:
    builtin = {json.loads(doc.payload)["plugin_id"] for doc in builtin_manifest_documents()}
    assert builtin <= contracts.RESERVED_PLUGIN_IDS


# ---- declared checks: refused by name, never echoed ---------------------------


@pytest.mark.parametrize(
    "settings, key, reason",
    [
        ({"city_path": MARKER}, "plugins.toycity.city_path", 'pattern: "^/"'),
        ({"city_path": 7}, "plugins.toycity.city_path", 'type: "string"'),
        ({"provider": MARKER}, "plugins.toycity.provider", "enum:"),
        ({"limits": {"sessions": MARKER}}, "plugins.toycity.limits.sessions", "type:"),
        ({"city_pth": MARKER}, "plugins.toycity.city_pth", "not a setting"),
        ({"tags": ["ok", {"x": MARKER}]}, "plugins.toycity.tags[1]", "type:"),
        # a key inside a map-valued setting is content, so it is not printed either
        ({"env": {MARKER: 5}}, "plugins.toycity.env.<item>", "type:"),
        ({"limits": {MARKER: 1}}, "plugins.toycity.limits.<item>", "not a setting"),
    ],
)
def test_a_declared_check_refuses_by_name_without_the_value(toycity, settings, key, reason) -> None:
    cfg = {"plugins": {"toycity": settings}}
    rows = [row.render() for row in plugin_settings.check_config(cfg)]
    assert len(rows) == 1 and rows[0].startswith(f"{key}: ") and reason in rows[0], rows
    _assert_value_free(rows, plugin_settings.check_config(cfg))

    with pytest.raises(PluginSettingsError) as caught:
        runtime.plugin_settings(cfg, None, "toycity")
    assert key in str(caught.value)
    _assert_chain_free(caught.value)


@pytest.mark.parametrize(
    "schema, value",
    [
        ({"required": ["a"]}, MARKER),
        ({"anyOf": [{"required": ["a"]}, {"required": ["b"]}]}, MARKER),
        ({"propertyNames": {"maxLength": 0}}, MARKER),
        ({"properties": {"k": {"not": {"type": "string"}}}}, MARKER),
        ({"properties": {"k": False}}, MARKER),
        ({"properties": {"k": {"const": 1}}}, MARKER),
        ({"properties": {"k": {"contains": {"const": 1}}}}, [MARKER]),
        ({"dependentRequired": {"k": ["a"]}}, MARKER),
    ],
)
def test_no_validator_keyword_repeats_the_value(install, schema, value) -> None:
    install(f"CHECK = {schema!r}\n")
    rows = plugin_settings.check_config({"plugins": {"toycity": {"k": value}}})
    assert rows
    _assert_value_free([row.render() for row in rows], rows)


def test_a_hive_view_is_checked_merged_and_blamed_on_the_layer_that_sets_it(toycity) -> None:
    cfg = {
        "plugins": {"toycity": {"provider": MARKER}},
        "managed_repos": [_hive(), _hive(toycity={"city_path": MARKER})],
    }
    rows = sorted(row.shown for row in plugin_settings.check_config(cfg))
    assert rows == ["managed_repos[1].plugins.toycity.city_path", "plugins.toycity.provider"]

    with pytest.raises(PluginSettingsError) as caught:
        runtime.plugin_settings(cfg, cfg["managed_repos"][1], "toycity")
    assert "managed_repos[].plugins.toycity.city_path" in str(caught.value)
    assert "plugins.toycity.provider" in str(caught.value)
    _assert_chain_free(caught.value)


def test_the_hive_value_is_what_a_check_judges(toycity) -> None:
    cfg = {"plugins": {"toycity": {"provider": MARKER}}}
    entry = _hive(toycity={"provider": "tmux"})
    assert runtime.plugin_settings(cfg, entry, "toycity") == {"provider": "tmux"}


def test_a_callable_declaration_is_called(install) -> None:
    install(f"def CHECK():\n    return {SCHEMA!r}\n")
    assert plugin_settings.check_config({"plugins": {"toycity": {"provider": "nope"}}})
    assert not plugin_settings.check_config({"plugins": {"toycity": {"provider": "tmux"}}})


def test_a_pydantic_models_schema_method_is_a_declaration(install, home) -> None:
    """The form RUNTIME-INTEGRATION.md shows. `Model | None` compiles to an `anyOf`, which must
    still be blamed on the failing key inside it, or a bad nested write would only warn."""
    install(
        "from pydantic import BaseModel, ConfigDict, Field\n\n"
        "class Limits(BaseModel):\n"
        "    sessions: int = Field(ge=1)\n"
        "    burst: int\n\n"
        "class Settings(BaseModel):\n"
        "    model_config = ConfigDict(extra='forbid')\n"
        "    city_path: str | None = None\n"
        "    limits: Limits | None = None\n",
        attribute="Settings.model_json_schema",
    )
    good = {"plugins": {"toycity": {"city_path": "/srv", "limits": {"sessions": 2, "burst": 3}}}}
    assert plugin_settings.check_config(good) == []
    bad = {
        "plugins": {"toycity": {"city_path": [MARKER], "limits": {"sessions": MARKER, "burst": 1}}}
    }
    rows = [row.render() for row in plugin_settings.check_config(bad)]
    assert sorted(row.split(":")[0] for row in rows) == [
        "plugins.toycity.city_path",
        "plugins.toycity.limits.sessions",
    ]
    _assert_value_free(rows)

    home()
    first = config.set_value("plugins.toycity.limits.sessions", "2")
    assert first["ok"], first  # `burst` is still missing: noted, so the next key can be added
    assert [p["level"] for p in first["problems"]] == ["warning"]
    refused = config.set_value("plugins.toycity.limits.burst", MARKER)
    assert not refused["ok"]
    assert "plugins.toycity.limits.burst: " in str(refused["problems"])
    _assert_value_free(refused["problems"])


def test_the_factory_gets_a_refusal_the_loop_reports_by_key(toycity, monkeypatch) -> None:
    monkeypatch.setitem(
        runtime_names.RUNTIMES,
        "toycity",
        lambda cfg, entry: runtime.plugin_settings(cfg, entry, "toycity"),
    )
    cfg = {"work": {"runtime": "toycity"}, "plugins": {"toycity": {"city_path": MARKER}}}
    with pytest.raises(LoopRuntimeError, match="plugins.toycity.city_path") as caught:
        loop_runtime(cfg, None)
    _assert_chain_free(caught.value)


# ---- a check is third-party code ------------------------------------------------

BROKEN = {
    "import raises": (f"raise RuntimeError({MARKER!r})\n", "failed to load (RuntimeError)"),
    "import exits": (f"raise SystemExit({MARKER!r})\n", "failed to load (SystemExit)"),
    "callable raises": (
        f"def CHECK():\n    raise KeyError({MARKER!r})\n",
        "failed to load (KeyError)",
    ),
    "missing attribute": ("OTHER = {}\n", "failed to load (AttributeError)"),
    "not a mapping": (f"CHECK = [{MARKER!r}]\n", "not a JSON Schema mapping"),
    "invalid schema": (f"CHECK = {{'type': {MARKER!r}}}\n", "failed to load (SchemaError)"),
    "remote ref": (
        "CHECK = {'$ref': 'https://example.invalid/s.json'}\n",
        "$ref outside its own schema",
    ),
    "raises while running": (
        "CHECK = {'$ref': '#/$defs/nowhere'}\n",
        "failed while running",
    ),
}


@pytest.mark.parametrize("source, reason", BROKEN.values(), ids=BROKEN)
def test_a_broken_check_fails_closed_without_its_message(install, source, reason) -> None:
    install(source)
    cfg = {"plugins": {"toycity": {"city_path": MARKER}}}

    (row,) = plugin_settings.check_config(cfg)
    assert row.broken and row.shown == "plugins.toycity" and reason in row.reason
    _assert_value_free(row.render(), row)

    with pytest.raises(PluginSettingsError) as caught:
        runtime.plugin_settings(cfg, None, "toycity")
    _assert_chain_free(caught.value)
    refused, _ = plugin_settings.write_problems(cfg, "plugins.toycity.city_path")
    assert refused


def test_a_broken_check_never_stops_load_and_blocks_only_its_own_writes(install, home) -> None:
    install(f"raise RuntimeError({MARKER!r})\n")
    root = home("schema_version: 1\nplugins:\n  toycity: {city_path: /srv/city}\n")

    assert config.load()["plugins"]["toycity"] == {"city_path": "/srv/city"}
    assert config.set_value("otel.enabled", "true")["ok"]
    assert config.set_value("plugins.other.k", "v")["ok"]

    before = (root / "config.yaml").read_text()
    result = config.set_value("plugins.toycity.city_path", MARKER)
    assert not result["ok"]
    assert "failed to load (RuntimeError)" in str(result["problems"])
    _assert_value_free(result)
    assert (root / "config.yaml").read_text() == before
    assert config.unset_value("plugins.toycity")["ok"]


def test_two_packages_declaring_one_check_fail_closed(install) -> None:
    install("CHECK = {}\n")
    install("CHECK = {}\n")
    (row,) = plugin_settings.check_config({"plugins": {"toycity": {}}})
    assert "more than one installed package" in row.reason


def test_only_a_configured_plugins_own_check_is_imported() -> None:
    asked: list[str] = []

    class _Ep(EntryPoint):
        def load(self):
            asked.append(self.name)
            return {}

    eps = [_Ep(name, "m:CHECK", plugin_settings.ENTRY_POINT_GROUP) for name in ("toycity", "x")]

    def entry_points(*, group):
        assert group == "beadhive.plugin_settings"
        return eps

    assert plugin_settings.check_config({}, entry_points=entry_points) == []
    assert runtime.plugin_settings({}, None, "toycity", entry_points=entry_points) == {}
    assert asked == []
    plugin_settings.check_config({"plugins": {"toycity": {}}}, entry_points=entry_points)
    assert asked == ["toycity"]


# ---- not installed, and presence never enables ---------------------------------


def test_without_the_plugin_settings_load_validate_and_set_as_opaque_data(home) -> None:
    home(
        "schema_version: 1\n"
        "plugins:\n  toycity: {anything: [1, {deep: true}]}\n  Odd_Key: 3\n"
        "managed_repos:\n- {provider: github, org: acme, repo: tool, prefix: tl,\n"
        "   plugins: {toycity: {city_path: /srv/hive}}}\n"
    )
    cfg = config.load()
    assert config_validate.plugin_settings_problems(cfg) == []
    assert runtime.plugin_settings(cfg, cfg["managed_repos"][0], "toycity") == {
        "anything": [1, {"deep": True}],
        "city_path": "/srv/hive",
    }
    assert config.set_value("plugins.toycity.more", "yes")["ok"]
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 0, result.output


def test_settings_never_enable_or_select_anything() -> None:
    cfg = {
        "plugins": {"toycity": {"enabled": True, "runtime": "toycity"}},
        "managed_repos": [_hive(toycity={"enabled": True})],
    }
    assert config.work_runtime(cfg, cfg["managed_repos"][0]) == "local"
    assert "toycity" not in runtime.available_runtimes()


def test_the_heartbeat_verdict_does_not_run_plugin_checks(toycity) -> None:
    cfg = {"schema_version": 1, "plugins": {"toycity": {"city_path": MARKER}}}
    assert not [p for p in config_validate.validate_config(cfg) if p["level"] == "error"]
    assert config_validate.plugin_settings_problems(cfg)


# ---- per-hive schema -------------------------------------------------------------


@pytest.mark.parametrize(
    "plugins", [{"herdr": {}}, {"tracker-github": {"enabled": True}}, {"Bad_Id": {}}]
)
def test_per_hive_blocks_refuse_builtin_and_malformed_ids_with_a_hint(plugins) -> None:
    fleet = _fleet(managed_repos=[{**_hive(), "plugins": plugins}])
    with pytest.raises(DocumentValidationError, match="third-party plugin ids"):
        validate_document("fleet.yaml", fleet)


def test_a_per_hive_block_must_be_a_mapping_and_is_not_echoed() -> None:
    with pytest.raises(DocumentValidationError) as caught:
        validate_document("fleet.yaml", _fleet(hive=MARKER))
    _assert_chain_free(caught.value)


# ---- bh config set / validate / get ----------------------------------------------


def test_cli_set_and_validate_on_a_standalone_host(toycity, home) -> None:
    root = home()
    ok = runner.invoke(app, ["config", "set", "plugins.toycity.city_path", "/srv/city"])
    assert ok.exit_code == 0, ok.output
    before = (root / "config.yaml").read_text()

    for key, value in [
        ("plugins.toycity.city_path", MARKER),
        ("plugins.toycity.limits.sessions", MARKER),
        ("plugins.toycity.enabled", MARKER),
        ("plugins.toycity", MARKER),
    ]:
        refused = runner.invoke(app, ["config", "set", key, value])
        assert refused.exit_code == 1, refused.output
        assert key in refused.output
        _assert_value_free(refused.output, refused.exception)
    assert (root / "config.yaml").read_text() == before

    assert runner.invoke(app, ["config", "validate"]).exit_code == 0


def test_cli_validate_names_hand_edited_host_and_hive_values(toycity, home) -> None:
    home(
        "schema_version: 1\n"
        f"plugins:\n  toycity: {{provider: {MARKER}}}\n"
        "managed_repos:\n- {provider: github, org: acme, repo: tool, prefix: tl,\n"
        f"   plugins: {{toycity: {{city_path: {MARKER}}}}}}}\n"
    )
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 1, result.output
    assert "plugins.toycity.provider" in result.output
    assert "managed_repos[0].plugins.toycity.city_path" in result.output
    _assert_value_free(result.output)


def test_an_enabled_key_of_a_third_party_plugin_is_never_echoed(home, caplog) -> None:
    home()
    caplog.set_level(logging.DEBUG)
    result = config.set_value("plugins.toycity.enabled", MARKER)
    assert not result["ok"]
    _assert_value_free(result, caplog.text)


def test_settings_are_added_one_key_at_a_time_and_a_whole_block_must_pass(install, home) -> None:
    install("CHECK = {'required': ['city_path', 'provider']}\n")
    home()

    first = config.set_value("plugins.toycity.city_path", "/srv/city")
    assert first["ok"]
    assert [(p["level"], p["message"]) for p in first["problems"]] == [
        ("warning", "plugins.toycity.provider: required by the plugin's check but not set")
    ]
    whole = config.set_value("plugins.toycity", '{"city_path": "/x"}', as_json=True)
    assert not whole["ok"]
    for key in ("plugins", "managed_repos"):
        value = (
            '{"toycity": {}}'
            if key == "plugins"
            else json.dumps([_hive(toycity={"city_path": MARKER})])
        )
        refused = config.set_value(key, value, as_json=True)
        assert not refused["ok"], refused
        _assert_value_free(refused["problems"])


def test_a_problem_elsewhere_does_not_block_a_good_write(toycity, home) -> None:
    home(f"schema_version: 1\nplugins:\n  toycity: {{provider: {MARKER}}}\n")
    result = config.set_value("plugins.toycity.city_path", "/srv/city")
    assert result["ok"]
    assert [p["level"] for p in result["problems"]] == ["warning"]
    _assert_value_free(result["problems"])


def test_a_host_write_is_judged_over_the_fleet_layer(install, home) -> None:
    install("CHECK = {'dependentSchemas': {'b': {'properties': {'a': {'const': 1}}}}}\n")
    home("{}\n", fleet=_fleet(host={"a": 2}))
    result = config.set_value("plugins.toycity.b", "x")
    assert result["ok"] and [p["level"] for p in result["problems"]] == ["warning"]


def test_fleet_and_per_hive_set_validate_and_get(toycity, home) -> None:
    root = home("{}\n", fleet=_fleet())
    fleet_file = root / "hq" / "fleet.yaml"

    assert config.set_value("plugins.toycity.city_path", "/srv/fleet", scope="fleet")["ok"]
    assert config.set_value("plugins.toycity.provider", "tmux")["ok"]  # host over fleet
    assert config.set_value("hives.tl.plugins.toycity.city_path", "/srv/hive")["ok"]
    assert config.set_value("hives.tl.plugins.toycity.limits.sessions", "3")["ok"]
    before = fleet_file.read_text()

    for key, value, scope in [
        ("plugins.toycity.city_path", MARKER, "fleet"),
        ("hives.tl.plugins.toycity.city_path", MARKER, None),
        ("hives.tl.plugins.herdr.url", MARKER, None),
    ]:
        refused = config.set_value(key, value, scope=scope)
        assert not refused["ok"], key
        _assert_value_free(refused["problems"])
    assert fleet_file.read_text() == before

    valid = runner.invoke(app, ["config", "validate"])
    assert valid.exit_code == 0, valid.output

    cfg = config.load()
    (entry,) = cfg["managed_repos"]
    assert runtime.plugin_settings(cfg, entry, "toycity") == {
        "city_path": "/srv/hive",
        "limits": {"sessions": 3},
        "provider": "tmux",
    }
    key = "plugins.toycity.city_path"
    seen = runner.invoke(app, ["config", "get", key, "--hive", "tl"])
    assert seen.exit_code == 0, seen.output
    assert "/srv/hive" in seen.output and "layer: managed_repos[].plugins" in seen.output
    inherited = runner.invoke(app, ["config", "get", "plugins.toycity.provider", "--hive", "tl"])
    assert "tmux" in inherited.output and "layer: config" in inherited.output
    assert "/srv/fleet" in runner.invoke(app, ["config", "get", key]).output


# ---- a write whose PARENT is refused is refused ----------------------------------

_LIMITS = {"type": "object", "properties": {"sessions": {"type": "integer"}}}

#: (schema, key written below the plugin block, the parent the refusal must name)
BAD_PARENTS = {
    "mistyped parent": (
        {"properties": {"limits": _LIMITS}, "additionalProperties": False},
        "limts.sessions",
        "limts",
    ),
    "scalar parent": (
        {"properties": {"city_path": {"type": "string"}}},
        "city_path.x",
        "city_path",
    ),
    "list parent": ({"properties": {"tags": {"type": "array"}}}, "tags.x", "tags"),
    "mistyped nested parent": (
        {"properties": {"limits": {"properties": {"per": _LIMITS}, "additionalProperties": False}}},
        "limits.pre.sessions",
        "limits.pre",
    ),
    "unevaluated parent": (
        {"properties": {"limits": _LIMITS}, "unevaluatedProperties": False},
        "limts.sessions",
        "limts",
    ),
    "unevaluated parent beside a ref": (
        {
            "$defs": {"base": {"properties": {"limits": _LIMITS}}},
            "allOf": [{"$ref": "#/$defs/base"}],
            "unevaluatedProperties": False,
        },
        "limts.sessions",
        "limts",
    ),
    "unevaluated parent against a schema": (
        {"properties": {"limits": _LIMITS}, "unevaluatedProperties": {"type": "string"}},
        "limts.sessions",
        "limts",
    ),
    "refused property name": (
        {"propertyNames": {"pattern": "^[a-z]+$"}},
        "Limits.sessions",
        "Limits",
    ),
    "false property": ({"properties": {"legacy": False}}, "legacy.sessions", "legacy"),
    "false pattern property": (
        {"patternProperties": {"^old-": False}},
        "old-x.sessions",
        "old-x",
    ),
    "optional map given the wrong shape": (
        {"properties": {"city_path": {"anyOf": [{"type": "string"}, {"type": "null"}]}}},
        "city_path.x",
        "city_path",
    ),
    "typo under an ambiguous union": (
        {
            "properties": {
                "limits": {
                    "anyOf": [
                        {"type": "object", "properties": {"a": {}}, "additionalProperties": False},
                        {"type": "object", "properties": {"b": {}}, "additionalProperties": False},
                    ]
                }
            }
        },
        "limits.c.sessions",
        "limits",
    ),
}


def _files(root: Path) -> dict[str, str]:
    paths = (root / "config.yaml", root / "hq" / "fleet.yaml")
    return {path.name: path.read_text() for path in paths if path.exists()}


@pytest.mark.parametrize("target", ["host", "fleet", "hive"])
@pytest.mark.parametrize("schema, written, parent", BAD_PARENTS.values(), ids=BAD_PARENTS)
def test_a_write_below_a_refused_parent_writes_nothing(
    install, home, target, schema, written, parent
) -> None:
    install(f"CHECK = {schema!r}\n")
    root = home() if target == "host" else home("{}\n", fleet=_fleet())
    key = f"plugins.toycity.{written}"
    scope = "fleet" if target == "fleet" else None
    if target == "hive":
        key = f"hives.tl.{key}"
    before = _files(root)

    result = config.set_value(key, MARKER, scope=scope)

    assert not result["ok"], result
    block = "managed_repos[0].plugins.toycity" if target == "hive" else "plugins.toycity"
    errors = [p["message"] for p in result["problems"] if p["level"] == "error"]
    assert any(message.startswith(f"{block}.{parent}: ") for message in errors), errors
    _assert_value_free(result["problems"])
    assert _files(root) == before


#: Parents that only want sibling keys: the first key must still be accepted.
WAITING_PARENTS = {
    "required siblings": {"properties": {"limits": {"required": ["sessions", "burst"]}}},
    "dependent siblings": {
        "properties": {"limits": {"dependentRequired": {"sessions": ["burst"]}}}
    },
    "minimum size": {"properties": {"limits": {"minProperties": 2}}},
    "either of two sets": {
        "properties": {
            "limits": {"anyOf": [{"required": ["sessions", "burst"]}, {"required": ["share"]}]}
        }
    },
    "either of two models": {
        "properties": {
            "limits": {
                "oneOf": [
                    {"type": "object", "required": ["sessions", "burst"]},
                    {"type": "object", "required": ["share", "weight"]},
                ]
            }
        }
    },
    "evaluated by a ref": {
        "$defs": {"base": {"properties": {"limits": {"required": ["sessions", "burst"]}}}},
        "allOf": [{"$ref": "#/$defs/base"}],
        "unevaluatedProperties": False,
    },
}


@pytest.mark.parametrize("target", ["host", "fleet", "hive"])
@pytest.mark.parametrize("schema", WAITING_PARENTS.values(), ids=WAITING_PARENTS)
def test_a_parent_that_only_lacks_siblings_accepts_the_first_key(
    install, home, target, schema
) -> None:
    install(f"CHECK = {schema!r}\n")
    home() if target == "host" else home("{}\n", fleet=_fleet())
    key = "plugins.toycity.limits.sessions"
    if target == "hive":
        key = f"hives.tl.{key}"

    result = config.set_value(key, "1", scope="fleet" if target == "fleet" else None)

    assert result["ok"], result
    assert {p["level"] for p in result["problems"]} <= {"warning"}


def test_a_setting_unevaluated_only_because_a_branch_wants_keys_is_not_reported(install) -> None:
    schema = WAITING_PARENTS["evaluated by a ref"]
    install(f"CHECK = {schema!r}\n")
    half = _documents(_fleet(host={"limits": {"sessions": 1}}))
    check_publication_plugin_settings(half)  # a host can add `burst`
    rows = plugin_settings.check_config({"plugins": {"toycity": {"limits": {"sessions": 1}}}})
    assert [row.shown for row in rows] == ["plugins.toycity.limits.burst"]
    # with nothing waiting, an unevaluated declared setting is refused as usual
    full = {"limits": {"sessions": 1, "burst": 2}, "typo": MARKER}
    rows = plugin_settings.check_config({"plugins": {"toycity": full}})
    assert [row.shown for row in rows] == ["plugins.toycity.typo"]


def test_a_host_write_below_a_parent_the_fleet_types_is_refused(install, home) -> None:
    install("CHECK = {'properties': {'city_path': {'type': 'string'}}}\n")
    root = home("{}\n", fleet=_fleet(host={"city_path": "/srv"}))
    before = _files(root)
    result = config.set_value("plugins.toycity.city_path.x", MARKER)
    assert not result["ok"], result
    _assert_value_free(result["problems"])
    assert _files(root) == before


# ---- the published contract schema ------------------------------------------------


def test_the_published_schema_refuses_the_per_hive_ids_the_code_refuses() -> None:
    from jsonschema import Draft202012Validator

    from beadhive.modules.config.application.schema_artifacts import generate_config_json_schema

    validator = Draft202012Validator(generate_config_json_schema())

    def accepts(plugins) -> bool:
        return validator.is_valid({"managed_repos": [{**_hive(), "plugins": plugins}]})

    assert accepts({"toycity": {"city_path": "/srv"}, "my-runtime2": {}})
    assert accepts(None)
    for refused in sorted(contracts.RESERVED_PLUGIN_IDS) + ["Gas", "my_plugin", "2x", "-a", ""]:
        assert not accepts({refused: {}}), refused
    assert not accepts({"toycity": "scalar"})


# ---- HQ document validation: judged on publication, never on read ----------------


def test_hq_document_validation_accepts_valid_host_and_hive_settings(toycity) -> None:
    documents = with_fleet_json(
        _documents(_fleet(host={"city_path": "/a"}, hive={"city_path": "/b"}))
    )
    validate_documents(documents)
    check_publication_plugin_settings(documents)


def test_reading_a_committed_document_never_runs_a_plugin_check(install) -> None:
    install(f"raise RuntimeError({MARKER!r})\n")
    validate_documents(with_fleet_json(_documents(_fleet(hive={"city_path": MARKER}))))


def test_publication_refuses_changed_settings_by_name(toycity) -> None:
    bad = _documents(_fleet(host={"city_path": "/a"}, hive={"city_path": MARKER}))
    for previous in ((), _documents(_fleet(host={"city_path": "/a"}))):
        with pytest.raises(DocumentValidationError) as caught:
            check_publication_plugin_settings(bad, previous)
        assert caught.value.code == "plugin_settings_refused"
        assert caught.value.path == "managed_repos[0].plugins.toycity.city_path"
        _assert_chain_free(caught.value)


def test_publication_leaves_unchanged_and_removed_settings_alone(install) -> None:
    install(f"raise RuntimeError({MARKER!r})\n")
    previous = _documents(_fleet(hive={"city_path": "/b"}))
    # unrelated edit; the settings are unchanged, even though the check is broken now
    check_publication_plugin_settings(
        _documents(_fleet(hive={"city_path": "/b"}, delimiter="/")), previous
    )
    check_publication_plugin_settings(_documents(_fleet()), previous)  # removal
    with pytest.raises(DocumentValidationError, match="failed to load"):
        check_publication_plugin_settings(_documents(_fleet(hive={"city_path": "/c"})), previous)


@pytest.mark.parametrize(
    "schema",
    [
        {"required": ["city_path"]},
        {"dependentRequired": {"provider": ["city_path"]}},
        {"minProperties": 2},
        {"anyOf": [{"required": ["city_path"]}, {"required": ["city_url"]}]},
    ],
)
def test_the_fleet_layer_alone_is_not_refused_for_what_a_host_can_add(
    install, home, schema
) -> None:
    """A per-machine key lives in each host's own block, so neither a publication nor a fleet
    write, which see the fleet document alone, may refuse for its absence."""
    install(f"CHECK = {schema!r}\n")
    home("{}\n", fleet=_fleet())
    check_publication_plugin_settings(_documents(_fleet(host={"provider": "tmux"})))

    result = config.set_value(
        "plugins.toycity", '{"provider": "tmux"}', as_json=True, scope="fleet"
    )
    assert result["ok"], result
    assert [p["level"] for p in result["problems"]] == ["warning"]
    # the merged settings are complete only once the host adds its own key
    assert config_validate.plugin_settings_problems(config.load())
    assert config.set_value("plugins.toycity.city_path", "/srv/city")["ok"]
    assert config_validate.plugin_settings_problems(config.load()) == []


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_the_hq_mirror_commit_refuses_a_bad_change_before_staging(toycity, tmp_path) -> None:
    hq_dir = tmp_path / "hq"
    hq_dir.mkdir()
    _git(hq_dir, "init", "-q", "-b", "main")
    _git(hq_dir, "config", "user.email", "t@example.invalid")
    _git(hq_dir, "config", "user.name", "t")
    fleet = hq_dir / "fleet.yaml"
    # committed without the check having judged it (e.g. from a host without the plugin)
    fleet.write_text(_fleet(host={"provider": "old"}))
    _git(hq_dir, "add", "-A")
    _git(hq_dir, "commit", "-qm", "seed")

    (hq_dir / "workspace.toml").write_text("")
    hq._commit_if_dirty(hq_dir, "unrelated")  # unchanged settings are not judged again

    fleet.write_text(_fleet(host={"provider": MARKER}))
    with pytest.raises(DocumentValidationError, match="plugins.toycity.provider") as caught:
        hq._commit_if_dirty(hq_dir, "bad")
    _assert_chain_free(caught.value)
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"], cwd=hq_dir, capture_output=True, text=True
    )
    assert staged.stdout == ""


def test_the_signed_git_store_refuses_to_publish_bad_settings(toycity, monkeypatch) -> None:
    from beadhive import hq_authority_enforce

    monkeypatch.setattr(hq_authority_enforce, "key_required", lambda key: False)
    store = object.__new__(hq_fleet_config.GitFleetConfigRevisionStore)
    store.operator_key = store.duration = store.ceiling = None
    previous = {"documents": [{"path": "fleet.yaml", "content": _fleet()}]}
    store._read = lambda **kw: ("head", previous, {"client": {"role": "operator"}})
    with pytest.raises(hq_fleet_config.FleetConfigError, match="plugins.toycity.city_path") as c:
        store._publish_snapshot(
            _documents(_fleet(host={"city_path": MARKER})),
            expected_revision="head",
            explicit_adoption=False,
            publication_id=None,
        )
    _assert_chain_free(c.value)


def test_the_sql_publish_preflight_refuses_bad_settings(toycity, monkeypatch) -> None:
    from contextlib import contextmanager

    class _Cursor:
        def __init__(self):
            self.rows = []

        def execute(self, statement, *args):
            tables = [(name,) for name in sorted(hq_sql_config.TABLES)]
            self.rows = tables if "information_schema" in statement else []

        def fetchall(self):
            return self.rows

    class _Connection:
        def rollback(self):
            pass

        def close(self):
            pass

    @contextmanager
    def bounded(*args):
        yield _Cursor()

    monkeypatch.setattr(hq_sql_config, "_bounded_cursor", bounded)
    store = object.__new__(hq_sql_config.SqlFleetConfigRevisionStore)
    store.settings = {"publisher": {"read_timeout": 1, "write_timeout": 1}}
    store._open = lambda *a, **k: (_Connection(), 0)
    store._identity = lambda *a: None
    store._head = lambda cursor: "head"
    store._committed = lambda *a, **k: ("b", "g", 1, _documents(_fleet()), 1)
    store._check_floor = lambda *a, **k: None

    with pytest.raises(hq_sql_config.SqlConfigError, match="plugins.toycity.city_path") as caught:
        store._publication_preflight(
            _documents(_fleet(host={"city_path": MARKER})),
            expected_revision="head",
            allow_invalid_previous=False,
            explicit_adoption=False,
        )
    _assert_chain_free(caught.value)


def test_the_first_sql_publication_is_checked_too(toycity, monkeypatch) -> None:
    monkeypatch.setattr(hq_sql_config, "_validated_with_fleet_json", lambda documents: documents)
    store = object.__new__(hq_sql_config.SqlFleetConfigRevisionStore)
    with pytest.raises(hq_sql_config.SqlConfigError, match="plugins.toycity.city_path"):
        store.initialize_snapshot(
            _documents(_fleet(host={"city_path": MARKER})),
            expected_schema_parent="parent",
            publication_id="unused",
        )
