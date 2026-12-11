"""Guards the host runtime on-disk contract (bead bh-b0qpe8).

``docs/HOST-RUNTIME.md`` is the normative spec; ``docs/schemas/host-runtime`` holds the JSON
Schemas and the valid and invalid example files the Rust pointer primitive and the Python reader
load. This pins the agreement between the prose, the schemas and the examples. Pure file reads.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import jsonschema
import pytest

pytestmark = pytest.mark.reads_repo(
    paths=[
        "docs/HOST-RUNTIME.md",
        "docs/design/beadhive-home-layout-contract.md",
        "docs/schemas/host-runtime/**",
    ]
)

_REPO = Path(__file__).resolve().parents[1]
_DIR = _REPO / "docs" / "schemas" / "host-runtime"
_SPEC = (_REPO / "docs" / "HOST-RUNTIME.md").read_text(encoding="utf-8")
_LAYOUT = (_REPO / "docs" / "design" / "beadhive-home-layout-contract.md").read_text(
    encoding="utf-8"
)

_SCHEMAS = {
    "switch": "switch-v1.schema.json",
    "release-seal": "release-seal-v1.schema.json",
    "runtime": "runtime-v1.schema.json",
    "start-history": "start-history-v1.schema.json",
}

# The defaults the ADR's open-question answers fix (Decision 13).
_DEFAULTS = {
    "keep": 3,
    "gate_s": 600,
    "ready_timeout_s": 120,
    "max_failures": 3,
    "held_max": 3600,
}


def _schema(name: str) -> dict:
    return json.loads((_DIR / _SCHEMAS[name]).read_text(encoding="utf-8"))


def _validator(name: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(_schema(name))


def _examples(kind: str) -> list[tuple[str, Path]]:
    """Pair each example file with the schema its name starts with (longest prefix wins)."""
    out = []
    for path in sorted((_DIR / "examples" / kind).glob("*.json")):
        matches = [p for p in _SCHEMAS if path.name.startswith(p)]
        if matches:
            out.append((max(matches, key=len), path))
    return out


@pytest.mark.parametrize("name", sorted(_SCHEMAS))
def test_schemas_are_valid_draft_2020_12(name: str) -> None:
    jsonschema.Draft202012Validator.check_schema(_schema(name))


@pytest.mark.parametrize(("name", "path"), _examples("valid"), ids=lambda v: getattr(v, "name", v))
def test_valid_examples_validate(name: str, path: Path) -> None:
    _validator(name).validate(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    ("name", "path"), _examples("invalid"), ids=lambda v: getattr(v, "name", v)
)
def test_invalid_examples_fail(name: str, path: Path) -> None:
    assert not _validator(name).is_valid(json.loads(path.read_text(encoding="utf-8")))


def test_every_schema_has_valid_and_invalid_examples() -> None:
    for kind in ("valid", "invalid"):
        covered = {name for name, _ in _examples(kind)}
        assert covered == set(_SCHEMAS), (kind, covered)


def test_every_example_file_is_matched_to_a_schema() -> None:
    for kind in ("valid", "invalid"):
        files = list((_DIR / "examples" / kind).glob("*.json"))
        assert len(files) == len(_examples(kind))


def test_runtime_defaults_match_the_adr() -> None:
    props = _schema("runtime")["properties"]
    for key, default in _DEFAULTS.items():
        assert props[key]["default"] == default, key
    assert props["frame_evidence"]["properties"]["in_process"]["default"] is False
    assert props["rollout"]["properties"]["pull"]["default"] is False
    assert props["rollout"]["properties"]["max_unavailable"]["default"] == 1
    launcher = props["launcher"]["properties"]
    assert {k: v["default"] for k, v in launcher.items()} == {
        "poll_s": 1,
        "stop_grace_s": 10,
        "backoff_s": 2,
        "backoff_max_s": 300,
        "burst_window_s": 60,
        "burst_threshold": 3,
        "burst_backoff_s": 2,
        "burst_backoff_max_s": 300,
    }


def test_spec_documents_every_knob_with_its_default() -> None:
    for key, default in _DEFAULTS.items():
        assert re.search(rf"\| `{key}` \|[^\n]*\| `{default}` \|", _SPEC), key
    for key in (
        "frame_evidence.in_process",
        "rollout.pull",
        "rollout.max_unavailable",
        "launcher.poll_s",
        "launcher.stop_grace_s",
        "launcher.backoff_s",
        "launcher.backoff_max_s",
    ):
        assert f"`{key}`" in _SPEC, key
    launcher = _schema("runtime")["properties"]["launcher"]["properties"]
    for key, prop in launcher.items():
        assert re.search(rf"\| `launcher\.{key}` \|[^\n]*\| `{prop['default']}` \|", _SPEC), key


def test_start_history_fields_in_spec_match_schema() -> None:
    for field in _schema("start-history")["properties"]:
        assert f"| `{field}` |" in _SPEC, field
    assert "Python never writes `start-history.json`" in _SPEC
    assert "start-history.json.new" in _SPEC
    assert "`start-history.json`" in _LAYOUT
    assert "`crash-looping`" in _SPEC


def test_spec_names_every_state_reason_and_path() -> None:
    states = _schema("switch")["properties"]["state"]["enum"]
    for state in states:
        assert f"`{state}`" in _SPEC, state
    for reason in (
        "gate-timeout",
        "operator-rollback",
        "aborted",
        "unrecorded-rollback",
        "rollback-refused",
        "crash-loop",
        "startup-hang",
    ):
        assert f"`{reason}`" in _SPEC, reason
    for token in (
        "start-history.json",
        "<v>.lock",
        "<v>.installing",
        ".bh-release",
        ".inuse",
        "switch.lock",
        "switch.json",
        "runtime.json",
        "F_FULLFSYNC",
        "attempt.n",
        "record first, then pointer",
    ):
        assert token in _SPEC, token


def test_seal_fields_in_spec_match_schema() -> None:
    for field in _schema("release-seal")["properties"]:
        assert f"| `{field}` |" in _SPEC, field


def test_switch_fields_in_spec_match_schema() -> None:
    for field in _schema("switch")["properties"]:
        if field == "attempt":
            assert "| `attempt.n` |" in _SPEC
            assert "| `attempt.ready` |" in _SPEC
        else:
            assert f"| `{field}` |" in _SPEC, field


def test_home_layout_contract_lists_the_new_paths() -> None:
    for entry in ("`releases/`", "`current`", "`previous`", "`switch.json`", "`runtime.json`"):
        assert entry in _LAYOUT, entry
    assert "HOST-RUNTIME.md" in _LAYOUT


def test_schema_ids_live_under_the_beadhive_schema_namespace() -> None:
    for name in _SCHEMAS:
        assert _schema(name)["$id"].startswith("https://beadhive.dev/schemas/host-runtime/"), name


def test_spec_states_the_single_writer_and_fail_closed_rules() -> None:
    assert "Python never writes `switch.json`" in _SPEC
    assert "fail closed" in _SPEC
    assert "`held_since`" in _SPEC
    assert "Report, do not repair" in _SPEC


def test_spec_records_launcher_promotion_per_nonce() -> None:
    assert "launcher/promoted" in _SPEC
    assert "`launcher-restore`" in _SPEC
    assert "$BH_HOME/launcher/bh-host-launch" in _SPEC


def test_every_pattern_string_has_a_whitespace_guard() -> None:
    for name, path in (
        ("switch", ("properties", "nonce")),
        ("switch", ("$defs", "version")),
        ("switch", ("properties", "reason", "oneOf", 1)),
        ("switch", ("$defs", "timestamp")),
        ("release-seal", ("$defs", "digest")),
        ("release-seal", ("$defs", "version")),
        ("release-seal", ("$defs", "timestamp")),
    ):
        node = _schema(name)
        for key in path:
            node = node[key]
        assert node["not"] == {"pattern": "\\s"}, (name, path)


def test_spec_states_the_launcher_exception_and_bootstrap() -> None:
    assert "exception is `launcher/`" in _SPEC
    assert "### First pointer" in _SPEC
    assert "### Manual confirm" in _SPEC
    assert "launcher/promoted.new" in _SPEC
