"""The bh-plugin/1 contract in the wire release (bh-id160a).

Wire 2.39.0 publishes the ``plugin-protocol:1`` message schema, the per-port payload artifacts
(``port.worktree-manager:1`` generated from the frozen dataclasses; ``bdlg-evidence:1`` and
``bh-judge:1`` promoted from their packaged schemas) and an optional ``runtime`` member in
``plugin-manifest:1``. These tests hold the published bytes to the code they describe.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import sys
from copy import deepcopy
from pathlib import Path, PurePath
from typing import Any, Protocol, TypeVar, runtime_checkable

import pytest
from jsonschema import Draft202012Validator

from beadhive.kernel.plugins import (
    BuiltInManifestSource,
    DiagnosticCode,
    ManifestDocument,
    ManifestProvenance,
    discover_plugins,
)
from beadhive.kernel.plugins.contracts import PluginRuntime
from beadhive_worktrees.domain import (
    BindingGap,
    WorktreeHandle,
    WorktreeManagerCapabilities,
    WorktreeManagerError,
    WorktreeRemoved,
    WorktreeSpec,
)
from beadlog_sources.contracts import ChoiceQuery, Judgment, ScoreQuery
from beadlog_sources.evidence import Artifact, ReaderHeader, evidence_schema
from beadlog_sources.judges import (
    choice_request,
    judge_schema,
    judgment_response,
    score_request,
)
from beadlog_sources.testing import evidence as ev

ROOT = Path(__file__).resolve().parents[1]
WIRE = ROOT / "docs" / "schemas" / "wire"
RELEASE = WIRE / "v2.39.0"
MANIFEST_ID = "urn:beadhive:wire-schema:plugin-manifest:1"


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


GEN = _script("generate_plugin_wire_schemas")
COMPAT = _script("check_wire_schema_compat")


def _schema(name: str) -> dict[str, Any]:
    return json.loads((RELEASE / name).read_text(encoding="utf-8"))


def _definition(schema: dict[str, Any], name: str) -> Draft202012Validator:
    """A validator for one ``$defs`` entry, resolving its local references."""
    return Draft202012Validator({"$defs": schema["$defs"], "$ref": f"#/$defs/{name}"})


def _wire(value: Any) -> Any:
    """The generic JSON form of a frozen payload dataclass, as a codec emits it."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {item.name: _wire(getattr(value, item.name)) for item in dataclasses.fields(value)}
    if isinstance(value, PurePath):
        return str(value)
    if isinstance(value, tuple | list):
        return [_wire(item) for item in value]
    if isinstance(value, dict):
        return {key: _wire(item) for key, item in value.items()}
    return value


# -- generated port payloads -----------------------------------------------------------------


def test_generated_port_payload_schemas_match_the_dataclasses() -> None:
    """The checked-in artifacts are byte-identical to what the code generates today."""
    assert GEN.problems() == []


def test_worktree_manager_schema_names_exactly_the_port_methods_and_dataclass_fields() -> None:
    schema = _schema("port-worktree-manager-v1.schema.json")
    defs = schema["$defs"]

    methods = [branch["properties"]["method"]["const"] for branch in schema["oneOf"]]
    assert methods == ["create", "attach", "remove"]
    assert {f"{method}.{part}" for method in methods for part in ("params", "result")} <= set(defs)
    assert {branch["properties"]["capability"]["const"] for branch in schema["oneOf"]} == {
        "worktree.manager@1"
    }

    for cls in (WorktreeSpec, WorktreeHandle, WorktreeRemoved, BindingGap):
        fields = dataclasses.fields(cls)
        definition = defs[cls.__name__]
        assert list(definition["properties"]) == sorted(item.name for item in fields)
        assert definition["required"] == [
            item.name
            for item in fields
            if item.default is dataclasses.MISSING and item.default_factory is dataclasses.MISSING
        ]
        assert definition["additionalProperties"] is False

    # The constant attributes are the Protocol's properties, typed by the capabilities dataclass.
    attribute_names = GEN.port_attribute_names(GEN.ports()[0])
    assert attribute_names == ["binds", "remove_releases_bindings"]
    assert sorted(defs["WorktreeManagerCapabilities"]["properties"]) == attribute_names
    assert defs["attributes"] == {"$ref": "#/$defs/WorktreeManagerCapabilities"}
    assert defs["error.WorktreeManagerError"]["properties"]["fields"]["required"] == [
        "path",
        "returncode",
    ]


def test_real_worktree_manager_payloads_validate_against_the_published_schema() -> None:
    schema = _schema("port-worktree-manager-v1.schema.json")
    spec = WorktreeSpec(Path("/repo"), "wt/bead/issue/ab-1", Path("/wt/ab-1"), "main", "ab-1")
    handle = WorktreeHandle.of(spec).with_binding("herdr", "w4")
    removed = WorktreeRemoved(handle, (BindingGap("herdr", "release", "server down", "x"),))
    root = Draft202012Validator(schema)

    for method, args in (
        ("create", {"spec": _wire(spec)}),
        ("attach", {"spec": _wire(spec)}),
        ("remove", {"handle": _wire(handle), "force": False}),
    ):
        root.validate({"capability": "worktree.manager@1", "method": method, "args": args})
    _definition(schema, "create.result").validate(_wire(handle))
    _definition(schema, "remove.result").validate(_wire(removed))
    _definition(schema, "attributes").validate(_wire(WorktreeManagerCapabilities(("herdr",), True)))

    error = WorktreeManagerError(Path("/wt/ab-1"), 255, "fatal: exists")
    fields = {name: _wire(getattr(error, name)) for name in ("path", "returncode", "error")}
    _definition(schema, "error.WorktreeManagerError").validate(
        {"kind": "WorktreeManagerError", "fields": fields}
    )

    # Members with a dataclass default may be omitted; required ones may not.
    root.validate(
        {
            "capability": "worktree.manager@1",
            "method": "create",
            "args": {"spec": {"main": "/repo", "branch": "b", "path": "/wt/b"}},
        }
    )
    assert list(
        root.iter_errors(
            {"capability": "worktree.manager@1", "method": "create", "args": {"spec": {}}}
        )
    )


SpecT = TypeVar("SpecT")


@dataclasses.dataclass(frozen=True)
class _Spec:
    root: Path
    labels: tuple[str, ...]
    owner: str | None = None
    extra: dict[str, int] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class _Caps:
    fast: bool = False


@runtime_checkable
class _Port(Protocol[SpecT]):
    @property
    def fast(self) -> bool: ...

    def run(self, spec: SpecT, dry: bool = False) -> SpecT: ...


class _PortError(RuntimeError):
    def __init__(self, code: int, detail: str = "") -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def test_the_generator_derives_methods_fields_defaults_and_errors_from_the_code() -> None:
    port = GEN.Port("example.port", 2, _Port, {SpecT: _Spec}, _Caps, (_PortError,))
    schema = GEN.render_port(port)

    assert schema["$id"] == "urn:beadhive:wire-schema:port.example-port:2"
    assert port.path == "port-example-port-v2.schema.json"
    defs = schema["$defs"]
    assert defs["_Spec"] == {
        "type": "object",
        "additionalProperties": False,
        "required": ["root", "labels"],
        "properties": {
            "root": {"$ref": "#/$defs/Path"},
            "labels": {"type": "array", "items": {"type": "string"}},
            "owner": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
            "extra": {
                "type": "object",
                "additionalProperties": {"type": "integer"},
                "default": {},
            },
        },
    }
    assert defs["run.params"]["required"] == ["spec"]
    assert defs["run.params"]["properties"]["dry"] == {"type": "boolean", "default": False}
    assert defs["run.result"] == {"$ref": "#/$defs/_Spec"}
    assert defs["error._PortError"]["properties"]["fields"]["required"] == ["code"]
    assert [branch["properties"]["method"]["const"] for branch in schema["oneOf"]] == ["run"]


def test_the_generator_refuses_a_type_it_cannot_publish() -> None:
    @dataclasses.dataclass(frozen=True)
    class Opaque:
        value: object

    port = GEN.Port("example.port", 1, _Port, {SpecT: Opaque}, _Caps, ())
    with pytest.raises(TypeError, match="no wire form"):
        GEN.render_port(port)


@runtime_checkable
class _VariadicPort(Protocol[SpecT]):
    @property
    def fast(self) -> bool: ...

    def run(self, spec: SpecT, *more: SpecT) -> SpecT: ...


@runtime_checkable
class _KeywordsPort(Protocol[SpecT]):
    @property
    def fast(self) -> bool: ...

    def run(self, spec: SpecT, **options: str) -> SpecT: ...


@runtime_checkable
class _UnannotatedPort(Protocol[SpecT]):
    @property
    def fast(self) -> bool: ...

    def run(self, spec: SpecT, dry) -> SpecT: ...  # type: ignore[no-untyped-def]


@runtime_checkable
class _NoReturnPort(Protocol[SpecT]):
    @property
    def fast(self) -> bool: ...

    def run(self, spec: SpecT): ...  # type: ignore[no-untyped-def]


@runtime_checkable
class _ExtraPropertyPort(Protocol[SpecT]):
    @property
    def fast(self) -> bool: ...

    @property
    def slow(self) -> bool: ...

    def run(self, spec: SpecT) -> SpecT: ...


@pytest.mark.parametrize(
    ("protocol", "message"),
    [
        (_VariadicPort, "variadic parameter 'more' has no wire form"),
        (_KeywordsPort, "variadic parameter 'options' has no wire form"),
        (_UnannotatedPort, "parameter 'dry' is unannotated"),
        (_NoReturnPort, "the return type is unannotated"),
        (_ExtraPropertyPort, "differ from the fields of _Caps"),
    ],
)
def test_the_generator_refuses_a_signature_it_cannot_publish(protocol: type, message: str) -> None:
    port = GEN.Port("example.port", 1, protocol, {SpecT: _Spec}, _Caps, ())
    with pytest.raises(TypeError, match=message):
        GEN.render_port(port)


def test_the_generator_refuses_an_unstable_default_factory() -> None:
    @dataclasses.dataclass(frozen=True)
    class Stamped:
        tags: tuple[str, ...] = dataclasses.field(default_factory=lambda: ("now",))

    port = GEN.Port("example.port", 1, _Port, {SpecT: Stamped}, _Caps, ())
    with pytest.raises(TypeError, match="default_factory must make an empty container"):
        GEN.render_port(port)


# -- promoted packaged schemas -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "packaged"),
    [("bdlg-evidence-v1.schema.json", evidence_schema), ("bh-judge-v1.schema.json", judge_schema)],
)
def test_promoted_schemas_are_the_packaged_schemas_under_a_wire_id(name, packaged) -> None:
    wire = _schema(name)
    source = packaged()
    assert wire["$id"] == f"urn:beadhive:wire-schema:{name.removesuffix('-v1.schema.json')}:1"
    assert source["$id"].startswith("urn:beadhive:schema:")
    assert {**wire, "$id": None} == {**source, "$id": None}


def test_the_evidence_schema_matches_the_reader_dataclasses() -> None:
    defs = _schema("bdlg-evidence-v1.schema.json")["$defs"]
    artifact_fields = {item.name for item in dataclasses.fields(Artifact)}
    header_fields = {item.name for item in dataclasses.fields(ReaderHeader)}
    assert set(defs["artifact"]["properties"]) == artifact_fields | {"type", "id"}
    assert set(defs["header"]["properties"]) == header_fields | {"type", "schema"}

    validator = Draft202012Validator(_schema("bdlg-evidence-v1.schema.json"))
    record = ev.change(paths=["a.py"], trailers={"Refs": ["bh-1"]})
    validator.validate(record.to_json())
    validator.validate(ReaderHeader("git", "3", {"merge_body": True}, {"sha": "abc"}).to_json())


def test_the_judge_schema_matches_the_judgment_dataclasses() -> None:
    defs = _schema("bh-judge-v1.schema.json")["$defs"]
    envelope = {"schema", "type", "kind", "model"}
    choice = {item.name for item in dataclasses.fields(ChoiceQuery)}
    score = {item.name for item in dataclasses.fields(ScoreQuery)}
    assert set(defs["choice_request"]["properties"]) == choice | envelope
    assert set(defs["score_request"]["properties"]) == score | envelope
    # A response carries the engine's answer; confidence, option_count and fallback are host-side.
    host_side = {"confidence", "option_count", "fallback"}
    judgment = {item.name for item in dataclasses.fields(Judgment)} - host_side
    assert set(defs["response"]["properties"]) == judgment | {"schema", "type"}

    validator = Draft202012Validator(_schema("bh-judge-v1.schema.json"))
    validator.validate(choice_request(ChoiceQuery("q", {"a": "A", "b": "B"}), model=None))
    validator.validate(score_request(ScoreQuery("q", ("best", "worst")), model="m"))
    validator.validate(
        judgment_response(Judgment("a", {"a": 0.9, "b": 0.1}, 0.8, 2, "r", "e", "1"))
    )


# -- the protocol --------------------------------------------------------------------------------


def test_protocol_schema_accepts_the_prototype_message_shapes() -> None:
    schema = _schema("plugin-protocol-v1.schema.json")
    messages = Draft202012Validator(schema)
    initialize = {
        "protocol": "bh-plugin/1",
        "plugin_id": "spike-worktree-native",
        "plugin_version": "0.1.0",
        "manifest_sha256": "0" * 64,
        "serves": {
            "capabilities": [
                {
                    "capability": "worktree.manager@1",
                    "methods": ["attach", "create", "remove"],
                    "attributes": {"binds": [], "remove_releases_bindings": False},
                }
            ],
            "readers": [{"name": "docs", "version": "1", "categories": ["design-record"]}],
            "subscriptions": ["spike-worktree-native.note-created"],
        },
    }
    _definition(schema, "InitializeResult").validate(initialize)
    _definition(schema, "CallResult").validate({"value": {"identity": "x"}})
    _definition(schema, "ReadResult").validate({"count": 134})
    for message in (
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "shutdown"},
        {"jsonrpc": "2.0", "id": 2, "result": None},
        {"jsonrpc": "2.0", "id": 3, "result": initialize},
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "reader/read",
            "params": {"reader": "docs", "root": "/repo", "options": {}, "batch": 256},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "lifecycle/deliver",
            "params": {
                "subscription_id": "spike-worktree-native.note-created",
                "event": "worktree.created",
                "context": {"hive_id": "bh", "worktree_id": "ab-1", "correlation_id": "c"},
            },
        },
        {"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": 4}},
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "bad json"}},
    ):
        messages.validate(message)
    for invalid in (
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocol": "bh-plugin/2"}},
        {"jsonrpc": "2.0", "id": 1, "method": "capability/call", "params": {"capability": "x"}},
        {"jsonrpc": "1.0", "id": 1, "result": {}},
        {"jsonrpc": "2.0", "method": "$/cancel", "params": {}},
    ):
        assert list(messages.iter_errors(invalid)), invalid


# -- the manifest runtime member ---------------------------------------------------------------


def _manifests() -> list[Path]:
    return sorted((ROOT / "src" / "beadhive" / "kernel" / "plugins" / "manifests").glob("*.json"))


def test_existing_manifests_stay_valid_under_the_new_manifest_schema() -> None:
    validator = Draft202012Validator(_schema("plugin-manifest-v1.schema.json"))
    manifests = _manifests()
    assert len(manifests) >= 7  # pants removed (bh-l9c12c)
    for path in manifests:
        validator.validate(json.loads(path.read_text(encoding="utf-8")))
    old = json.loads((WIRE / "v2.38.0" / "conformance.json").read_text(encoding="utf-8"))
    for case in old["cases"]:
        if case["artifact_id"] == MANIFEST_ID:
            assert (not list(validator.iter_errors(case["input"]))) is case["schema_valid"]


def _case(name: str) -> dict[str, Any]:
    document = json.loads((RELEASE / "conformance.json").read_text(encoding="utf-8"))
    return deepcopy(next(case["input"] for case in document["cases"] if case["name"] == name))


def _discover(manifest: dict[str, Any]):
    payload = json.dumps(manifest, sort_keys=True).encode()
    source = BuiltInManifestSource(
        (ManifestDocument(ManifestProvenance("built-in", "conformance.json"), payload),)
    )
    return discover_plugins(
        [source],
        config=None,
        beadhive_version="0.15.1",
        kernel_version="1.0.0",
        host_executables={"repowise": "1.1.0"},
    )


def test_the_kernel_parser_reads_the_runtime_member_the_schema_publishes() -> None:
    result = _discover(_case("plugin-manifest-runtime-valid"))
    assert result.errors == ()
    assert result.plugins[0].manifest.runtime == PluginRuntime("bh-plugin/1", "repowise-bh-plugin")
    assert _discover(_case("plugin-manifest-valid")).plugins[0].manifest.runtime is None


@pytest.mark.parametrize(
    "runtime",
    [
        {"protocol": "bh-plugin/1", "executable": "python -m repowise_plugin"},
        {"protocol": "bh-plugin/1", "executable": "../bin/plugin"},
        {"protocol": "mcp/1", "executable": "plugin"},
        {"protocol": "bh-plugin/1"},
        {"protocol": "bh-plugin/1", "executable": "plugin", "argv": ["--serve"]},
    ],
)
def test_schema_and_kernel_parser_both_refuse_a_bad_runtime(runtime: dict[str, Any]) -> None:
    manifest = _case("plugin-manifest-valid")
    manifest["runtime"] = runtime
    assert list(
        Draft202012Validator(_schema("plugin-manifest-v1.schema.json")).iter_errors(manifest)
    )
    result = _discover(manifest)
    assert result.plugins == ()
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        DiagnosticCode.INVALID_MANIFEST
    ]
    assert "$.runtime" in result.diagnostics[0].detail


def _manifest_pair() -> tuple[dict[str, Any], dict[str, Any]]:
    old = json.loads((WIRE / "v2.38.0" / "plugin-manifest-v1.schema.json").read_text())
    return old, _schema("plugin-manifest-v1.schema.json")


def test_the_compat_gate_admits_exactly_the_approved_runtime_member() -> None:
    old, new = _manifest_pair()
    assert set(new["properties"]) - set(old["properties"]) == {"runtime"}
    assert COMPAT.compatibility_errors(old, new) != []  # the generic rule still refuses it
    approved = COMPAT._without_approved_manifest_runtime(MANIFEST_ID, old, new)
    assert COMPAT.compatibility_errors(old, approved) == []
    # Once published, later releases compare the member normally.
    assert COMPAT._without_approved_manifest_runtime(MANIFEST_ID, new, new) is new


@pytest.mark.parametrize("mutation", ["required", "pattern", "member", "other-artifact"])
def test_the_compat_gate_refuses_any_other_runtime_member(mutation: str) -> None:
    old, new = _manifest_pair()
    artifact_id = MANIFEST_ID
    if mutation == "required":
        new["required"].append("runtime")
    elif mutation == "pattern":
        new["properties"]["runtime"]["properties"]["executable"]["pattern"] = ".*"
    elif mutation == "member":
        new["properties"]["runtime"]["properties"]["argv"] = {"type": "array"}
    else:
        artifact_id = "urn:beadhive:wire-schema:factory.snapshot:1"
    candidate = COMPAT._without_approved_manifest_runtime(artifact_id, old, new)
    assert COMPAT.compatibility_errors(old, candidate) != []
