"""Published wire release validity and compatibility-policy proofs."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

pytestmark = pytest.mark.reads_repo(paths=["docs/**", "git:*"])

ROOT = Path(__file__).resolve().parents[1]
_INDEX = json.loads((ROOT / "docs" / "schemas" / "wire" / "index.json").read_text())
# Fixtures track index.json latest: publishing a new minor release never edits these tests.
LATEST = str(_INDEX["latest"])
_MAJOR, _MINOR, _PATCH = (int(part) for part in LATEST.split("."))
NEXT_PATCH = f"{_MAJOR}.{_MINOR}.{_PATCH + 1}"
WIRE = ROOT / "docs" / "schemas" / "wire" / f"v{LATEST}"
_SPEC = importlib.util.spec_from_file_location(
    "check_wire_schema_compat", ROOT / "scripts" / "check_wire_schema_compat.py"
)
assert _SPEC is not None and _SPEC.loader is not None
_COMPAT = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _COMPAT
_SPEC.loader.exec_module(_COMPAT)
FilesystemReader = _COMPAT.FilesystemReader
compatibility_errors = _COMPAT.compatibility_errors
catalog_compatibility_errors = _COMPAT.catalog_compatibility_errors
compare_releases = _COMPAT.compare_releases
load_repository = _COMPAT.load_repository
SNAPSHOT_ID = "urn:beadhive:wire-schema:factory.snapshot:1"
CATALOG_ID = "urn:beadhive:wire-catalog:operations:1"


def _schema(name: str) -> dict:
    return json.loads((WIRE / name).read_text())


def _index_bytes(versions: tuple[str, ...]) -> bytes:
    index = deepcopy(_INDEX)
    index["releases"] = [row for row in index["releases"] if row["version"] in versions]
    return (json.dumps(index, indent=2) + "\n").encode()


@dataclass(frozen=True)
class _LatestOnlyReader:
    """The real wire tree with ``index.json`` narrowed to the latest release.

    Rule tests load one release through the real ``load_repository`` (manifest, schemas, catalog
    and conformance validation), so their cost does not grow with every published release. The
    full real tree is still validated by
    ``test_release_manifest_schemas_and_conformance_fixtures_are_valid`` and the gate itself.
    """

    def read(self, path: Path) -> bytes:
        if path == _COMPAT.WIRE_INDEX:
            return _index_bytes((LATEST,))
        return (ROOT / path).read_bytes()


def _latest_release():
    release = load_repository(_LatestOnlyReader()).latest
    assert release is not None and release.version == LATEST
    return release


def _minimal_wire_tree(root: Path) -> Path:
    """Write a wire tree holding only the latest release, as a gate rule test needs."""
    wire = root / "docs" / "schemas" / "wire"
    shutil.copytree(WIRE, wire / f"v{LATEST}")
    (wire / "index.json").write_bytes(_index_bytes((LATEST,)))
    return wire


def _with_artifact(release, artifact_id: str, document: dict, **changes):
    artifacts = dict(release.artifacts)
    artifacts[artifact_id] = replace(artifacts[artifact_id], document=document)
    return replace(release, artifacts=artifacts, **changes)


def test_release_manifest_schemas_and_conformance_fixtures_are_valid() -> None:
    release = load_repository(FilesystemReader(ROOT)).latest
    fixtures = json.loads((WIRE / "conformance.json").read_text())
    cases = {case["name"]: case for case in fixtures["cases"]}

    assert release.version == LATEST
    assert set(release.artifacts) == {
        "urn:beadhive:wire-schema:bdlg-evidence:1",
        "urn:beadhive:wire-schema:bh-judge:1",
        "urn:beadhive:wire-schema:bh.hive-onboard:1",
        "urn:beadhive:wire-schema:bh.hive-ready:1",
        "urn:beadhive:wire-schema:bh.hive-status:1",
        "urn:beadhive:wire-schema:bh.hive-survey:1",
        "urn:beadhive:wire-schema:config:1",
        "urn:beadhive:wire-schema:factory.bead-node:1",
        "urn:beadhive:wire-schema:factory.hive-info:1",
        "urn:beadhive:wire-schema:factory.snapshot:1",
        "urn:beadhive:wire-schema:json-value:1",
        "urn:beadhive:wire-schema:operation-catalog:1",
        "urn:beadhive:wire-schema:plugin-config:herdr:1",
        "urn:beadhive:wire-schema:plugin-config:hitch:1",
        "urn:beadhive:wire-schema:plugin-config:observaloop:1",
        "urn:beadhive:wire-schema:plugin-config:orca:1",
        "urn:beadhive:wire-schema:plugin-config:repowise:1",
        "urn:beadhive:wire-schema:plugin-manifest:1",
        "urn:beadhive:wire-schema:plugin-protocol:1",
        "urn:beadhive:wire-schema:port.worktree-manager:1",
        "urn:beadhive:wire-catalog:operations:1",
        "urn:beadhive:wire-fixtures:plugin-conformance:1",
    }
    assert release.artifacts["urn:beadhive:wire-fixtures:plugin-conformance:1"].artifact_type == (
        "plugin-conformance-data"
    )
    assert release.artifacts["urn:beadhive:wire-schema:operation-catalog:1"].artifact_type == (
        "json-schema"
    )
    assert release.artifacts["urn:beadhive:wire-catalog:operations:1"].artifact_type == (
        "operation-catalog-data"
    )
    with pytest.raises(TypeError, match="not JSON Schema"):
        _ = release.artifacts["urn:beadhive:wire-catalog:operations:1"].schema
    mismatch = cases["factory-snapshot-version-mismatch-wins"]
    assert mismatch["input"]["schemaVersion"] == 2
    assert mismatch["input"]["hives"] == "hostile"
    assert mismatch["decoder_result"] == {
        "ok": False,
        "reason": "schema-mismatch",
        "expected": 1,
        "received": 2,
    }


def test_plugin_manifest_schema_has_deterministic_bytes_and_forbids_secret_values() -> None:
    path = WIRE / "plugin-manifest-v1.schema.json"
    raw = path.read_text()
    schema = json.loads(raw)
    fixtures = json.loads((WIRE / "conformance.json").read_text())
    cases = {case["name"]: case for case in fixtures["cases"]}

    assert hashlib.sha256(raw.encode()).hexdigest() == (
        "22248b7df614adfa6da2619b6f6d7b5ae4e68bcda5691315884bc7dc6627d407"
    )
    validator = Draft202012Validator(schema)
    validator.validate(cases["plugin-manifest-valid"]["input"])
    assert list(validator.iter_errors(cases["plugin-manifest-secret-value-invalid"]["input"]))


def test_command_schemas_accept_the_existing_emitted_shapes() -> None:
    status = {
        "candidates": ["github/acme/new"],
        "collisions": [{"prefix": "ac", "hives": ["acme/one", "acme/two"]}],
        "violations": ["acme/repo: bad != ac-*"],
        "hives": [
            {
                "provider": "github",
                "org": "acme",
                "repo": "repo",
                "prefix": "ac-repo",
                "kind": "fork",
                "upstream": "upstream/repo",
            }
        ],
    }
    survey = [
        {
            "repo": "github/acme/repo",
            "registered": True,
            "classification": "fork upstream=upstream/repo",
            "commits": 3,
            "last_commit": "2026-08-30",
            "age_days": 0.5,
            "ahead": None,
            "behind": None,
            "dirty_branches": 0,
            "disk": "12.0 KiB",
            "disk_bytes": 12288,
            "difficulty": "easy",
        }
    ]

    Draft202012Validator(_schema("bh-hive-status-v1.schema.json")).validate(status)
    Draft202012Validator(_schema("bh-hive-survey-v1.schema.json")).validate(survey)


def _catalog() -> dict:
    return _schema("operation-catalog-v1.json")


def _operation(catalog: dict, name: str) -> dict:
    return next(operation for operation in catalog["operations"] if operation["name"] == name)


def test_catalog_compatibility_allows_a_unique_additive_operation() -> None:
    old = _catalog()
    candidate = deepcopy(old)
    candidate["catalog_version"] = f"{_MAJOR}.{_MINOR + 1}.0"
    added = deepcopy(_operation(candidate, "probe.health"))
    added["name"] = "probe.version"
    added["surfaces"]["mcp"]["resource"] = "beadhive://probe/version"
    candidate["operations"].append(added)

    assert catalog_compatibility_errors(old, candidate) == []


def _append_string_param(catalog: dict, op_name: str, param: str) -> None:
    operation = _operation(catalog, op_name)
    operation["parameters"].append(
        {
            "name": param,
            "privilege": "inherited",
            "required": False,
            "schema": {"type": "string"},
        }
    )
    operation["surfaces"]["cli"]["parameters"].append(param)


def test_catalog_compatibility_allows_only_the_approved_authority_cli_flags() -> None:
    old = _catalog()
    old_ops = {o["name"] for o in old["operations"]}
    assert {"hq.authority", "host.release-upgrade"} <= old_ops
    approved = deepcopy(old)
    _append_string_param(approved, "hq.authority", "operator_settings")
    assert catalog_compatibility_errors(old, approved) == []
    unapproved = deepcopy(old)
    _append_string_param(unapproved, "hq.authority", "surprise")
    assert catalog_compatibility_errors(old, unapproved)
    wrong_op = deepcopy(old)
    _append_string_param(wrong_op, "host.release-upgrade", "max_duration")
    assert catalog_compatibility_errors(old, wrong_op)


def test_catalog_allows_operator_settings_only_on_the_frame_lifecycle_verbs() -> None:
    """bh-siluj: the lifecycle verbs append the same optional `operator_settings` string."""
    base = _catalog()
    for name in ("host.admit", "host.emergency-admit", "host.frame-retire"):
        old = deepcopy(base)
        operation = _operation(old, name)
        operation["parameters"] = [
            p for p in operation["parameters"] if p["name"] != "operator_settings"
        ]
        cli = operation["surfaces"]["cli"]
        cli["parameters"] = [p for p in cli["parameters"] if p != "operator_settings"]
        approved = deepcopy(old)
        _append_string_param(approved, name, "operator_settings")
        assert catalog_compatibility_errors(old, approved) == []
        unapproved = deepcopy(old)
        _append_string_param(unapproved, name, "max_duration")
        assert catalog_compatibility_errors(old, unapproved)
    wrong_op = deepcopy(base)
    _append_string_param(wrong_op, "host.provision", "operator_settings")
    assert catalog_compatibility_errors(base, wrong_op)


@pytest.mark.parametrize("mutation", [None, "required", "type", "order", "other", "operation"])
def test_catalog_allows_only_reviewed_optional_release_provision_inputs(mutation):
    old = _catalog()
    operation = _operation(old, "host.release-upgrade")
    names = {"frame_address", "password_stdin"}
    operation["parameters"] = [
        item for item in operation["parameters"] if item["name"] not in names
    ]
    operation["surfaces"]["cli"]["parameters"] = [
        name for name in operation["surfaces"]["cli"]["parameters"] if name not in names
    ]
    candidate = deepcopy(old)
    _append_string_param(candidate, "host.release-upgrade", "frame_address")
    _append_string_param(candidate, "host.release-upgrade", "password_stdin")
    changed = _operation(candidate, "host.release-upgrade")
    changed["parameters"][-1]["schema"]["type"] = "boolean"
    if mutation == "required":
        changed["parameters"][-1]["required"] = True
    elif mutation == "type":
        changed["parameters"][-1]["schema"]["type"] = "string"
    elif mutation == "order":
        changed["parameters"][0], changed["parameters"][1] = (
            changed["parameters"][1],
            changed["parameters"][0],
        )
    elif mutation == "other":
        _append_string_param(candidate, "host.release-upgrade", "unreviewed")
    elif mutation == "operation":
        _append_string_param(candidate, "host.provision", "frame_address")
    errors = catalog_compatibility_errors(old, candidate)
    assert bool(errors) == (mutation is not None)


def _published(version: str) -> dict:
    return json.loads((WIRE.parent / f"v{version}" / "operation-catalog-v1.json").read_text())


def test_wire_2_16_0_is_an_additive_minor_over_2_15_0() -> None:
    old, new = _published("2.15.0"), _published("2.16.0")
    assert catalog_compatibility_errors(old, new) == []
    added = {o["name"] for o in new["operations"]} - {o["name"] for o in old["operations"]}
    assert added == {
        "work.delivery.release",
        "work.discover",
        "work.import",
        "work.link",
        *(
            f"work.outbox.{verb}"
            for verb in "approve discard draft reconcile retry send show".split()
        ),
    }
    appended = _operation(new, "work.accept")["parameters"][
        len(_operation(old, "work.accept")["parameters"]) :
    ]
    assert [(p["name"], p["required"]) for p in appended] == [("work", False), ("new_work", False)]


@pytest.mark.parametrize("mutation", [None, "required", "type", "other", "operation"])
def test_catalog_allows_only_the_reviewed_optional_accept_work_inputs(mutation) -> None:
    old, new = _published("2.15.0"), _published("2.16.0")
    operation = _operation(new, "work.accept")
    if mutation == "required":
        operation["parameters"][-1]["required"] = True
    elif mutation == "type":
        operation["parameters"][-1]["schema"] = {"type": "string"}
    elif mutation == "other":
        _append_string_param(new, "work.accept", "unreviewed")
    elif mutation == "operation":
        _append_string_param(new, "work.reject", "work")
    assert bool(catalog_compatibility_errors(old, new)) == (mutation is not None)


@pytest.mark.parametrize("mutation", [None, "remove", "change", "hide"])
def test_cli_parent_groups_match_by_path_so_new_groups_may_land_anywhere(mutation) -> None:
    old, new = _published("2.15.0"), _published("2.16.0")
    assert len(new["cli_parents"]) == len(old["cli_parents"]) + 2  # work delivery, work outbox
    parents = new["cli_parents"]
    if mutation == "remove":
        parents.remove(next(p for p in parents if p["path"] == "host lease"))
    elif mutation == "change":
        next(p for p in parents if p["path"] == "hive hook")["panel"] = "Elsewhere"
    elif mutation == "hide":
        next(p for p in parents if p["path"] == "plan")["declared_hidden"] = True
    assert bool(catalog_compatibility_errors(old, new)) == (mutation is not None)


@pytest.mark.parametrize("operation_name", ["worktree.status", "worktree.prune"])
@pytest.mark.parametrize(
    "mutation",
    [None, "required", "privilege", "type", "items", "extra", "legacy", "other", "operation"],
)
def test_catalog_allows_only_reviewed_local_safe_recovery_inputs(operation_name, mutation):
    from beadhive.operation_catalog import document

    old = json.loads((WIRE.parent / "v2.7.0" / "operation-catalog-v1.json").read_text())
    candidate = deepcopy(old)
    changed = _operation(candidate, operation_name)
    live = _operation(document(), operation_name)
    changed["parameters"] = deepcopy(live["parameters"])
    changed["surfaces"]["cli"]["parameters"] = deepcopy(live["surfaces"]["cli"]["parameters"])
    parameters = {item["name"]: item for item in changed["parameters"]}
    if mutation == "required":
        parameters["local_safe"]["required"] = True
    elif mutation == "privilege":
        parameters["local_safe"]["privilege"] = "operator"
    elif mutation == "type":
        parameters["local_safe"]["schema"] = {"type": "string"}
    elif mutation == "items":
        parameters["root"]["schema"]["items"] = {"type": "string"}
    elif mutation == "extra":
        parameters["root"]["schema"]["maxItems"] = 1
    elif mutation == "legacy":
        parameters["hive"]["schema"] = {"type": "array", "items": {}}
    elif mutation == "other":
        _append_string_param(candidate, operation_name, "unreviewed")
    elif mutation == "operation":
        _append_string_param(candidate, "host.provision", "targets_from")
    assert bool(catalog_compatibility_errors(old, candidate)) == (mutation is not None)


@pytest.mark.parametrize("mutation", ["order", "cli_order", "privilege", "required"])
def test_local_safe_exception_preserves_existing_status_arguments(mutation):
    old = _catalog()
    candidate = deepcopy(old)
    changed = _operation(candidate, "worktree.status")
    if mutation == "order":
        changed["parameters"][0], changed["parameters"][1] = (
            changed["parameters"][1],
            changed["parameters"][0],
        )
    elif mutation == "cli_order":
        changed["surfaces"]["cli"]["parameters"][:2] = ["as_json", "hive"]
    elif mutation == "privilege":
        changed["parameters"][0]["privilege"] = "operator"
    elif mutation == "required":
        changed["parameters"][0]["required"] = True
    assert catalog_compatibility_errors(old, candidate)


def test_local_safe_json_preserves_ordinary_prune_progress_contract():
    from beadhive.operation_catalog import document

    baseline = json.loads((WIRE.parent / "v2.7.0" / "operation-catalog-v1.json").read_text())
    published = _operation(baseline, "worktree.prune")["surfaces"]["cli"]
    live = _operation(document(), "worktree.prune")["surfaces"]["cli"]
    assert live["progress"] == published["progress"]
    assert live["aliases"][0]["progress"] == published["aliases"][0]["progress"]


@pytest.mark.parametrize("operation_name", ["worktree.status", "worktree.prune"])
@pytest.mark.parametrize("mutation", [None, "other", "legacy", "path", "progress"])
def test_local_safe_exception_preserves_published_short_alias(operation_name, mutation):
    from beadhive.operation_catalog import document

    old = json.loads((WIRE.parent / "v2.7.0" / "operation-catalog-v1.json").read_text())
    candidate = document()
    alias = _operation(candidate, operation_name)["surfaces"]["cli"]["aliases"][0]
    if mutation == "other":
        alias["parameters"].append("unreviewed")
    elif mutation == "legacy":
        alias["parameters"].remove("hive")
    elif mutation == "path":
        alias["path"] = "wt recovery"
    elif mutation == "progress":
        alias["progress"]["mode"] = "none"
    assert bool(catalog_compatibility_errors(old, candidate)) == (mutation is not None)


def test_local_safe_exception_rejects_reordering_existing_short_status_arguments():
    from beadhive.operation_catalog import document

    old = json.loads((WIRE.parent / "v2.7.0" / "operation-catalog-v1.json").read_text())
    candidate = document()
    alias = _operation(candidate, "worktree.status")["surfaces"]["cli"]["aliases"][0]
    alias["parameters"][:2] = ["as_json", "hive"]
    assert catalog_compatibility_errors(old, candidate)


def _set_hidden(catalog: dict, op_name: str, declared: bool, effective: bool) -> dict:
    catalog = deepcopy(catalog)
    cli = _operation(catalog, op_name)["surfaces"]["cli"]
    cli["declared_hidden"], cli["effective_hidden"] = declared, effective
    return catalog


def test_catalog_compatibility_allows_only_the_approved_hq_placement_unhide() -> None:
    """bh-vl0r3 (operator decision 2026-10-10): hq.placement hidden -> visible only."""
    live = _catalog()
    hidden = _set_hidden(live, "hq.placement", True, True)
    visible = _set_hidden(live, "hq.placement", False, False)
    assert catalog_compatibility_errors(hidden, visible) == []
    # The reverse direction, a single flag, or any other operation is still a break.
    assert catalog_compatibility_errors(visible, hidden)
    assert catalog_compatibility_errors(hidden, _set_hidden(live, "hq.placement", False, True))
    other = next(
        op["name"]
        for op in live["operations"]
        if op["name"] != "hq.placement" and "cli" in op["surfaces"]
    )
    assert catalog_compatibility_errors(
        _set_hidden(live, other, True, True), _set_hidden(live, other, False, False)
    )
    # Any other edit to hq.placement alongside the unhide is still rejected.
    edited = deepcopy(visible)
    _append_string_param(edited, "hq.placement", "surprise")
    assert catalog_compatibility_errors(hidden, edited)


def test_catalog_compatibility_rejects_duplicate_operation_and_projection_identities() -> None:
    old = _catalog()
    duplicate_operation = deepcopy(old)
    duplicate_operation["operations"].append(deepcopy(_operation(old, "probe.health")))
    assert any(
        "duplicate canonical operation identity 'probe.health'" in error
        for error in catalog_compatibility_errors(old, duplicate_operation)
    )

    duplicate_projection = deepcopy(old)
    added = deepcopy(_operation(duplicate_projection, "probe.health"))
    added["name"] = "probe.version"
    duplicate_projection["operations"].append(added)
    assert any(
        "duplicate MCP resource projection 'beadhive://probe/health'" in error
        for error in catalog_compatibility_errors(old, duplicate_projection)
    )


@pytest.mark.parametrize(
    ("mutation", "diagnostic"),
    [
        ("remove", "$.operations[name='probe.health']: canonical operation was removed"),
        ("identity", "$.operations[name='probe.health']: canonical operation was removed"),
        (
            "signature",
            "$.operations[name='config.set'].parameters[0].schema.type: value changed",
        ),
        (
            "result",
            "$.operations[name='probe.health'].result_schema: value changed",
        ),
        (
            "projection",
            "$.operations[name='probe.health'].surfaces.mcp.resource: value changed",
        ),
        ("policy", "$.policy.catalog_role: value changed"),
    ],
)
def test_catalog_compatibility_rejects_existing_contract_changes(
    mutation: str, diagnostic: str
) -> None:
    old = _catalog()
    candidate = deepcopy(old)
    probe = _operation(candidate, "probe.health")
    if mutation == "remove":
        candidate["operations"].remove(probe)
    elif mutation == "identity":
        probe["name"] = "probe.status"
    elif mutation == "signature":
        _operation(candidate, "config.set")["parameters"][0]["schema"]["type"] = "integer"
    elif mutation == "result":
        probe["result_schema"] = "urn:beadhive:wire-schema:bh.hive-status:1"
    elif mutation == "projection":
        probe["surfaces"]["mcp"]["resource"] = "beadhive://probe/status"
    else:
        candidate["policy"]["catalog_role"] = "runtime dispatcher"

    assert any(diagnostic in error for error in catalog_compatibility_errors(old, candidate))


def test_hive_info_preserves_triplet_identity_without_a_derived_id() -> None:
    hive_info = _schema("factory-hive-info-v1.schema.json")
    embedded = _schema("factory-snapshot-v1.schema.json")["$defs"]["HiveInfo"]

    assert set(hive_info["properties"]) == {"prefix", "provider", "org", "repo", "kind"}
    assert "id" not in hive_info["properties"]
    assert embedded["properties"] == hive_info["properties"]
    assert embedded["required"] == hive_info["required"]


def test_compatibility_gate_allows_an_optional_result_property() -> None:
    old = {
        "type": "object",
        "required": ["id"],
        "additionalProperties": True,
        "properties": {"id": {"type": "string"}},
    }
    new = deepcopy(old)
    new["properties"]["detail"] = {"type": ["string", "null"]}

    assert compatibility_errors(old, new) == []


@pytest.mark.parametrize(
    "old_policy",
    [
        {"additionalProperties": False},
        {"unevaluatedProperties": False},
        {"not": {"required": ["forbidden"]}},
    ],
)
def test_optional_property_addition_requires_a_provably_open_old_object(
    old_policy: dict[str, object],
) -> None:
    old = {"type": "object", "properties": {"id": {"type": "string"}}, **old_policy}
    candidate = deepcopy(old)
    candidate["properties"]["detail"] = {"type": "string"}

    assert any(
        "optional property addition is not provably compatible" in error
        for error in compatibility_errors(old, candidate)
    )


@pytest.mark.parametrize(
    "members",
    [
        ["complete", "partial", "unavailable", "stale"],
        ["complete", "partial"],
    ],
)
def test_compatibility_gate_rejects_closed_union_membership_changes(members: list[str]) -> None:
    old = _schema("factory-snapshot-v1.schema.json")
    candidate = deepcopy(old)
    candidate["$defs"]["SourceCoverage"]["properties"]["state"]["enum"] = members

    errors = compatibility_errors(old, candidate)

    assert errors
    assert "closed-union members changed" in errors[0]


def test_compatibility_gate_rejects_removal_retyping_and_requiredness_changes() -> None:
    old = {
        "type": "object",
        "required": ["id"],
        "additionalProperties": True,
        "properties": {"id": {"type": "string"}, "detail": {"type": "string"}},
    }
    removed = deepcopy(old)
    del removed["properties"]["detail"]
    retyped = deepcopy(old)
    retyped["properties"]["detail"] = {"type": "integer"}
    required = deepcopy(old)
    required["required"].append("detail")

    assert any("property was removed" in error for error in compatibility_errors(old, removed))
    assert any("type changed" in error for error in compatibility_errors(old, retyped))
    assert any(
        "required properties changed" in error for error in compatibility_errors(old, required)
    )


def test_same_major_release_gate_rejects_not_constraint_mutation() -> None:
    """Review regression: valid JSON Schema keywords must never be silently ignored."""
    release = _latest_release()
    artifact_id = "urn:beadhive:wire-schema:factory.snapshot:1"
    old_artifact = release.artifacts[artifact_id]
    candidate_schema = deepcopy(old_artifact.schema)
    candidate_schema["not"] = {}
    fixtures = json.loads((WIRE / "conformance.json").read_text())
    valid_payload = next(
        case["input"] for case in fixtures["cases"] if case["name"] == "factory-snapshot-valid"
    )
    Draft202012Validator(old_artifact.schema).validate(valid_payload)
    assert list(Draft202012Validator(candidate_schema).iter_errors(valid_payload))
    candidate_artifact = replace(old_artifact, document=candidate_schema)
    candidate_artifacts = dict(release.artifacts)
    candidate_artifacts[artifact_id] = candidate_artifact
    candidate_release = replace(release, version="1.0.1", artifacts=candidate_artifacts)

    errors = compare_releases(release, candidate_release)

    assert any("unsupported compatibility keyword 'not' changed" in error for error in errors)


def test_compatibility_gate_rejects_unsupported_ref_sibling_constraint() -> None:
    old = _schema("factory-snapshot-v1.schema.json")
    candidate = deepcopy(old)
    # Draft 2020-12 evaluates this sibling together with the referenced FactoryCoverage schema.
    # The old checker resolved `$ref` first and silently dropped `not`, returning a false green.
    candidate["properties"]["coverage"]["not"] = {}

    errors = compatibility_errors(old, candidate)

    assert any("$.coverage: unsupported compatibility keyword 'not'" in error for error in errors)


def test_compatibility_gate_follows_unchanged_allof_ref_to_changed_definition() -> None:
    """Review regression: unchanged applicators must not hide changed referenced assertions."""
    old = {
        "$defs": {"guard": {"type": "object"}},
        "allOf": [{"$ref": "#/$defs/guard"}],
    }
    candidate = deepcopy(old)
    candidate["$defs"]["guard"] = {"not": {}}
    Draft202012Validator(old).validate({})
    assert list(Draft202012Validator(candidate).iter_errors({}))

    errors = compatibility_errors(old, candidate)

    assert any(
        "$.allOf[0]->$ref: unsupported compatibility keyword 'not' changed" in error
        for error in errors
    )


def test_compatibility_gate_follows_unchanged_dynamic_ref_to_changed_definition() -> None:
    """Review regression: dynamic resolution must not hide a changed definition assertion."""
    old = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {"guard": {"$dynamicAnchor": "guard", "type": "string"}},
        "$dynamicRef": "#guard",
    }
    candidate = deepcopy(old)
    candidate["$defs"]["guard"] = {"$dynamicAnchor": "guard", "type": "integer"}
    Draft202012Validator(old).validate("x")
    assert list(Draft202012Validator(candidate).iter_errors("x"))

    errors = compatibility_errors(old, candidate)

    assert any("$.$defs.guard: type changed" in error for error in errors)


@pytest.mark.parametrize("reference_keyword", ["$ref", "$dynamicRef", "$recursiveRef"])
def test_compatibility_gate_conservatively_compares_recursive_definition_targets(
    reference_keyword: str,
) -> None:
    old = {
        "$defs": {
            "guard": {
                "$anchor": "guard",
                "type": "string",
                "allOf": [{"$ref": "#/$defs/guard"}],
            }
        },
        reference_keyword: "#guard",
    }
    candidate = deepcopy(old)
    candidate["$defs"]["guard"]["type"] = "integer"

    assert any(
        "$.$defs.guard: type changed" in error for error in compatibility_errors(old, candidate)
    )


@pytest.mark.parametrize(
    ("keyword", "container"),
    [
        ("allOf", [{"$ref": "#/$defs/guard"}]),
        ("anyOf", [{"$ref": "#/$defs/guard"}]),
        ("oneOf", [{"$ref": "#/$defs/guard"}]),
        ("not", {"$ref": "#/$defs/guard"}),
        ("if", {"$ref": "#/$defs/guard"}),
        ("then", {"$ref": "#/$defs/guard"}),
        ("else", {"$ref": "#/$defs/guard"}),
        ("contains", {"$ref": "#/$defs/guard"}),
        ("dependentSchemas", {"flag": {"$ref": "#/$defs/guard"}}),
        ("additionalProperties", {"$ref": "#/$defs/guard"}),
    ],
)
def test_compatibility_gate_follows_refs_from_schema_applicators(
    keyword: str, container: object
) -> None:
    old = {"$defs": {"guard": {"type": "string"}}, keyword: container}
    candidate = deepcopy(old)
    candidate["$defs"]["guard"] = {"type": "integer"}

    assert any("type changed" in error for error in compatibility_errors(old, candidate))


@pytest.mark.parametrize(
    ("keyword", "constraint"),
    [
        ("allOf", [{"type": "object"}]),
        ("if", {"required": ["id"]}),
        ("unevaluatedProperties", False),
    ],
)
def test_compatibility_gate_fails_closed_for_other_unimplemented_keywords(
    keyword: str, constraint: object
) -> None:
    old = {"type": "object"}
    candidate = {"type": "object", keyword: constraint}

    assert any(
        f"unsupported compatibility keyword {keyword!r}" in error
        for error in compatibility_errors(old, candidate)
    )


NOT_MUTATIONS = [
    ("root-not", "$"),
    ("ref-sibling-not", "$.coverage"),
    ("allof-changed-def", "$.allOf[0]->$ref"),
    ("dynamicref-changed-def", "$.$defs.CompatGuard"),
]


def _not_mutation_baseline(schema: dict, mutation: str) -> dict:
    """Return the baseline factory-snapshot schema the ``not`` mutation is compared against."""
    schema = deepcopy(schema)
    if mutation in {"allof-changed-def", "dynamicref-changed-def"}:
        schema["$defs"]["CompatGuard"] = {"$dynamicAnchor": "compat-guard", "type": "object"}
        if mutation == "allof-changed-def":
            schema["allOf"] = [{"$ref": "#/$defs/CompatGuard"}]
        else:
            schema["$dynamicRef"] = "#compat-guard"
    return schema


def _not_mutation_candidate(baseline: dict, mutation: str) -> dict:
    schema = deepcopy(baseline)
    if mutation == "root-not":
        schema["not"] = {}
    elif mutation == "ref-sibling-not":
        schema["properties"]["coverage"]["not"] = {}
    elif mutation == "allof-changed-def":
        schema["$defs"]["CompatGuard"] = {"not": {}}
    else:
        schema["$defs"]["CompatGuard"] = {"$dynamicAnchor": "compat-guard", "not": {}}
    return schema


def _snapshot_fixtures_rejected(fixtures: dict) -> dict:
    """Every factory-snapshot conformance case is invalid once the candidate adds ``not``."""
    fixtures = deepcopy(fixtures)
    for case in fixtures["cases"]:
        if case["artifact_id"] == SNAPSHOT_ID:
            case["schema_valid"] = False
    return fixtures


@pytest.mark.parametrize(("mutation", "diagnostic_path"), NOT_MUTATIONS)
def test_same_major_release_comparison_reports_each_gate_not_mutation(
    mutation: str, diagnostic_path: str
) -> None:
    """The gate's ``not`` mutations, verdict and diagnostic, without a tree copy per case.

    These are the exact baseline and candidate schemas the former
    ``test_actual_gate_cli_rejects_same_major_not_mutations`` cases wrote to disk. Both still
    pass ``check_schema`` and the candidate's rewritten conformance fixtures still validate, so
    the gate would load both releases and exit 1 (incompatible), not 2 (invalid release), with
    this artifact-prefixed line. ``root-not`` still runs through ``run()`` below.
    """
    release = _latest_release()
    baseline_schema = _not_mutation_baseline(release.artifacts[SNAPSHOT_ID].schema, mutation)
    candidate_schema = _not_mutation_candidate(baseline_schema, mutation)
    Draft202012Validator.check_schema(baseline_schema)
    Draft202012Validator.check_schema(candidate_schema)
    baseline = _with_artifact(release, SNAPSHOT_ID, baseline_schema)
    candidate = _with_artifact(release, SNAPSHOT_ID, candidate_schema, version=NEXT_PATCH)
    fixtures = json.loads((WIRE / "conformance.json").read_text())
    _COMPAT._validate_fixtures(fixtures, LATEST, baseline.artifacts, WIRE / "conformance.json")
    candidate_fixtures = _snapshot_fixtures_rejected(fixtures)
    candidate_fixtures["release_version"] = NEXT_PATCH
    _COMPAT._validate_fixtures(
        candidate_fixtures, NEXT_PATCH, candidate.artifacts, WIRE / "conformance.json"
    )

    errors = compare_releases(baseline, candidate)

    assert (
        f"{SNAPSHOT_ID} {diagnostic_path}: unsupported compatibility keyword 'not' changed"
        in "\n".join(errors)
    ), errors


def test_actual_gate_cli_rejects_same_major_not_mutations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exercise run(), baseline loading, release validation, and the exit status together.

    The baseline is a plain directory read through ``FilesystemReader`` (no git) holding only
    the latest release; the real git-backed CLI path over the full tree is
    ``test_actual_gate_cli_allows_additive_catalog_operation``. The other ``not`` mutations are
    compared in memory by ``test_same_major_release_comparison_reports_each_gate_not_mutation``.
    """
    repo = tmp_path / "wire-gate-repo"
    wire = _minimal_wire_tree(repo)
    baseline = tmp_path / "wire-gate-baseline"
    shutil.copytree(repo, baseline)

    candidate_release = wire / f"v{NEXT_PATCH}"
    shutil.copytree(wire / f"v{LATEST}", candidate_release)
    _rewrite_json(candidate_release / "release.json", release_version=NEXT_PATCH)
    fixtures = _rewrite_json(candidate_release / "conformance.json", release_version=NEXT_PATCH)
    (candidate_release / "conformance.json").write_text(
        json.dumps(_snapshot_fixtures_rejected(fixtures), indent=2) + "\n"
    )
    index = json.loads((wire / "index.json").read_text())
    index["latest"] = NEXT_PATCH
    index["releases"].append(
        {"version": NEXT_PATCH, "major": _MAJOR, "manifest": f"v{NEXT_PATCH}/release.json"}
    )
    (wire / "index.json").write_text(json.dumps(index, indent=2) + "\n")

    schema_path = candidate_release / "factory-snapshot-v1.schema.json"
    schema = _not_mutation_candidate(json.loads(schema_path.read_text()), "root-not")
    schema_path.write_text(json.dumps(schema, indent=2) + "\n")

    status = _COMPAT.run(repo, "baseline", baseline_reader=FilesystemReader(baseline))
    result = capsys.readouterr()

    assert status == 1, result.out + result.err
    assert result.out == ""
    assert result.err.startswith("wire-schema-compat: incompatible change:\n")
    assert f"  - {SNAPSHOT_ID} $: unsupported compatibility keyword 'not' changed" in result.err
    assert "initial release validated" not in result.out
    assert (baseline / "docs/schemas/wire/index.json").read_bytes() != (
        repo / "docs/schemas/wire/index.json"
    ).read_bytes()


CATALOG_GATE_MUTATIONS = {
    "add": "",
    "remove": "$.operations[name='probe.health']: canonical operation was removed",
    "identity": "$.operations[name='probe.health']: canonical operation was removed",
    "signature": "$.operations[name='config.set'].parameters[0].schema.type: value changed",
    "result": "$.operations[name='probe.health'].result_schema: value changed",
    "projection": "$.operations[name='probe.health'].surfaces.mcp.resource: value changed",
    "policy": "$.policy.catalog_role: value changed",
}


def _mutate_gate_catalog(catalog: dict, mutation: str) -> str:
    """Apply one catalog gate mutation in place and return the diagnostic it must produce."""
    catalog["catalog_version"] = f"{_MAJOR}.{_MINOR + 1}.0"
    probe = _operation(catalog, "probe.health")
    if mutation == "add":
        added = deepcopy(probe)
        added["name"] = "probe.version"
        added["surfaces"]["mcp"]["resource"] = "beadhive://probe/version"
        catalog["operations"].append(added)
    elif mutation == "remove":
        catalog["operations"].remove(probe)
    elif mutation == "identity":
        probe["name"] = "probe.status"
    elif mutation == "signature":
        _operation(catalog, "config.set")["parameters"][0]["schema"]["type"] = "integer"
    elif mutation == "result":
        probe["result_schema"] = "urn:beadhive:wire-schema:bh.hive-status:1"
    elif mutation == "projection":
        probe["surfaces"]["mcp"]["resource"] = "beadhive://probe/status"
    else:
        assert mutation == "policy"
        catalog["policy"]["catalog_role"] = "runtime dispatcher"
    return CATALOG_GATE_MUTATIONS[mutation]


def _catalog_gate_candidate(
    tmp_path: Path, mutation: str, *, use_git: bool = False
) -> tuple[Path, Path | str, str]:
    """Build a candidate tree; the baseline is a git branch or, by default, a plain directory.

    The git case copies the full real wire tree (every supported release); the plain-directory
    case holds only the latest release, which is all the same-major catalog rules compare.
    """
    repo = tmp_path / f"catalog-gate-{mutation}"
    wire = repo / "docs" / "schemas" / "wire"
    baseline: Path | str = tmp_path / f"catalog-baseline-{mutation}"
    if use_git:
        shutil.copytree(ROOT / "docs" / "schemas" / "wire", wire)
        (repo / "scripts").mkdir()
        shutil.copy2(
            ROOT / "scripts" / "check_wire_schema_compat.py",
            repo / "scripts" / "check_wire_schema_compat.py",
        )
        _git(repo, "init", "-q")
        _git(repo, "config", "user.name", "Catalog Gate Test")
        _git(repo, "config", "user.email", "catalog-gate@example.invalid")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "immutable supported baseline")
        _git(repo, "branch", "baseline")
        baseline = _git(repo, "rev-parse", "baseline").stdout.strip()
    else:
        _minimal_wire_tree(repo)
        shutil.copytree(repo, baseline)

    candidate_release = wire / f"v{NEXT_PATCH}"
    shutil.copytree(wire / f"v{LATEST}", candidate_release)
    _rewrite_json(candidate_release / "release.json", release_version=NEXT_PATCH)
    _rewrite_json(candidate_release / "conformance.json", release_version=NEXT_PATCH)
    index = json.loads((wire / "index.json").read_text())
    index["latest"] = NEXT_PATCH
    index["releases"].append(
        {"version": NEXT_PATCH, "major": _MAJOR, "manifest": f"v{NEXT_PATCH}/release.json"}
    )
    (wire / "index.json").write_text(json.dumps(index, indent=2) + "\n")

    catalog_path = candidate_release / "operation-catalog-v1.json"
    catalog = json.loads(catalog_path.read_text())
    diagnostic = _mutate_gate_catalog(catalog, mutation)
    catalog_path.write_text(json.dumps(catalog, indent=2) + "\n")

    if use_git:
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", f"candidate catalog {mutation}")
    return repo, baseline, diagnostic


@pytest.mark.integration
def test_actual_gate_cli_allows_additive_catalog_operation(tmp_path: Path) -> None:
    repo, baseline, _diagnostic = _catalog_gate_candidate(tmp_path, "add", use_git=True)
    result = subprocess.run(
        [sys.executable, "scripts/check_wire_schema_compat.py"],
        cwd=repo,
        env={**os.environ, "BH_WIRE_SCHEMA_BASE_REF": "baseline"},
        check=False,
        capture_output=True,
        text=True,
    )

    assert baseline != _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"wire-schema-compat: {LATEST} -> {NEXT_PATCH} is fully compatible" in result.stdout


def test_actual_gate_cli_rejects_breaking_catalog_changes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One breaking catalog change through ``run()``: exit status 1 and the stderr report.

    The other five former cases (identity, signature, result, projection, policy) are compared
    in memory by ``test_same_major_release_comparison_reports_each_gate_catalog_mutation``.
    """
    repo, baseline, diagnostic = _catalog_gate_candidate(tmp_path, "remove")
    assert isinstance(baseline, Path)

    status = _COMPAT.run(repo, "baseline", baseline_reader=FilesystemReader(baseline))
    result = capsys.readouterr()

    assert (baseline / "docs/schemas/wire/index.json").read_bytes() != (
        repo / "docs/schemas/wire/index.json"
    ).read_bytes()
    assert status == 1, result.out + result.err
    assert result.out == ""
    assert result.err.startswith("wire-schema-compat: incompatible change:\n")
    assert f"  - {CATALOG_ID} {diagnostic}" in result.err


@pytest.mark.parametrize("mutation", [name for name in CATALOG_GATE_MUTATIONS if name != "add"])
def test_same_major_release_comparison_reports_each_gate_catalog_mutation(mutation: str) -> None:
    """The gate's breaking catalog mutations, verdict and diagnostic, without a tree copy.

    Each candidate catalog is the one the former ``run()`` case wrote (minor version bumped).
    It still validates against the release's catalog schema, so the gate would load it and exit
    1 (incompatible) rather than 2 (invalid release), and the release comparison reports the
    catalog URN with the rule's diagnostic. ``remove`` still runs through ``run()`` above.
    """
    release = _latest_release()
    candidate_catalog = deepcopy(release.artifacts[CATALOG_ID].document)
    diagnostic = _mutate_gate_catalog(candidate_catalog, mutation)
    catalog_schema = release.artifacts["urn:beadhive:wire-schema:operation-catalog:1"].schema
    assert not list(Draft202012Validator(catalog_schema).iter_errors(candidate_catalog))
    candidate = _with_artifact(release, CATALOG_ID, candidate_catalog, version=NEXT_PATCH)

    errors = compare_releases(release, candidate)

    assert any(error.startswith(f"{CATALOG_ID} {diagnostic}") for error in errors), errors


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def _rewrite_json(path: Path, **updates: object) -> dict:
    value = json.loads(path.read_text())
    value.update(updates)
    path.write_text(json.dumps(value, indent=2) + "\n")
    return value


def _host_push_draft_pair() -> tuple[dict, dict]:
    # The amendment is pinned to the v2.1.0 draft, where `push` is host.provision's LAST
    # parameter. Later minors append more optional parameters (bh-8nla1l's `allow_archive`), so
    # the latest catalog no longer models that draft.
    candidate = json.loads(
        (ROOT / "docs" / "schemas" / "wire" / "v2.1.0" / "operation-catalog-v1.json").read_text()
    )
    old = deepcopy(candidate)
    operation = _operation(old, "host.provision")
    operation["parameters"].pop()
    operation["surfaces"]["cli"]["parameters"].pop()
    return old, candidate


def test_approved_host_push_v2_draft_amendment() -> None:
    old, candidate = _host_push_draft_pair()
    assert _COMPAT._approved_host_push_draft(old, candidate)
    assert catalog_compatibility_errors(old, candidate) == []


@pytest.mark.parametrize(
    "mutation", ["required", "type", "privilege", "existing", "projection", "other", "policy"]
)
def test_host_push_draft_amendment_rejects_unapproved_edits(mutation: str) -> None:
    old, candidate = _host_push_draft_pair()
    operation = _operation(candidate, "host.provision")
    if mutation == "required":
        operation["parameters"][-1]["required"] = True
    elif mutation == "type":
        operation["parameters"][-1]["schema"]["type"] = "string"
    elif mutation == "privilege":
        operation["parameters"][-1]["privilege"] = "admin"
    elif mutation == "existing":
        operation["parameters"][0]["name"] = "changed"
    elif mutation == "projection":
        operation["surfaces"]["cli"]["parameters"][-1] = "publish"
    elif mutation == "other":
        _operation(candidate, "probe.health")["result_schema"] = "changed"
    else:
        candidate["policy"]["catalog_role"] = "changed"
    assert not _COMPAT._approved_host_push_draft(old, candidate)
    assert catalog_compatibility_errors(old, candidate)


@pytest.mark.parametrize(
    ("version", "path"),
    [
        ("2.0.0", "docs/schemas/wire/v2.0.0/operation-catalog-v1.json"),
        ("2.2.0", "docs/schemas/wire/v2.2.0/operation-catalog-v1.json"),
        ("2.1.0", "docs/schemas/wire/v2.1.0/config-v1.schema.json"),
    ],
)
def test_host_push_amendment_does_not_allow_other_release_files(version: str, path: str) -> None:
    old, candidate = _host_push_draft_pair()
    assert not _COMPAT._approved_host_push_file(version, Path(path), old, candidate)
    assert _COMPAT._approved_host_push_file(
        "2.1.0", Path("docs/schemas/wire/v2.1.0/operation-catalog-v1.json"), old, candidate
    )


def test_host_push_amendment_is_specific_to_catalog_v2() -> None:
    old, candidate = _host_push_draft_pair()
    old["catalog_version"] = candidate["catalog_version"] = "3.0.0"
    assert not _COMPAT._approved_host_push_draft(old, candidate)
    assert catalog_compatibility_errors(old, candidate)


def test_batched_git_reader_matches_per_file_git_show_on_this_repository() -> None:
    """The one real git-backed reader check: batching must not change a single byte.

    Every blob is checked against git's own object id for it, which git computes from the exact
    bytes, so one ``ls-tree`` proves every read without spawning ``git show`` per file (that was
    800-odd processes, bh-cxjk7). A few files are still compared with ``git show`` byte for byte.
    """
    assert _git(ROOT, "rev-parse", "--show-object-format").stdout.strip() == "sha1"
    listing = _git(ROOT, "ls-tree", "-r", "-z", "HEAD", "docs/schemas/wire").stdout
    blobs: dict[str, str] = {}
    for line in filter(None, listing.split("\0")):
        meta, name = line.split("\t", 1)
        _mode, kind, oid = meta.split()
        assert kind == "blob", line
        blobs[name] = oid
    names = list(blobs)
    assert len(names) > 100
    with _COMPAT.GitReader(ROOT, "HEAD") as reader:
        for name in [*names, *names[:5]]:  # repeats exercise the memoised path
            data = reader.read(Path(name))
            object_id = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            assert object_id == blobs[name], name
        for name in [*names[:3], *names[-2:]]:
            expected = subprocess.run(
                ["git", "show", f"HEAD:{name}"], cwd=ROOT, check=True, capture_output=True
            ).stdout
            assert reader.read(Path(name)) == expected, name
        with pytest.raises(OSError):
            reader.read(Path("docs/schemas/wire/does-not-exist.json"))


def _one_byte_variant(raw: bytes, old: bytes, new: bytes) -> bytes:
    variant = raw.replace(old, new, 1)
    assert len(variant) == len(raw)
    assert sum(left != right for left, right in zip(raw, variant, strict=True)) == 1
    return variant


def test_schema_check_reuse_is_keyed_by_exact_bytes_and_never_passes_an_invalid_schema(
    tmp_path: Path,
) -> None:
    """The gate reuses a passed ``check_schema`` only for byte-identical schema content."""
    wire = _minimal_wire_tree(tmp_path)
    path = wire / f"v{LATEST}" / "factory-hive-info-v1.schema.json"
    reader = FilesystemReader(tmp_path)
    valid = path.read_bytes()
    retitled = _one_byte_variant(valid, b"HiveInfo v1", b"HiveInfo v2")
    invalid = _one_byte_variant(valid, b'"type": "object"', b'"type": "objecx"')
    cache = _COMPAT._VALID_SCHEMA_CONTENT

    assert load_repository(reader).latest.version == LATEST
    assert valid in cache

    # A valid schema one byte away is checked and remembered under its own bytes.
    path.write_bytes(retitled)
    assert load_repository(reader).latest.version == LATEST
    assert {valid, retitled} <= cache

    # An invalid schema one byte away from a remembered pass is refused, every time it is read.
    path.write_bytes(invalid)
    for _attempt in range(3):
        with pytest.raises(SchemaError, match="objecx"):
            load_repository(reader)
        assert invalid not in cache

    # The same holds for invalid content the process has never seen pass.
    unseen = b'{"$schema": "https://json-schema.org/draft/2020-12/schema", "minLength": -40}'
    assert unseen not in cache
    for _attempt in range(3):
        with pytest.raises(SchemaError):
            _COMPAT._check_schema(unseen, json.loads(unseen))
        assert unseen not in cache


def test_catalog_validation_reuse_is_keyed_by_both_exact_bytes_and_never_passes_an_invalid_catalog(
    tmp_path: Path,
) -> None:
    """The gate reuses a catalog-data pass only for the same schema and catalog bytes."""
    release = _minimal_wire_tree(tmp_path) / f"v{LATEST}"
    catalog_path = release / "operation-catalog-v1.json"
    schema_path = release / "operation-catalog-v1.schema.json"
    reader = FilesystemReader(tmp_path)
    catalog = catalog_path.read_bytes()
    schema = schema_path.read_bytes()
    # One byte each: the catalog breaks its schema's `format_version` const, and the schema
    # stops accepting the `fine` granularity mode that hundreds of catalog operations use.
    broken_catalog = _one_byte_variant(catalog, b'"format_version": 1', b'"format_version": 2')
    tightened_schema = _one_byte_variant(schema, b'["fine", "coarse"', b'["fino", "coarse"')
    cache = _COMPAT._VALID_CATALOG_CONTENT

    assert load_repository(reader).latest.version == LATEST
    assert (schema, catalog) in cache

    # A catalog one byte away from a remembered pass is validated again and refused every time.
    catalog_path.write_bytes(broken_catalog)
    for _attempt in range(3):
        with pytest.raises(ValueError, match=r"operation-catalog-v1\.json \$\.format_version"):
            load_repository(reader)
        assert all(key[1] != broken_catalog for key in cache)

    # The remembered catalog bytes under a schema one byte away are validated again and refused.
    catalog_path.write_bytes(catalog)
    schema_path.write_bytes(tightened_schema)
    for _attempt in range(3):
        with pytest.raises(ValueError, match=r"operation-catalog-v1\.json \$\.operations\["):
            load_repository(reader)
        assert (tightened_schema, catalog) not in cache

    # Restoring both bytes restores the pass.
    schema_path.write_bytes(schema)
    assert load_repository(reader).latest.version == LATEST
