#!/usr/bin/env python3
"""Generate or check the bh-plugin/1 payload artifacts of the latest wire release (bh-id160a).

bh-plugin/1 (docs/schemas/wire/README.md, "bh-plugin/1") publishes one payload artifact per
capability port major beside the protocol schema. This script owns two kinds of them:

* **Generated port payloads.** ``port.<capability>:<major>`` is derived from the code, never
  written by hand: the method names and parameter names come from the port's runtime-checkable
  ``Protocol``, its type variables are bound to the frozen dataclasses the in-process provider
  uses, and each dataclass becomes a closed object whose required members are the fields
  without a default. Typed port errors come from the exception's ``__init__`` signature. A
  change to any of those types or signatures changes the rendered bytes, so ``--check`` (and
  ``tests/test_plugin_wire_schemas.py``) fails until a wire release carries the new shape.
* **Promoted packaged schemas.** ``bdlg-evidence:1`` (reader output) and ``bh-judge:1`` (the
  reverse ``host/judge`` envelope) already ship as packaged schemas in ``beadlog_sources``.
  The wire copy is that document with only its ``$id`` replaced by the wire URN.

Without ``--check`` the artifacts are written into the release ``index.json`` names as latest
and registered in its ``release.json``. Run it only while that release is unpublished on this
branch: ``just wire-schema-compat`` rejects any in-place edit of a published release.
"""

from __future__ import annotations

import argparse
import collections.abc
import dataclasses
import inspect
import json
import sys
import types
import typing
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path, PurePath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WIRE = ROOT / "docs" / "schemas" / "wire"
SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"
WIRE_PREFIX = "urn:beadhive:wire-schema:"
PROTOCOL = "bh-plugin/1"
PATH_DEF = "Path"
BASE64_PATTERN = "^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$"


@dataclass(frozen=True)
class Port:
    """One capability port major whose payloads cross bh-plugin/1 ``capability/call``.

    ``protocol`` is the runtime-checkable port ``Protocol``; ``bindings`` binds its type
    variables to the concrete frozen dataclasses; ``attributes`` is the dataclass of the
    constant port attributes reported by ``initialize``; ``errors`` the typed port errors.
    ``refinements`` adds JSON Schema keywords to a named payload definition, for a wire rule the
    dataclass cannot carry (bh-352g4t: a worktree spec whose path is in bytes form must name its
    identity).
    """

    capability: str
    api_version: int
    protocol: type
    bindings: Mapping[Any, type]
    attributes: type
    errors: tuple[type[BaseException], ...]
    refinements: Mapping[str, Mapping[str, Any]] = dataclasses.field(default_factory=dict)

    @property
    def ref(self) -> str:
        return f"{self.capability}@{self.api_version}"

    @property
    def slug(self) -> str:
        return self.capability.replace(".", "-")

    @property
    def artifact_id(self) -> str:
        return f"{WIRE_PREFIX}port.{self.slug}:{self.api_version}"

    @property
    def path(self) -> str:
        return f"port-{self.slug}-v{self.api_version}.schema.json"


@dataclass(frozen=True)
class Promoted:
    """A packaged schema republished in the wire release under a wire URN."""

    name: str
    api_version: int
    package: str
    resource: str

    @property
    def artifact_id(self) -> str:
        return f"{WIRE_PREFIX}{self.name}:{self.api_version}"

    @property
    def path(self) -> str:
        return f"{self.name}-v{self.api_version}.schema.json"

    def packaged(self) -> dict[str, Any]:
        text = (resources.files(self.package) / self.resource).read_text(encoding="utf-8")
        document: dict[str, Any] = json.loads(text)
        return document


def ports() -> tuple[Port, ...]:
    """Every port whose payload artifact is generated. Imports stay local to the generator."""
    from beadhive_plugins.worktree_slots import (
        WORKTREE_MANAGER,
        HandleT,
        RemovedT_co,
        SpecT_contra,
        WorktreeManager,
    )
    from beadhive_worktrees.domain import (
        WorktreeHandle,
        WorktreeManagerCapabilities,
        WorktreeManagerError,
        WorktreeRemoved,
        WorktreeSpec,
    )

    return (
        Port(
            capability=WORKTREE_MANAGER.capability_id,
            api_version=WORKTREE_MANAGER.api_version,
            protocol=WorktreeManager,
            bindings={
                SpecT_contra: WorktreeSpec,
                HandleT: WorktreeHandle,
                RemovedT_co: WorktreeRemoved,
            },
            attributes=WorktreeManagerCapabilities,
            errors=(WorktreeManagerError,),
            refinements={"WorktreeSpec": SPEC_IDENTITY_FOR_BYTES_PATH},
        ),
    )


#: WorktreeHandle.of(spec) derives an empty identity from the path's name. A path in bytes
#: form is not valid UTF-8, so neither is that name, and the handle would have no wire form
#: after the worktree already exists. The spec must therefore name its identity (bh-352g4t).
SPEC_IDENTITY_FOR_BYTES_PATH: Mapping[str, Any] = {
    "description": (
        "When `path` is in bytes form (not valid UTF-8), `identity` must be non-empty: the "
        "handle would otherwise derive it from the path's name, which has no wire form. A "
        "receiver refuses such a spec with -32602 before running the provider."
    ),
    "if": {"required": ["path"], "properties": {"path": {"type": "object"}}},
    "then": {"required": ["identity"], "properties": {"identity": {"minLength": 1}}},
}


PROMOTED = (
    Promoted("bdlg-evidence", 1, "beadlog_sources", "schemas/bdlg-evidence-v1.schema.json"),
    Promoted("bh-judge", 1, "beadlog_sources", "schemas/bh-judge-v1.schema.json"),
)


# -- type to JSON Schema ---------------------------------------------------------------------


def path_schema() -> dict[str, Any]:
    """``Path`` in a port payload: the non-UTF-8 escape of plugin-protocol:1 (bh-352g4t).

    A port artifact is self-contained, so it carries its own copy of the protocol's
    ``$defs/Path``; ``tests/test_plugin_conformance.py`` holds the two equal.
    """
    return {
        "description": (
            "A filesystem path (the non-UTF-8 escape, bh-352g4t). Take the path's OS bytes: the "
            "raw bytes on POSIX, the WTF-8 form of the UTF-16 path on Windows. When they are "
            'valid UTF-8 the path is that JSON string; only otherwise is it {"bytes": <canonical '
            "padded RFC 4648 base64 of the bytes>}. The form is canonical: a receiver refuses a "
            "bytes form whose bytes are valid UTF-8, an empty path and a path containing NUL with "
            "-32602. A string never carries a lone surrogate escape (Python's surrogateescape "
            "form); that is what the bytes form is for."
        ),
        "anyOf": [
            {"type": "string", "minLength": 1},
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["bytes"],
                "properties": {
                    "bytes": {
                        "type": "string",
                        "minLength": 4,
                        "pattern": BASE64_PATTERN,
                        "contentEncoding": "base64",
                    }
                },
            },
        ],
    }


class _Defs:
    """Collects ``$defs`` while converting, refusing two different shapes under one name."""

    def __init__(self) -> None:
        self.entries: dict[str, dict[str, Any]] = {}

    def add(self, name: str, schema: dict[str, Any]) -> dict[str, Any]:
        existing = self.entries.setdefault(name, schema)
        if existing != schema:
            raise ValueError(f"two different payload shapes are both named {name!r}")
        return {"$ref": f"#/$defs/{name}"}


def _json_default(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_json_default(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): _json_default(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"default {value!r} has no JSON form")


def _schema_for(annotation: Any, defs: _Defs, bindings: Mapping[Any, type]) -> dict[str, Any]:
    annotation = bindings.get(annotation, annotation)
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if annotation is Any:
        return {}
    if annotation is type(None):
        return {"type": "null"}
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}
    if annotation is str:
        return {"type": "string"}
    if isinstance(annotation, type) and issubclass(annotation, PurePath):
        return defs.add(PATH_DEF, path_schema())
    if origin in (typing.Union, types.UnionType):
        return {"anyOf": [_schema_for(arg, defs, bindings) for arg in args]}
    if origin is tuple and len(args) == 2 and args[1] is Ellipsis:
        return {"type": "array", "items": _schema_for(args[0], defs, bindings)}
    if origin in (dict, collections.abc.Mapping) and len(args) == 2:
        if args[0] is not str:
            raise TypeError(f"{annotation!r}: object keys must be str")
        return {"type": "object", "additionalProperties": _schema_for(args[1], defs, bindings)}
    if dataclasses.is_dataclass(annotation) and isinstance(annotation, type):
        return defs.add(annotation.__name__, _dataclass_schema(annotation, defs, bindings))
    raise TypeError(f"no wire form for annotation {annotation!r}")


def _object(
    members: list[tuple[str, Any, Any]], defs: _Defs, bindings: Mapping[Any, type]
) -> dict[str, Any]:
    """A closed object from ``(name, annotation, default or inspect.Parameter.empty)``."""
    properties: dict[str, Any] = {}
    required: list[str] = []
    for name, annotation, default in members:
        schema = dict(_schema_for(annotation, defs, bindings))
        if default is inspect.Parameter.empty:
            required.append(name)
        else:
            schema["default"] = _json_default(default)
        properties[name] = schema
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }


def _dataclass_schema(cls: type, defs: _Defs, bindings: Mapping[Any, type]) -> dict[str, Any]:
    hints = typing.get_type_hints(cls)
    members: list[tuple[str, Any, Any]] = []
    for item in dataclasses.fields(cls):
        default: Any = inspect.Parameter.empty
        if item.default is not dataclasses.MISSING:
            default = item.default
        elif item.default_factory is not dataclasses.MISSING:
            default = item.default_factory()
            # A factory is published as the value it makes; only an empty container is stable
            # enough for --check not to flap (a clock, counter or random factory would).
            if not isinstance(default, (dict, list, tuple, set, frozenset)) or default:
                raise TypeError(
                    f"{cls.__qualname__}.{item.name}: default_factory must make an empty "
                    f"container to be published, not {default!r}"
                )
        members.append((item.name, hints[item.name], default))
    return _object(members, defs, bindings)


def _signature_members(function: Callable[..., Any]) -> list[tuple[str, Any, Any]]:
    """``(name, annotation, default)`` of every named parameter; refuses what has no wire form."""
    hints = typing.get_type_hints(function)
    members: list[tuple[str, Any, Any]] = []
    for name, parameter in inspect.signature(function).parameters.items():
        if name == "self":
            continue
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            raise TypeError(
                f"{function.__qualname__}: variadic parameter {name!r} has no wire form"
            )
        if name not in hints:
            raise TypeError(f"{function.__qualname__}: parameter {name!r} is unannotated")
        members.append((name, hints[name], parameter.default))
    return members


def _return_annotation(function: Callable[..., Any]) -> Any:
    hints = typing.get_type_hints(function)
    if "return" not in hints:
        raise TypeError(f"{function.__qualname__}: the return type is unannotated")
    return hints["return"]


def port_methods(port: Port) -> list[str]:
    """The port's call methods, in declaration order: its Protocol's plain functions."""
    return [
        name
        for name, member in vars(port.protocol).items()
        if not name.startswith("_") and inspect.isfunction(member)
    ]


def port_attribute_names(port: Port) -> list[str]:
    """The port's constant attributes: its Protocol's properties."""
    return [name for name, member in vars(port.protocol).items() if isinstance(member, property)]


def render_port(port: Port) -> dict[str, Any]:
    """The ``port.<capability>:<major>`` payload schema, derived from the code."""
    defs = _Defs()
    one_of: list[dict[str, Any]] = []
    for method in port_methods(port):
        function = vars(port.protocol)[method]
        defs.entries[f"{method}.params"] = _object(
            _signature_members(function), defs, port.bindings
        )
        defs.entries[f"{method}.result"] = _schema_for(
            _return_annotation(function), defs, port.bindings
        )
        one_of.append(
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["capability", "method", "args"],
                "properties": {
                    "capability": {"const": port.ref},
                    "method": {"const": method},
                    "args": {"$ref": f"#/$defs/{method}.params"},
                },
            }
        )
    attribute_fields = [item.name for item in dataclasses.fields(port.attributes)]
    if sorted(port_attribute_names(port)) != sorted(attribute_fields):
        raise TypeError(
            f"{port.ref}: the Protocol's properties {port_attribute_names(port)} differ from "
            f"the fields of {port.attributes.__qualname__} {attribute_fields}"
        )
    defs.entries["attributes"] = _schema_for(port.attributes, defs, port.bindings)
    for name, keywords in port.refinements.items():
        if name not in defs.entries:
            raise TypeError(f"{port.ref}: refinement of unknown payload definition {name!r}")
        defs.entries[name] = {**defs.entries[name], **keywords}
    for error in port.errors:
        defs.entries[f"error.{error.__name__}"] = {
            "type": "object",
            "additionalProperties": False,
            "required": ["kind", "fields"],
            "properties": {
                "kind": {"const": error.__name__},
                "fields": _object(_signature_members(error.__init__), defs, port.bindings),
            },
        }
    return {
        "$schema": SCHEMA_DRAFT,
        "$id": port.artifact_id,
        "title": f"bh-plugin/1 payloads of the {port.ref} port",
        "description": (
            f"Generated by scripts/generate_plugin_wire_schemas.py from the {port.ref} port "
            "Protocol and the frozen dataclasses of its in-process provider; do not edit. The "
            f"root validates the params of one {PROTOCOL} `capability/call` request for this "
            "port. `$defs` names, by convention: `<method>.params` is the call's `args`, "
            "`<method>.result` is the CallResult `value`, `attributes` is the constant port "
            "attributes the plugin reports from `initialize`, and `error.<kind>` is the `data` "
            "of a typed port error (JSON-RPC code -32001). Every other definition is a payload "
            "type. Members with a `default` may be omitted by the sender."
        ),
        "oneOf": one_of,
        "$defs": defs.entries,
    }


def render_promoted(promoted: Promoted) -> dict[str, Any]:
    """The packaged schema with only its ``$id`` replaced by the wire URN."""
    document = promoted.packaged()
    if "$id" not in document:
        raise ValueError(f"{promoted.resource}: packaged schema has no $id")
    document["$id"] = promoted.artifact_id
    return document


def render() -> dict[str, tuple[str, bytes]]:
    """``{path: (artifact id, exact bytes)}`` of every artifact this script owns."""
    out: dict[str, tuple[str, bytes]] = {}
    for port in ports():
        text = json.dumps(render_port(port), indent=2, sort_keys=True) + "\n"
        out[port.path] = (port.artifact_id, text.encode("utf-8"))
    for promoted in PROMOTED:
        text = json.dumps(render_promoted(promoted), indent=2, ensure_ascii=False) + "\n"
        out[promoted.path] = (promoted.artifact_id, text.encode("utf-8"))
    return out


# -- the release ---------------------------------------------------------------------------


def latest_release_dir(wire: Path = WIRE) -> Path:
    index = json.loads((wire / "index.json").read_text(encoding="utf-8"))
    entry = next(row for row in index["releases"] if row["version"] == index["latest"])
    return wire / Path(entry["manifest"]).parent


def _registered(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(item["id"]): item for item in manifest["artifacts"]}


def problems(wire: Path = WIRE) -> list[str]:
    """Drift between the code and the latest release: stale bytes or a missing registration."""
    release = latest_release_dir(wire)
    manifest = json.loads((release / "release.json").read_text(encoding="utf-8"))
    major = int(str(manifest["release_version"]).split(".", 1)[0])
    registered = _registered(manifest)
    found: list[str] = []
    for path, (artifact_id, payload) in render().items():
        target = release / path
        if not target.is_file() or target.read_bytes() != payload:
            found.append(f"{target.relative_to(wire.parents[2])} is stale")
        entry = {"id": artifact_id, "contract_version": major, "path": path}
        if registered.get(artifact_id) != entry:
            found.append(f"{release.name}/release.json does not register {entry}")
    return found


def write(wire: Path = WIRE) -> list[Path]:
    """Write every artifact into the latest release and register it in ``release.json``."""
    release = latest_release_dir(wire)
    manifest_path = release / "release.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    major = int(str(manifest["release_version"]).split(".", 1)[0])
    written: list[Path] = []
    for path, (artifact_id, payload) in render().items():
        target = release / path
        if not target.is_file() or target.read_bytes() != payload:
            target.write_bytes(payload)
            written.append(target)
        entry = {"id": artifact_id, "contract_version": major, "path": path}
        ids = [item.get("id") for item in manifest["artifacts"]]
        if artifact_id in ids:
            manifest["artifacts"][ids.index(artifact_id)] = entry
        else:  # schema artifacts first; the catalog data artifact stays last
            data = [i for i, item in enumerate(ids) if not str(item).startswith(WIRE_PREFIX)]
            manifest["artifacts"].insert(data[0] if data else len(ids), entry)
    rendered = json.dumps(manifest, indent=2) + "\n"
    if manifest_path.read_text(encoding="utf-8") != rendered:
        manifest_path.write_text(rendered, encoding="utf-8")
        written.append(manifest_path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="refuse drift instead of writing")
    args = parser.parse_args(argv)
    if args.check:
        found = problems()
        for problem in found:
            print(f"plugin-wire-schemas: {problem}", file=sys.stderr)
        if found:
            print(
                "plugin-wire-schemas: run `uv run python scripts/generate_plugin_wire_schemas.py` "
                "in an unpublished release (see docs/schemas/wire/README.md)",
                file=sys.stderr,
            )
            return 1
        return 0
    for path in write():
        print(f"plugin-wire-schemas: wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
