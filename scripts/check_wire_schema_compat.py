#!/usr/bin/env python3
"""Validate published wire releases and reject same-major compatibility breaks.

The candidate is the working tree. The baseline is the merge base with the CI target branch
(`BH_WIRE_SCHEMA_BASE_REF`, default `main`). Supported release directories present at the base
are immutable; a new release is compared with the base's latest release when both share a major.
JSON Schema artifacts use full schema compatibility; operation-catalog data uses append-only
semantic compatibility after validation against its separately manifested schema. bh-plugin/1
conformance fixtures (bh-352g4t) are validated message by message against the release's own
protocol and port schemas, and a case may not be dropped within a major.

Releases below ``SUPPORTED_FLOOR`` (1.5.0) are deprecated history: the candidate must mark them
``"deprecated": true`` in both ``index.json`` and their manifest, and they are otherwise neither
loaded nor compared. A base with no supported release (the tree before 1.5.0 was cut) yields no
baseline, so the candidate's first supported release is validated as the new baseline.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import subprocess
import sys
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from jsonschema import Draft202012Validator

WIRE_INDEX = Path("docs/schemas/wire/index.json")
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
SUPPORTED_FLOOR = (1, 5, 0)
SCHEMA_ARTIFACT_PREFIX = "urn:beadhive:wire-schema:"
OPERATION_CATALOG_ARTIFACT_ID = "urn:beadhive:wire-catalog:operations:1"
OPERATION_CATALOG_SCHEMA_ID = "urn:beadhive:wire-schema:operation-catalog:1"
JSON_SCHEMA_ARTIFACT = "json-schema"
CATALOG_DATA_ARTIFACT = "operation-catalog-data"
PLUGIN_CONFORMANCE_ARTIFACT_ID = "urn:beadhive:wire-fixtures:plugin-conformance:1"
PLUGIN_CONFORMANCE_DATA_ARTIFACT = "plugin-conformance-data"
PLUGIN_PROTOCOL_SCHEMA_ID = "urn:beadhive:wire-schema:plugin-protocol:1"
BDLG_EVIDENCE_SCHEMA_ID = "urn:beadhive:wire-schema:bdlg-evidence:1"
BH_JUDGE_SCHEMA_ID = "urn:beadhive:wire-schema:bh-judge:1"


class Reader(Protocol):
    def read(self, path: Path) -> bytes: ...


@dataclass(frozen=True)
class FilesystemReader:
    root: Path

    def read(self, path: Path) -> bytes:
        return (self.root / path).read_bytes()


class GitReader:
    """Read blobs at one commit through a single long-lived ``git cat-file --batch`` process.

    Reads are memoised, so a path requested twice costs one object lookup.  Call ``close``
    (or use as a context manager) to reap the process.
    """

    def __init__(self, root: Path, commit: str) -> None:
        self.root = root
        self.commit = commit
        self._process: subprocess.Popen[bytes] | None = None
        self._cache: dict[Path, bytes] = {}

    def _batch(self) -> subprocess.Popen[bytes]:
        if self._process is None:
            self._process = subprocess.Popen(
                ["git", "cat-file", "--batch"],
                cwd=self.root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        return self._process

    def read(self, path: Path) -> bytes:
        cached = self._cache.get(path)
        if cached is not None:
            return cached
        spec = f"{self.commit}:{path.as_posix()}"
        process = self._batch()
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(spec.encode() + b"\n")
        process.stdin.flush()
        header = process.stdout.readline().split()
        if len(header) != 3 or header[1] != b"blob":
            raise FileNotFoundError(f"no blob at {spec}")
        size = int(header[2])
        data = process.stdout.read(size)
        process.stdout.read(1)  # trailing newline after the object body
        self._cache[path] = data
        return data

    def close(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.close()
            process.wait()
            process.stdout.close()

    def __enter__(self) -> GitReader:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


@dataclass(frozen=True)
class Artifact:
    artifact_id: str
    contract_version: int
    path: Path
    document: dict[str, Any]
    artifact_type: str

    @property
    def schema(self) -> dict[str, Any]:
        if self.artifact_type != JSON_SCHEMA_ARTIFACT:
            raise TypeError(f"{self.artifact_id} is {self.artifact_type}, not JSON Schema")
        return self.document


@dataclass(frozen=True)
class Release:
    version: str
    major: int
    manifest_path: Path
    files: tuple[Path, ...]
    artifacts: dict[str, Artifact]


@dataclass(frozen=True)
class RepositoryRelease:
    latest: Release | None
    releases: dict[str, Release]


def _load_json(reader: Reader, path: Path) -> Any:
    return _load_json_bytes(reader, path)[1]


def _load_json_bytes(reader: Reader, path: Path) -> tuple[bytes, Any]:
    """Return a file's exact bytes and the JSON value parsed from those same bytes."""
    try:
        raw = reader.read(path)
        return raw, json.loads(raw)
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot load {path}: {exc}") from exc


# Exact schema bytes that already passed ``check_schema`` in this process. Supported releases
# repeat the same few schema files (640 schema artifacts across 40 releases, 16 distinct contents,
# when this cache was added), so the gate would otherwise re-check identical bytes hundreds of
# times per load. Only a pass is remembered, and only for byte-identical content: a schema that
# differs by a single byte is checked again, and a schema that fails is never recorded, so it
# fails again every time it is read. The set lives in this module object, so it never outlives
# the process and is never shared between processes.
_VALID_SCHEMA_CONTENT: set[bytes] = set()


def _check_schema(raw: bytes, document: Any) -> None:
    """``Draft202012Validator.check_schema(document)``, reusing a pass for identical bytes.

    ``document`` must be the value parsed from exactly ``raw`` (see ``_load_json_bytes``).
    """
    if raw in _VALID_SCHEMA_CONTENT:
        return
    Draft202012Validator.check_schema(document)
    _VALID_SCHEMA_CONTENT.add(raw)


# Exact (catalog schema bytes, catalog data bytes) pairs whose catalog already validated against
# that schema with no error in this process (bh-cxjk7). Validating one operation catalog takes
# most of a second, and the gate loads every supported release twice: once from the candidate
# tree and once from the baseline, whose published releases must be byte-identical to the
# candidate's. The same rules as ``_VALID_SCHEMA_CONTENT`` hold: the key is both files' exact
# bytes, so a one-byte change to either is validated again; only a pass is recorded, so a catalog
# that fails fails again on every read; the set never outlives the process. The verdict depends on
# nothing but those two documents: the catalog schema's references are all local (``#/$defs``),
# and the validator is built from the schema alone, with no registry or format checker.
_VALID_CATALOG_CONTENT: set[tuple[bytes, bytes]] = set()


def _catalog_validation_errors(
    schema_raw: bytes, schema: Any, catalog_raw: bytes, catalog: Any
) -> list[Any]:
    """Validation errors of ``catalog`` against ``schema``, reusing a pass for identical bytes.

    ``schema`` and ``catalog`` must be the values parsed from exactly ``schema_raw`` and
    ``catalog_raw`` (see ``_load_json_bytes``).
    """
    key = (schema_raw, catalog_raw)
    if key in _VALID_CATALOG_CONTENT:
        return []
    errors = sorted(
        Draft202012Validator(schema).iter_errors(catalog),
        key=lambda error: tuple(str(part) for part in error.absolute_path),
    )
    if not errors:
        _VALID_CATALOG_CONTENT.add(key)
    return errors


def _artifact_type(artifact_id: str) -> str:
    if artifact_id.startswith(SCHEMA_ARTIFACT_PREFIX):
        return JSON_SCHEMA_ARTIFACT
    if artifact_id == OPERATION_CATALOG_ARTIFACT_ID:
        return CATALOG_DATA_ARTIFACT
    if artifact_id == PLUGIN_CONFORMANCE_ARTIFACT_ID:
        return PLUGIN_CONFORMANCE_DATA_ARTIFACT
    raise ValueError(f"unsupported artifact id/type: {artifact_id!r}")


def load_repository(reader: Reader, *, require_deprecation_marks: bool = True) -> RepositoryRelease:
    """Load every supported release; deprecated (pre-floor) releases are skipped unread.

    ``require_deprecation_marks`` applies to the candidate: each release below the supported
    floor must carry ``"deprecated": true`` in both its index entry and its manifest. A baseline
    read from git history predates those marks, so it only skips pre-floor releases.
    """
    index = _load_json(reader, WIRE_INDEX)
    if index.get("format_version") != 1:
        raise ValueError("wire index format_version must be 1")
    entries = index.get("releases")
    if not isinstance(entries, list) or not entries:
        raise ValueError("wire index must contain at least one release")

    releases: dict[str, Release] = {}
    deprecated: set[str] = set()
    for entry in entries:
        version = str(entry.get("version", ""))
        match = SEMVER.fullmatch(version)
        if not match:
            raise ValueError(f"invalid release version: {version!r}")
        major = int(match.group(1))
        if entry.get("major") != major:
            raise ValueError(f"release {version}: major does not match semver")
        if version in releases or version in deprecated:
            raise ValueError(f"duplicate release version: {version}")
        manifest_path = WIRE_INDEX.parent / str(entry.get("manifest", ""))
        if _semver_tuple(version) < SUPPORTED_FLOOR or entry.get("deprecated") is True:
            if require_deprecation_marks:
                _require_deprecation_marks(reader, entry, manifest_path, version)
            deprecated.add(version)
            continue
        if "deprecated" in entry:
            raise ValueError(f"release {version}: deprecated must be true when present")
        manifest = _load_json(reader, manifest_path)
        if manifest.get("format_version") != 1:
            raise ValueError(f"{manifest_path}: format_version must be 1")
        if manifest.get("release_version") != version:
            raise ValueError(f"{manifest_path}: release_version must be {version}")
        if "deprecated" in manifest:
            raise ValueError(f"{manifest_path}: supported release manifest must not be deprecated")

        release_dir = manifest_path.parent
        artifacts: dict[str, Artifact] = {}
        raw_artifacts: dict[str, bytes] = {}
        files = [manifest_path]
        manifest_artifacts = manifest.get("artifacts")
        if not isinstance(manifest_artifacts, list) or not manifest_artifacts:
            raise ValueError(f"{manifest_path}: artifacts must be a non-empty list")
        for item in manifest_artifacts:
            artifact_id = str(item.get("id", ""))
            artifact_path = release_dir / str(item.get("path", ""))
            raw, document = _load_json_bytes(reader, artifact_path)
            artifact_type = _artifact_type(artifact_id)
            if artifact_type == JSON_SCHEMA_ARTIFACT:
                _check_schema(raw, document)
            if document.get("$id") != artifact_id:
                raise ValueError(f"{artifact_path}: $id does not match manifest id")
            if artifact_id in artifacts:
                raise ValueError(f"{manifest_path}: duplicate artifact id {artifact_id}")
            contract_version = item.get("contract_version")
            if not isinstance(contract_version, int) or contract_version < 1:
                raise ValueError(f"{manifest_path}: invalid contract_version for {artifact_id}")
            if contract_version != major:
                raise ValueError(
                    f"{manifest_path}: {artifact_id} contract_version must match release major"
                )
            artifacts[artifact_id] = Artifact(
                artifact_id,
                contract_version,
                artifact_path,
                document,
                artifact_type,
            )
            raw_artifacts[artifact_id] = raw
            files.append(artifact_path)

        for artifact in artifacts.values():
            if artifact.artifact_type != CATALOG_DATA_ARTIFACT:
                continue
            catalog_schema = artifacts.get(OPERATION_CATALOG_SCHEMA_ID)
            if catalog_schema is None or catalog_schema.artifact_type != JSON_SCHEMA_ARTIFACT:
                raise ValueError(
                    f"{artifact.path}: catalog data requires schema artifact "
                    f"{OPERATION_CATALOG_SCHEMA_ID}"
                )
            validation_errors = _catalog_validation_errors(
                raw_artifacts[OPERATION_CATALOG_SCHEMA_ID],
                catalog_schema.schema,
                raw_artifacts[artifact.artifact_id],
                artifact.document,
            )
            if validation_errors:
                error = validation_errors[0]
                location = "$" + "".join(
                    f"[{part}]" if isinstance(part, int) else f".{part}"
                    for part in error.absolute_path
                )
                raise ValueError(f"{artifact.path} {location}: {error.message}")

        conformance = artifacts.get(PLUGIN_CONFORMANCE_ARTIFACT_ID)
        if conformance is not None:
            problems = plugin_conformance_errors(conformance.document, artifacts)
            if problems:
                raise ValueError(f"{conformance.path}: {problems[0]}")

        fixture_path = release_dir / str(manifest.get("conformance_fixtures", ""))
        fixtures = _load_json(reader, fixture_path)
        files.append(fixture_path)
        _validate_fixtures(fixtures, version, artifacts, fixture_path)
        releases[version] = Release(version, major, manifest_path, tuple(files), artifacts)

    latest_version = str(index.get("latest", ""))
    if not releases:
        if require_deprecation_marks:
            raise ValueError("wire index must contain at least one supported release")
        return RepositoryRelease(None, releases)
    if latest_version in deprecated:
        raise ValueError("wire index latest must name a supported (non-deprecated) release")
    if latest_version not in releases:
        raise ValueError("wire index latest must name a listed release")
    if _semver_tuple(latest_version) != max(map(_semver_tuple, (*releases, *deprecated))):
        raise ValueError("wire index latest must name the greatest listed semver")
    return RepositoryRelease(releases[latest_version], releases)


def _require_deprecation_marks(
    reader: Reader, entry: dict[str, Any], manifest_path: Path, version: str
) -> None:
    if entry.get("deprecated") is not True:
        raise ValueError(
            f"release {version} is below the supported floor "
            f"{'.'.join(map(str, SUPPORTED_FLOOR))} and must be marked deprecated in index.json"
        )
    manifest = _load_json(reader, manifest_path)
    if manifest.get("release_version") != version or manifest.get("deprecated") is not True:
        raise ValueError(f"{manifest_path}: deprecated release manifest must mark deprecated")


def _validate_fixtures(
    fixtures: dict[str, Any],
    release_version: str,
    artifacts: dict[str, Artifact],
    fixture_path: Path,
) -> None:
    if fixtures.get("format_version") != 1:
        raise ValueError(f"{fixture_path}: format_version must be 1")
    if fixtures.get("release_version") != release_version:
        raise ValueError(f"{fixture_path}: release_version mismatch")
    cases = fixtures.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"{fixture_path}: cases must be a non-empty list")
    names: set[str] = set()
    for case in cases:
        name = str(case.get("name", ""))
        if not name or name in names:
            raise ValueError(f"{fixture_path}: fixture names must be unique and non-empty")
        names.add(name)
        artifact_id = str(case.get("artifact_id", ""))
        if artifact_id not in artifacts:
            raise ValueError(f"{fixture_path}: {name} references unknown artifact {artifact_id}")
        if artifacts[artifact_id].artifact_type != JSON_SCHEMA_ARTIFACT:
            raise ValueError(
                f"{fixture_path}: {name} references data artifact {artifact_id} as a schema"
            )
        errors = list(
            Draft202012Validator(artifacts[artifact_id].schema).iter_errors(case.get("input"))
        )
        expected_valid = case.get("schema_valid")
        if expected_valid != (not errors):
            raise ValueError(
                f"{fixture_path}: {name} expected schema_valid={expected_valid}, "
                f"observed {not errors}"
            )


def _resolve_ref(schema: dict[str, Any], root: dict[str, Any]) -> Any:
    ref = schema["$ref"]
    if not isinstance(ref, str) or not ref.startswith("#"):
        raise ValueError(f"compatibility checker only supports local refs, got {ref!r}")
    if ref == "#":
        return root
    if not ref.startswith("#/"):
        anchor = ref[1:]
        matches = _find_local_anchor(root, anchor)
        if len(matches) != 1:
            raise ValueError(
                f"local ref {ref!r} resolved to {len(matches)} anchors; expected exactly one"
            )
        return matches[0]
    value: Any = root
    for part in ref[2:].split("/"):
        value = value[part.replace("~1", "/").replace("~0", "~")]
    return value


def _find_local_anchor(root: dict[str, Any], anchor: str) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    pending: list[Any] = [root]
    visited: set[int] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            if id(value) in visited:
                continue
            visited.add(id(value))
            if value.get("$anchor") == anchor or value.get("$dynamicAnchor") == anchor:
                matches.append(value)
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return matches


def compatibility_errors(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Return same-major full-compatibility failures for the supported schema subset."""
    errors: list[str] = []
    _compare_node(old, new, old, new, "$", errors, set())
    return errors


def _compare_node(
    old_node: Any,
    new_node: Any,
    old_root: dict[str, Any],
    new_root: dict[str, Any],
    path: str,
    errors: list[str],
    seen: set[tuple[int, int]],
) -> None:
    if not isinstance(old_node, dict) or not isinstance(new_node, dict):
        if old_node != new_node:
            errors.append(f"{path}: boolean schema changed from {old_node!r} to {new_node!r}")
        return

    pair = (id(old_node), id(new_node))
    if pair in seen:
        return
    seen.add(pair)

    _compare_unimplemented_keywords(old_node, new_node, path, errors)
    old_ref = old_node.get("$ref", _MISSING)
    new_ref = new_node.get("$ref", _MISSING)
    if old_ref != new_ref:
        errors.append(f"{path}: $ref changed from {old_ref!r} to {new_ref!r}")

    # Draft 2020-12 applies siblings beside $ref. Compare those local constraints first rather
    # than resolving the ref and silently dropping them (the review finding on bh-j4gbx.2).
    old_local = {key: value for key, value in old_node.items() if key != "$ref"}
    new_local = {key: value for key, value in new_node.items() if key != "$ref"}
    _compare_constraints(old_local, new_local, old_root, new_root, path, errors, seen)
    _compare_schema_applicators(old_local, new_local, old_root, new_root, path, errors, seen)

    if old_ref is not _MISSING and new_ref is not _MISSING and old_ref == new_ref:
        _compare_node(
            _resolve_ref(old_node, old_root),
            _resolve_ref(new_node, new_root),
            old_root,
            new_root,
            f"{path}->$ref",
            errors,
            seen,
        )


def _compare_constraints(
    old: dict[str, Any],
    new: dict[str, Any],
    old_root: dict[str, Any],
    new_root: dict[str, Any],
    path: str,
    errors: list[str],
    seen: set[tuple[int, int]],
) -> None:
    for keyword in ("$schema", "$id"):
        if old.get(keyword, _MISSING) != new.get(keyword, _MISSING):
            errors.append(f"{path}: {keyword} changed")

    if _normalized(old.get("type")) != _normalized(new.get("type")):
        errors.append(f"{path}: type changed from {old.get('type')!r} to {new.get('type')!r}")
    if old.get("const", _MISSING) != new.get("const", _MISSING):
        errors.append(f"{path}: const changed")

    old_enum = old.get("enum", _MISSING)
    new_enum = new.get("enum", _MISSING)
    if old_enum is not _MISSING or new_enum is not _MISSING:
        if _enum_signature(old_enum) != _enum_signature(new_enum):
            errors.append(f"{path}: closed-union members changed from {old_enum!r} to {new_enum!r}")
        if bool(old.get("x-beadhive-closed-union")) != bool(new.get("x-beadhive-closed-union")):
            errors.append(f"{path}: closed-union marker changed")

    old_props = old.get("properties", {})
    new_props = new.get("properties", {})
    old_required = set(old.get("required", []))
    new_required = set(new.get("required", []))
    if old_required != new_required:
        errors.append(
            f"{path}: required properties changed from {sorted(old_required)!r} "
            f"to {sorted(new_required)!r}"
        )
    for name in sorted(set(old_props) - set(new_props)):
        errors.append(f"{path}.{name}: property was removed")
    for name in sorted(set(new_props) - set(old_props)):
        if name in new_required:
            errors.append(f"{path}.{name}: new property is required")
        elif not _optional_property_addition_is_safe(old, new):
            errors.append(
                f"{path}.{name}: optional property addition is not provably compatible "
                "with the old unknown-property policy"
            )
    for name in sorted(set(old_props) & set(new_props)):
        _compare_node(
            old_props[name],
            new_props[name],
            old_root,
            new_root,
            f"{path}.{name}",
            errors,
            seen,
        )

    old_additional = old.get("additionalProperties", True)
    new_additional = new.get("additionalProperties", True)
    if isinstance(old_additional, dict) and isinstance(new_additional, dict):
        _compare_node(
            old_additional,
            new_additional,
            old_root,
            new_root,
            f"{path}.additionalProperties",
            errors,
            seen,
        )
    elif old_additional != new_additional:
        errors.append(f"{path}: additionalProperties policy changed")
    if "items" in old or "items" in new:
        if "items" not in old or "items" not in new:
            errors.append(f"{path}: array item policy changed")
        else:
            _compare_node(old["items"], new["items"], old_root, new_root, f"{path}[]", errors, seen)

    for keyword in (
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
    ):
        if old.get(keyword, _MISSING) != new.get(keyword, _MISSING):
            errors.append(f"{path}: {keyword} changed")


# Draft 2020-12 applicators whose values contain schemas. They remain "unimplemented" for
# compatibility-policy purposes, so a changed container still produces the fail-closed raw-value
# diagnostic. Traversing common children additionally detects changes hidden behind an unchanged
# applicator, notably an unchanged local $ref whose target in $defs changed.
_SCHEMA_ARRAY_APPLICATORS = ("allOf", "anyOf", "oneOf", "prefixItems")
_SCHEMA_VALUE_APPLICATORS = (
    "not",
    "if",
    "then",
    "else",
    "contains",
    "propertyNames",
    "unevaluatedProperties",
    "unevaluatedItems",
    "contentSchema",
)
_SCHEMA_MAP_APPLICATORS = (
    "dependentSchemas",
    "patternProperties",
    "$defs",
    # Adjacent draft vocabulary: conservative traversal also closes unchanged $recursiveRef
    # paths for schemas that still publish the legacy definitions container.
    "definitions",
)


def _compare_schema_applicators(
    old: dict[str, Any],
    new: dict[str, Any],
    old_root: dict[str, Any],
    new_root: dict[str, Any],
    path: str,
    errors: list[str],
    seen: set[tuple[int, int]],
) -> None:
    for keyword in _SCHEMA_ARRAY_APPLICATORS:
        old_value = old.get(keyword)
        new_value = new.get(keyword)
        if not isinstance(old_value, list) or not isinstance(new_value, list):
            continue
        for index, (old_child, new_child) in enumerate(zip(old_value, new_value, strict=False)):
            _compare_node(
                old_child,
                new_child,
                old_root,
                new_root,
                f"{path}.{keyword}[{index}]",
                errors,
                seen,
            )

    for keyword in _SCHEMA_VALUE_APPLICATORS:
        if keyword not in old or keyword not in new:
            continue
        _compare_node(
            old[keyword],
            new[keyword],
            old_root,
            new_root,
            f"{path}.{keyword}",
            errors,
            seen,
        )

    for keyword in _SCHEMA_MAP_APPLICATORS:
        old_value = old.get(keyword)
        new_value = new.get(keyword)
        if not isinstance(old_value, dict) or not isinstance(new_value, dict):
            continue
        if keyword == "$defs" and set(old_value) != set(new_value):
            errors.append(
                f"{path}.$defs: definition names changed from "
                f"{sorted(old_value)!r} to {sorted(new_value)!r}"
            )
        for name in sorted(set(old_value) & set(new_value)):
            _compare_node(
                old_value[name],
                new_value[name],
                old_root,
                new_root,
                f"{path}.{keyword}.{name}",
                errors,
                seen,
            )


# Keywords whose compatibility effect the structured comparator above understands. Annotation
# changes are intentionally free; every `$defs` entry is compared conservatively so reference
# vocabulary with dynamic resolution cannot hide a changed assertion. Every other keyword is
# fail-closed: unchanged is safe, but adding, removing, or changing it is rejected rather than
# producing a false compatibility verdict.
_IMPLEMENTED_KEYWORDS = {
    "$schema",
    "$id",
    "$ref",
    "$defs",
    "type",
    "const",
    "enum",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
    "pattern",
    "format",
    "minItems",
    "maxItems",
    "uniqueItems",
    "minProperties",
    "maxProperties",
    "x-beadhive-closed-union",
}
_ANNOTATION_KEYWORDS = {
    "$comment",
    "title",
    "description",
    "default",
    "deprecated",
    "examples",
    "readOnly",
    "writeOnly",
}


def _compare_unimplemented_keywords(
    old: dict[str, Any], new: dict[str, Any], path: str, errors: list[str]
) -> None:
    for keyword in sorted(_unimplemented_keywords(old, new)):
        old_value = old.get(keyword, _MISSING)
        new_value = new.get(keyword, _MISSING)
        if old_value != new_value:
            errors.append(
                f"{path}: unsupported compatibility keyword {keyword!r} changed "
                f"from {old_value!r} to {new_value!r}"
            )


def _unimplemented_keywords(old: dict[str, Any], new: dict[str, Any]) -> set[str]:
    ignored = _IMPLEMENTED_KEYWORDS | _ANNOTATION_KEYWORDS
    return (set(old) | set(new)) - ignored


def _optional_property_addition_is_safe(old: dict[str, Any], new: dict[str, Any]) -> bool:
    # The ADR's explicit optional-field exception depends on old consumers ignoring unknown
    # object members. A closed/additional schema or an assertion the adapter does not understand
    # makes that promise unprovable, so the exception must fail closed.
    return old.get("additionalProperties", True) is True and not _unimplemented_keywords(old, new)


_MISSING = object()


def _normalized(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(sorted(value, key=lambda item: str(item)))
    return value


def _enum_signature(value: Any) -> Any:
    if value is _MISSING:
        return _MISSING
    return tuple(sorted(json.dumps(item, sort_keys=True) for item in value))


def _semver_tuple(value: str) -> tuple[int, int, int]:
    match = SEMVER.fullmatch(value)
    if match is None:
        raise ValueError(f"invalid semver: {value!r}")
    return tuple(int(part) for part in match.groups())


def _compare_catalog_value(old: Any, new: Any, path: str, errors: list[str]) -> None:
    """Fail closed on a published catalog value while retaining an exact JSON path."""
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(set(old) - set(new)):
            errors.append(f"{path}.{key}: field was removed")
        for key in sorted(set(new) - set(old)):
            errors.append(f"{path}.{key}: field was added to a published shape")
        for key in sorted(set(old) & set(new)):
            _compare_catalog_value(old[key], new[key], f"{path}.{key}", errors)
        return
    if isinstance(old, list) and isinstance(new, list):
        if len(old) != len(new):
            errors.append(f"{path}: list length changed from {len(old)} to {len(new)}")
        for index, (old_item, new_item) in enumerate(zip(old, new, strict=False)):
            _compare_catalog_value(old_item, new_item, f"{path}[{index}]", errors)
        return
    if type(old) is not type(new):
        errors.append(
            f"{path}: value type changed from {type(old).__name__} to {type(new).__name__}"
        )
    elif old != new:
        errors.append(f"{path}: value changed from {old!r} to {new!r}")


def _catalog_operations(
    document: dict[str, Any], side: str, errors: list[str]
) -> dict[str, dict[str, Any]]:
    operations = document.get("operations")
    if not isinstance(operations, list):
        errors.append("$.operations: must be an array")
        return {}
    indexed: dict[str, dict[str, Any]] = {}
    for index, operation in enumerate(operations):
        if not isinstance(operation, dict) or not isinstance(operation.get("name"), str):
            errors.append(f"$.operations[{index}]: operation must carry a string name")
            continue
        name = operation["name"]
        if name in indexed:
            errors.append(
                f"$.operations[{index}].name: duplicate canonical operation identity "
                f"{name!r} in {side} catalog"
            )
            continue
        indexed[name] = operation
    return indexed


def _catalog_projection_uniqueness(
    operations: dict[str, dict[str, Any]], errors: list[str]
) -> None:
    seen: dict[tuple[str, str], str] = {}

    def remember(kind: str, value: Any, path: str) -> None:
        if not isinstance(value, str):
            return
        key = (kind, value)
        if prior := seen.get(key):
            errors.append(
                f"{path}: duplicate {kind} projection {value!r}; first declared at {prior}"
            )
        else:
            seen[key] = path

    for name, operation in operations.items():
        surfaces = operation.get("surfaces", {})
        if not isinstance(surfaces, dict):
            continue
        cli = surfaces.get("cli")
        if isinstance(cli, dict):
            remember("CLI path", cli.get("path"), f"$.operations[name={name!r}].surfaces.cli.path")
            aliases = cli.get("aliases", [])
            if isinstance(aliases, list):
                for index, alias in enumerate(aliases):
                    if isinstance(alias, dict):
                        remember(
                            "CLI path",
                            alias.get("path"),
                            f"$.operations[name={name!r}].surfaces.cli.aliases[{index}].path",
                        )
        mcp = surfaces.get("mcp")
        if isinstance(mcp, dict):
            remember("MCP tool", mcp.get("tool"), f"$.operations[name={name!r}].surfaces.mcp.tool")
            remember(
                "MCP resource",
                mcp.get("resource"),
                f"$.operations[name={name!r}].surfaces.mcp.resource",
            )


def _approved_host_push_draft(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """Recognize only bh-0a889's operator-approved unpublished v2 draft edit.

    See docs/design/host-provision-push-compatibility-decision.md. This is not a general
    rule permitting optional parameter additions to published operation contracts.
    """
    if old.get("catalog_version") != "2.0.0" or new.get("catalog_version") != "2.0.0":
        return False
    candidate = deepcopy(new)
    for operation in candidate.get("operations", []):
        if operation.get("name") != "host.provision":
            continue
        parameters = operation.get("parameters", [])
        cli_parameters = operation.get("surfaces", {}).get("cli", {}).get("parameters", [])
        if len(parameters) != 6 or len(cli_parameters) != 6:
            return False
        if (
            parameters[-1]
            != {
                "name": "push",
                "privilege": "inherited",
                "required": False,
                "schema": {"type": "boolean"},
            }
            or cli_parameters[-1] != "push"
        ):
            return False
        parameters.pop()
        cli_parameters.pop()
        return candidate == old
    return False


# bh-16347.2 (operator decision 2026-10-05): the authority CLI flags ship in the unpublished
# 2.5.0 minor as appended OPTIONAL string parameters. Old callers never send them, so the
# addition is wire-compatible, but the generic rule above still forbids list growth. Only these
# exact (operation, parameter) pairs are exempt, and only when they are optional strings.
_APPROVED_OPTIONAL_STRING_PARAMS: dict[str, tuple[str, ...]] = {
    "host.release-upgrade": ("operator_settings",),
    "hq.authority": ("operator_settings", "max_duration", "min_remaining"),
    # bh-siluj (acceptance criteria: the frame lifecycle verbs honour --operator-settings
    # exactly as `bh hq authority` does): the same appended optional string, nothing else.
    **{
        f"host.{verb}": ("operator_settings",)
        for verb in (
            "admit",
            "cordon",
            "drain",
            "park",
            "resume",
            "quarantine",
            "frame-retire",
            "emergency-admit",
            "emergency-revoke",
        )
    },
    # operator approval 2026-11-02 (bh-qjrj9, sub-epic bh-wj8d7): `bh backfill apply|export
    # --store <name>` appends one optional string to each verb. Without it (or with `--store bd`)
    # both keep their exact request, output, exit codes and JSON keys; `xtdb` resolves the opt-in
    # `beadlog.store` plugin.
    "backfill.apply": ("store",),
    "backfill.export": ("store",),
    # operator approval 2026-11-13 (bh-g71fi, ADR bh-meuhp Q1 refinement posted on the bead):
    # `bh config get <key> --hive <prefix>` appends one optional string. Without it the verb keeps
    # its exact request, output and exit codes; with it the value is read as that hive sees it.
    "config.get": ("hive",),
    # bh-im4dm (bead acceptance under kickoff-approved epic bh-0a5vq, gas-city-runtime-seam ADR
    # Decision 2; confirm at its human review gate): `bh role --outcome-sink {stdout,bead}
    # --session-id <id>` appends two optional strings. Without them (`stdout` is the default) the
    # verb keeps its exact request, output and exit codes.
    "role": ("outcome_sink", "session_id"),
}
_OPTIONAL_STRING_PARAM = {
    "privilege": "inherited",
    "required": False,
    "schema": {"type": "string"},
}


# bh-s6bkx (authorized 0.24.3 repair, 2026-10-10): public session provisioning
# needs only these optional CLI inputs. Existing plan/apply/check callers keep
# their exact parameter order and behavior. This is an independent wire minor;
# the runtime correction remains a package PATCH release.
_APPROVED_OPTIONAL_REPAIR_PARAMS = {
    # bh-sj2bf (operator approval 2026-11-15, recorded on bh-ndkos/bh-sj2bf): local-only hives
    # append `--local-only` and the rollout-floor waiver `--allow-unknown-readers` to onboard and
    # repair. Callers that omit them keep their exact request, output and exit codes.
    "hive.onboard": {
        "local_only": {"type": "boolean"},
        "allow_unknown_readers": {"type": "boolean"},
    },
    "hive.repair": {
        "local_only": {"type": "boolean"},
        "allow_unknown_readers": {"type": "boolean"},
    },
    # bh-6se58.3 (operator approval: Brian Cripe, 2026-11-21, recorded on bh-6se58.3): `bh host
    # init` appends the optional `--instance-ref` (overrides HOST key host.instance_ref) so a
    # route=api frame manifest can carry it. Callers that omit it keep their exact request.
    "host.init": {
        "instance_ref": {"type": "string"},
    },
    # bh-8nla1l (operator-approved kickoff, 2026-11-30; bead acceptance criterion 3: provision
    # never leaves repos as archive candidates without an explicit confirmation flag): `bh host
    # provision --allow-archive` appends one optional boolean. Callers that omit it keep their
    # exact request; the git-workspace step now lists and refuses archive candidates instead.
    "host.provision": {
        "allow_archive": {"type": "boolean"},
    },
    "host.release-upgrade": {
        "frame_address": {"type": "string"},
        "password_stdin": {"type": "boolean"},
        # bh-ct91o (operator approval: Brian Cripe, 2026-10-15, recorded on bh-ct91o): the
        # reviewed legacy-inbox -> session transition is one appended optional string. Callers
        # that omit it keep their exact request, plan digest and route family.
        "target_route": {"type": "string"},
    },
    # bh-7iovd: the reviewed HQ-independent recovery route and its bounded path
    # scope append only these exact optional inputs to the existing public verbs.
    # bh-vfrem.5 (operator approval: Brian Cripe, 2026-10-22, recorded on bh-vfrem.5):
    # `bh hq authority release-policy plan|apply` appends these five optional inputs to the
    # existing verb.
    # Callers that omit them keep their exact request and behaviour.
    "hq.authority": {
        "spec": {"type": "string"},
        "allow_downgrade": {"type": "boolean"},
        "allow_unknown_readers": {"type": "boolean"},
        "plan_sha256": {"type": "string"},
        "verb": {"type": "string"},
        # bh-hb75g (operator-filed bead acceptance, `bh hq authority rebind --plan`, and the
        # dispatcher's go-ahead for the route=api manifest publication, 2026-11-23): `--plan`
        # (rebind / publish-manifest preview) and `--manifest` (publish-manifest's input) append
        # two optional inputs. Callers that omit them keep their exact request and behaviour.
        "plan": {"type": "boolean"},
        "manifest": {"type": "string"},
    },
    # bh-73td2 (operator-authorised wire 2.16.0 cut, dispatcher instruction 2026-10-29): the
    # external-intake linking options `accept --work <id>` / `--new-work` append these two
    # optional inputs to the existing verb (bh-v2rr6). Callers that omit them keep their exact
    # request and the plain accept it has always been.
    "work.accept": {
        "work": {"type": "string"},
        "new_work": {"type": "boolean"},
    },
    # bh-yk67l (operator approval 2026-10-31, sub-epic bh-b3xhd):
    # `bh backfill export --history` appends one optional boolean to the 2.17.0 verb. The default
    # export keeps its exact request, output, exit codes and JSON keys; only the flag is new.
    "backfill.export": {"history": {"type": "boolean"}},
    # operator approval 2026-11-02 (sub-epic bh-wj8d7): `bh backfill timeline --since-cursor`
    # appends one optional boolean (default off). A run without it keeps its exact request,
    # output, exit codes and JSON keys.
    "backfill.timeline": {"since_cursor": {"type": "boolean"}},
    # operator approval 2026-11-14 (bh-espkv, ADR bh-5e4r1 D6): bh backfill decide
    # --select/--run-dir/--max/--yes append four optional inputs; --yes is the established
    # confirm-past-guard override (backfill.history, backfill.collate, hive.onboard ...).
    # Callers that omit them keep the exact single-key request, output and exit codes.
    "backfill.decide": {
        "select": {"type": "array", "items": {}},
        "run_dir": {"type": "string"},
        "max_units": {"type": "integer"},
        "yes": {"type": "boolean"},
    },
    # bh-d6vmbm (flags from the epic bh-eetg8k design, approved at kickoff; pending operator
    # confirmation at the review gate): `bh doctor --section NAME` (repeatable) and `--full`
    # append two optional inputs to the existing verb. Callers that omit them keep the request
    # and the exit codes, but the DEFAULT RESPONSE SHAPE changes: `warnings` and `writer_fence`
    # come back empty and a new `skipped_sections` key names what was not checked.
    "doctor": {
        "section": {"type": "array", "items": {}},
        "full": {"type": "boolean"},
    },
    # bh-axpe3j (operator approval 2026-12-25 Pacific, comment on the bead): wire 2.48.0
    # appends the optional boolean `bh work claim --refresh`. Without it the verb keeps its
    # exact request, output and exit codes.
    "work.claim": {"refresh": {"type": "boolean"}},
    # bh-9yrn.4 (operator approval 2026-12-25 Pacific, comment on the bead): wire 2.48.0 also
    # appends the optional boolean `--discard` to these four removal verbs. Callers that omit it
    # keep their exact request and output; the refusal without it is the approved behaviour.
    "work.abandon": {"discard": {"type": "boolean"}},
    "worktree.rm": {"discard": {"type": "boolean"}},
    "hive.retire": {"discard": {"type": "boolean"}},
    "hive.reclaim": {"discard": {"type": "boolean"}},
    # bh-67gav6 (operator approval 2026-12-26 Pacific, comment on the bead): wire 2.49.0 appends
    # the optional boolean `bh hive archive prune --discard`, on the same terms.
    "hive.archive.prune": {"discard": {"type": "boolean"}},
    "worktree.status": {
        "local_safe": {"type": "boolean"},
        "root": {"type": "array", "items": {}},
        "repo": {"type": "array", "items": {}},
        "base": {"type": "array", "items": {}},
        "targets_from": {"type": "string"},
    },
    "worktree.prune": {
        "local_safe": {"type": "boolean"},
        "root": {"type": "array", "items": {}},
        "repo": {"type": "array", "items": {}},
        "base": {"type": "array", "items": {}},
        "targets_from": {"type": "string"},
        "dry_run": {"type": "boolean"},
        "as_json": {"type": "boolean"},
    },
}


# The one approved appended parameter the catalog classifies `privileged-override` (`--yes`), and
# the only parameter whose `constraints.override_parameters` entry may be dropped when comparing.
_APPROVED_PRIVILEGED_OVERRIDES: dict[str, tuple[str, ...]] = {"backfill.decide": ("yes",)}


def _approved_optional_parameter(operation, item):
    if not isinstance(item, dict):
        return False
    parameter = item.get("name")
    if parameter in _APPROVED_OPTIONAL_STRING_PARAMS.get(operation, ()):
        expected = _OPTIONAL_STRING_PARAM
    else:
        schema = _APPROVED_OPTIONAL_REPAIR_PARAMS.get(operation, {}).get(parameter)
        if schema is None:
            return False
        privilege = (
            "privileged-override"
            if parameter in _APPROVED_PRIVILEGED_OVERRIDES.get(operation, ())
            else "inherited"
        )
        expected = {"privilege": privilege, "required": False, "schema": schema}
    return {key: value for key, value in item.items() if key != "name"} == expected


# bh-vl0r3 (operator decision 2026-10-10): hq.placement hidden→visible is a documentation
# change, not a wire break; the operation's parameters and results are unchanged. See
# docs/design/hq-placement-visibility-compatibility-decision.md. Only these exact operations,
# and only their CLI declared_hidden/effective_hidden moving True -> False, are exempt.
_APPROVED_UNHIDDEN_OPERATIONS: frozenset[str] = frozenset({"hq.placement"})
_HIDDEN_FLAGS = ("declared_hidden", "effective_hidden")


def _approved_unhidden(
    name: str, old: dict[str, Any], new: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(old, new)`` with an approved True -> False CLI visibility flip normalised away.

    Applies only to :data:`_APPROVED_UNHIDDEN_OPERATIONS`, and only when BOTH flags were
    ``True`` and are now ``False``; any other difference (one flag, the reverse direction, any
    other field) is left in place for the generic comparison to reject."""
    if name not in _APPROVED_UNHIDDEN_OPERATIONS:
        return old, new
    old_cli = old.get("surfaces", {}).get("cli")
    new_cli = new.get("surfaces", {}).get("cli")
    if not isinstance(old_cli, dict) or not isinstance(new_cli, dict):
        return old, new
    if not all(old_cli.get(flag) is True and new_cli.get(flag) is False for flag in _HIDDEN_FLAGS):
        return old, new
    candidate = deepcopy(new)
    for flag in _HIDDEN_FLAGS:
        candidate["surfaces"]["cli"][flag] = True
    return old, candidate


def _without_approved_params(name: str, operation: dict[str, Any]) -> dict[str, Any]:
    """Drop the approved appended optional parameters (only when they match exactly)."""
    if (
        name not in _APPROVED_OPTIONAL_STRING_PARAMS
        and name not in _APPROVED_OPTIONAL_REPAIR_PARAMS
    ):
        return operation
    candidate = deepcopy(operation)
    parameters = candidate.get("parameters")
    cli = candidate.get("surfaces", {}).get("cli", {})
    if not isinstance(parameters, list):
        return operation
    kept = [item for item in parameters if not _approved_optional_parameter(name, item)]
    dropped = {item["name"] for item in parameters if item not in kept}
    candidate["parameters"] = kept
    constraints = candidate.get("constraints")
    approved_overrides = _APPROVED_PRIVILEGED_OVERRIDES.get(name, ())
    if isinstance(constraints, dict) and isinstance(constraints.get("override_parameters"), list):
        constraints["override_parameters"] = [
            item
            for item in constraints["override_parameters"]
            if not (item in dropped and item in approved_overrides)
        ]
    if isinstance(cli.get("parameters"), list):
        cli["parameters"] = [item for item in cli["parameters"] if item not in dropped]
    recovery_alias = {
        "worktree.status": "wt status",
        "worktree.prune": "wt prune",
        "worktree.rm": "wt rm",
    }.get(name)
    if recovery_alias is not None:
        for alias in cli.get("aliases", []):
            if isinstance(alias, dict) and alias.get("path") == recovery_alias:
                if isinstance(alias.get("parameters"), list):
                    alias["parameters"] = [
                        item for item in alias["parameters"] if item not in dropped
                    ]
    return candidate


def _approved_host_push_file(
    version: str, path: Path, old: dict[str, Any], new: dict[str, Any]
) -> bool:
    return (
        version == "2.1.0"
        and path == Path("docs/schemas/wire/v2.1.0/operation-catalog-v1.json")
        and _approved_host_push_draft(old, new)
    )


def _compare_parents_by_path(old: Any, new: Any, errors: list[str]) -> bool:
    """Match published CLI parent groups by ``path``, like operations by name.

    The parents are listed in path order, so a group added between two published ones (for
    example ``work outbox``) shifts every later index; a positional comparison would reject that
    additive change. A removed or changed parent still fails. Returns ``False`` (so the caller
    falls back to the strict positional comparison) when either side is not a list of uniquely
    ``path``-keyed objects."""

    def keyed(value: Any) -> dict[str, Any] | None:
        if not isinstance(value, list):
            return None
        rows = {item.get("path"): item for item in value if isinstance(item, dict)}
        paths_ok = all(isinstance(path, str) for path in rows)
        return rows if paths_ok and len(rows) == len(value) else None

    old_rows, new_rows = keyed(old), keyed(new)
    if old_rows is None or new_rows is None:
        return False
    for path in sorted(set(old_rows) - set(new_rows)):
        errors.append(f"$.cli_parents[path={path!r}]: published CLI parent was removed")
    for path in sorted(set(old_rows) & set(new_rows)):
        _compare_catalog_value(
            old_rows[path], new_rows[path], f"$.cli_parents[path={path!r}]", errors
        )
    return True


def catalog_compatibility_errors(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Return append-only, same-major compatibility failures for catalog data.

    Existing operation declarations and global projection policy are immutable within a major.
    A uniquely named, schema-valid operation may be appended because old readers ignore it.
    """
    errors: list[str] = []
    old_keys = set(old) - {"operations", "catalog_version"}
    new_keys = set(new) - {"operations", "catalog_version"}
    for key in sorted(old_keys - new_keys):
        errors.append(f"$.{key}: top-level field was removed")
    for key in sorted(new_keys - old_keys):
        errors.append(f"$.{key}: top-level field was added to the published catalog shape")
    for key in sorted(old_keys & new_keys):
        if key == "cli_parents" and _compare_parents_by_path(old[key], new[key], errors):
            continue
        _compare_catalog_value(old[key], new[key], f"$.{key}", errors)

    old_version = str(old.get("catalog_version", ""))
    new_version = str(new.get("catalog_version", ""))
    try:
        old_semver = _semver_tuple(old_version)
        new_semver = _semver_tuple(new_version)
        if old_semver[0] != new_semver[0] or new_semver < old_semver:
            errors.append(
                "$.catalog_version: same-major catalog version must not change major or move "
                f"backwards ({old_version!r} -> {new_version!r})"
            )
    except ValueError:
        errors.append(
            f"$.catalog_version: invalid semantic version change {old_version!r} -> {new_version!r}"
        )

    old_operations = _catalog_operations(old, "baseline", errors)
    new_operations = _catalog_operations(new, "candidate", errors)
    _catalog_projection_uniqueness(new_operations, errors)
    for name in sorted(set(old_operations) - set(new_operations)):
        errors.append(f"$.operations[name={name!r}]: canonical operation was removed")
    for name in sorted(set(old_operations) & set(new_operations)):
        if name == "host.provision" and _approved_host_push_draft(
            {"catalog_version": old_version, "operations": [old_operations[name]]},
            {"catalog_version": new_version, "operations": [new_operations[name]]},
        ):
            continue
        old_operation, new_operation = _approved_unhidden(
            name, old_operations[name], new_operations[name]
        )
        _compare_catalog_value(
            _without_approved_params(name, old_operation),
            _without_approved_params(name, new_operation),
            f"$.operations[name={name!r}]",
            errors,
        )
    return errors


PLUGIN_MANIFEST_ID = "urn:beadhive:wire-schema:plugin-manifest:1"

# bh-id160a (ADR docs/design/rust-front-end-python-payload-adr.md Decisions 3 and 8 as amended by
# A7, accepted by the operator 2026-12-01; bead acceptance under kickoff-approved epic bh-is01vy;
# confirm at its human review gate): plugin-manifest:1 gains exactly one optional, closed
# `runtime` member naming how an out-of-process bh-plugin/1 plugin is started. Every existing
# manifest stays valid. A manifest that declares `runtime` is refused by an older host's closed
# top level, which is the fail-closed outcome: an older host cannot spawn such a plugin anyway.
# The generic rule above still forbids an optional addition to a closed object; only this exact
# member is exempt, and only on the release that first adds it.
_APPROVED_MANIFEST_RUNTIME: dict[str, Any] = {
    "additionalProperties": False,
    "description": (
        "How an out-of-process plugin is started. Absent for a plugin loaded in process. The "
        "host spawns the executable, resolved by basename inside the plugin's own install "
        "directory (never an argv, shell command or path), and speaks the named protocol "
        "major with it on stdio; discovery never starts it."
    ),
    "properties": {
        "executable": {"pattern": "^[A-Za-z0-9][A-Za-z0-9._+-]*$", "type": "string"},
        "protocol": {"pattern": "^bh-plugin/[1-9][0-9]*$", "type": "string"},
    },
    "required": ["protocol", "executable"],
    "type": "object",
}


def _without_approved_manifest_runtime(
    artifact_id: str, old: dict[str, Any], new: dict[str, Any]
) -> dict[str, Any]:
    """Drop bh-id160a's approved optional ``runtime`` member (only when it matches exactly)."""
    if artifact_id != PLUGIN_MANIFEST_ID:
        return new
    old_properties = old.get("properties")
    new_properties = new.get("properties")
    if not isinstance(old_properties, dict) or not isinstance(new_properties, dict):
        return new
    if "runtime" in old_properties or "runtime" in new.get("required", []):
        return new
    if new_properties.get("runtime") != _APPROVED_MANIFEST_RUNTIME:
        return new
    candidate = deepcopy(new)
    del candidate["properties"]["runtime"]
    return candidate


def _defs_validator(schema: dict[str, Any], name: str) -> Draft202012Validator:
    """A validator for one ``$defs`` entry of ``schema``, resolving its local references."""
    return Draft202012Validator({"$defs": schema.get("$defs", {}), "$ref": f"#/$defs/{name}"})


def _port_artifact_id(capability: Any) -> str:
    """``worktree.manager@1`` -> ``urn:beadhive:wire-schema:port.worktree-manager:1``."""
    name, _, major = str(capability).rpartition("@")
    return f"{SCHEMA_ARTIFACT_PREFIX}port.{name.replace('.', '-')}:{major}"


def _first_error(validator: Draft202012Validator, value: Any) -> str | None:
    errors = sorted(validator.iter_errors(value), key=lambda error: list(error.absolute_path))
    if not errors:
        return None
    location = "".join(f"[{part!r}]" for part in errors[0].absolute_path)
    return f"{location or '$'}: {errors[0].message}"


#: Who may send each bh-plugin/1 method (requests and notifications).
_SENDER = {
    "initialize": "host",
    "shutdown": "host",
    "ping": "host",
    "capability/call": "host",
    "reader/read": "host",
    "reader/header-options": "host",
    "lifecycle/deliver": "host",
    "reader/credit": "host",
    "$/cancel": "host",
    "host/judge": "plugin",
    "reader/items": "plugin",
    "$/log": "plugin",
}


def _codec_refusal(value: Any) -> bool:
    """Whether the Path codec refuses something JSON Schema cannot see.

    A bytes-form path whose bytes are valid UTF-8 (not canonical), or contain NUL, and a
    string path containing NUL are schema-valid but refused with -32602 by the escape rule.
    """
    if isinstance(value, dict):
        if set(value) == {"bytes"} and isinstance(value["bytes"], str):
            try:
                raw = base64.b64decode(value["bytes"], validate=True)
            except (binascii.Error, ValueError):
                return True
            if b"\0" in raw:
                return True
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError:
                return False
            return True
        return any(_codec_refusal(item) for item in value.values())
    if isinstance(value, list):
        return any(_codec_refusal(item) for item in value)
    return isinstance(value, str) and "\0" in value


def plugin_conformance_errors(
    document: dict[str, Any], artifacts: dict[str, Artifact]
) -> list[str]:
    """Problems of a bh-plugin/1 conformance fixture document against its own release.

    Every recorded message must validate against plugin-protocol:1; a response is paired with
    the request it answers (each side numbers its own requests) and its result checked against
    the method's result shape, the port artifact's ``<method>.result`` or ``error.<kind>`` when
    the capability has one, and bh-judge:1 for ``host/judge``. Reader items must be
    bdlg-evidence:1 records. Path cases must carry a schema-valid wire value unless refused.
    """
    protocol = artifacts.get(PLUGIN_PROTOCOL_SCHEMA_ID)
    if protocol is None or protocol.artifact_type != JSON_SCHEMA_ARTIFACT:
        return [f"conformance fixtures require schema artifact {PLUGIN_PROTOCOL_SCHEMA_ID}"]
    if document.get("format_version") != 1:
        return ["format_version must be 1"]
    sessions = document.get("sessions")
    path_cases = document.get("path_cases")
    if not isinstance(sessions, list) or not sessions:
        return ["sessions must be a non-empty list"]
    if not isinstance(path_cases, list) or not path_cases:
        return ["path_cases must be a non-empty list"]
    schema = protocol.schema
    messages = Draft202012Validator(schema)
    results = {
        "initialize": _defs_validator(schema, "InitializeResult"),
        "capability/call": _defs_validator(schema, "CallResult"),
        "reader/read": _defs_validator(schema, "ReadResult"),
        "reader/header-options": _defs_validator(schema, "HeaderOptionsResult"),
        "lifecycle/deliver": _defs_validator(schema, "DeliverResult"),
        "host/judge": _defs_validator(schema, "HostJudgeResult"),
    }

    def schema_of(artifact_id: str) -> dict[str, Any] | None:
        artifact = artifacts.get(artifact_id)
        if artifact is None or artifact.artifact_type != JSON_SCHEMA_ARTIFACT:
            return None
        return artifact.schema

    evidence = schema_of(BDLG_EVIDENCE_SCHEMA_ID)
    judge = schema_of(BH_JUDGE_SCHEMA_ID)
    errors: list[str] = []
    names: set[str] = set()
    path_def = _defs_validator(schema, "Path")
    for case in path_cases:
        name = str(case.get("name", ""))
        if not name or name in names:
            errors.append(f"path case names must be unique and non-empty: {name!r}")
        names.add(name)
        try:
            value = json.loads(str(case.get("wire_json")))
        except json.JSONDecodeError as exc:
            errors.append(f"path case {name}: wire_json is not JSON: {exc}")
            continue
        if "os_bytes_hex" in case:
            if problem := _first_error(path_def, value):
                errors.append(f"path case {name}: {problem}")
        elif not case.get("refused"):
            errors.append(f"path case {name}: needs os_bytes_hex or a refused reason")

    for session in sessions:
        name = str(session.get("name", ""))
        if not name or name in names:
            errors.append(f"session names must be unique and non-empty: {name!r}")
        names.add(name)
        exchange = session.get("exchange")
        if not isinstance(exchange, list) or not exchange:
            errors.append(f"session {name}: exchange must be a non-empty list")
            continue
        outstanding: dict[tuple[str, Any], dict[str, Any]] = {}
        for index, entry in enumerate(exchange):
            where = f"session {name} #{index}"
            sender = entry.get("from") if isinstance(entry, dict) else None
            message = entry.get("message") if isinstance(entry, dict) else None
            if sender not in ("host", "plugin") or not isinstance(message, dict):
                errors.append(f"{where}: an entry is {{from: host|plugin, message: object}}")
                continue
            if problem := _first_error(messages, message):
                errors.append(f"{where}: {problem}")
                continue
            method = message.get("method")
            params = message.get("params") or {}
            if method is not None and _SENDER.get(method, sender) != sender:
                errors.append(f"{where}: {method} is sent by the {_SENDER[method]}, not {sender}")
                continue
            if method is not None and "id" in message:
                outstanding[(sender, message["id"])] = message
                continue
            if method == "reader/items" and evidence is not None:
                for item in params.get("items", []):
                    if problem := _first_error(Draft202012Validator(evidence), item):
                        errors.append(f"{where}: item: {problem}")
                continue
            if method is not None:
                continue
            other = "plugin" if sender == "host" else "host"
            request = outstanding.pop((other, message.get("id")), None)
            if request is None:
                errors.append(f"{where}: answers no outstanding {other} request")
                continue
            answered = request.get("method")
            call = request.get("params") or {}
            port_id = _port_artifact_id(call.get("capability"))
            port = schema_of(port_id) if answered == "capability/call" else None
            payload: tuple[dict[str, Any], Any] | None = None
            if port is not None:
                payload = (port, call)
            elif answered == "host/judge" and judge is not None:
                payload = (judge, call.get("query"))
            if payload is not None:
                # Params a peer answered must be valid payload; params it refused as invalid
                # (-32602) must not be: the fixture and the payload artifact agree.
                refused = message.get("error", {}).get("code") == -32602
                problem = _first_error(Draft202012Validator(payload[0]), payload[1])
                if refused and problem is None and not _codec_refusal(payload[1]):
                    errors.append(f"{where}: -32602 for params the payload schema accepts")
                elif not refused and problem is not None and "result" in message:
                    errors.append(f"{where}: {answered} params: {problem}")
            if "result" in message and answered in results:
                if problem := _first_error(results[answered], message["result"]):
                    errors.append(f"{where}: {answered} result: {problem}")
                elif port is not None and (
                    problem := _first_error(
                        _defs_validator(port, f"{call.get('method')}.result"),
                        message["result"]["value"],
                    )
                ):
                    errors.append(f"{where}: {port_id} result: {problem}")
                elif answered == "host/judge" and judge is not None:
                    if problem := _first_error(Draft202012Validator(judge), message["result"]):
                        errors.append(f"{where}: host/judge result: {problem}")
            elif "error" in message and port is not None:
                kind = (message["error"].get("data") or {}).get("kind")
                if f"error.{kind}" in port.get("$defs", {}):
                    data = message["error"]["data"]
                    if problem := _first_error(_defs_validator(port, f"error.{kind}"), data):
                        errors.append(f"{where}: {port_id} error: {problem}")
        if outstanding:
            errors.append(
                f"session {name}: requests never answered: {sorted(map(str, outstanding))}"
            )
    return errors


def plugin_conformance_compatibility_errors(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Within a major a published conformance case is never dropped (fewer cases weaken it)."""

    def names(document: dict[str, Any]) -> set[str]:
        rows = [*document.get("sessions", []), *document.get("path_cases", [])]
        return {str(row.get("name")) for row in rows}

    return [f"conformance case {name!r} removed" for name in sorted(names(old) - names(new))]


def compare_releases(old: Release, new: Release) -> list[str]:
    if old.major != new.major:
        return []
    errors: list[str] = []
    for artifact_id, old_artifact in old.artifacts.items():
        new_artifact = new.artifacts.get(artifact_id)
        if new_artifact is None:
            errors.append(f"{artifact_id}: artifact removed within major {old.major}")
            continue
        if old_artifact.contract_version != new_artifact.contract_version:
            errors.append(f"{artifact_id}: contract_version changed within the same release major")
        if old_artifact.artifact_type != new_artifact.artifact_type:
            errors.append(
                f"{artifact_id}: artifact type changed from {old_artifact.artifact_type} "
                f"to {new_artifact.artifact_type}"
            )
            continue
        comparator = {
            CATALOG_DATA_ARTIFACT: catalog_compatibility_errors,
            PLUGIN_CONFORMANCE_DATA_ARTIFACT: plugin_conformance_compatibility_errors,
        }.get(old_artifact.artifact_type, compatibility_errors)
        new_document = _without_approved_manifest_runtime(
            artifact_id, old_artifact.document, new_artifact.document
        )
        errors.extend(
            f"{artifact_id} {error}" for error in comparator(old_artifact.document, new_document)
        )
    return errors


def _merge_base(root: Path, ref: str) -> str | None:
    result = subprocess.run(
        ["git", "merge-base", "HEAD", ref], cwd=root, check=False, capture_output=True, text=True
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _baseline_has_wire_index(root: Path, commit: str) -> bool:
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{commit}:{WIRE_INDEX.as_posix()}"],
        cwd=root,
        check=False,
        capture_output=True,
    )
    return result.returncode == 0


def run(root: Path, base_ref: str, *, baseline_reader: Reader | None = None) -> int:
    """Validate the working tree at ``root`` against the baseline and return the exit status.

    Without ``baseline_reader`` the baseline is the merge base with ``base_ref`` read through
    git.  Passing a reader (for example a ``FilesystemReader`` over a baseline copy) skips git.
    """
    git_reader: GitReader | None = None
    try:
        candidate_reader = FilesystemReader(root)
        candidate = load_repository(candidate_reader)
        if baseline_reader is None:
            base_commit = _merge_base(root, base_ref)
            if base_commit is None or not _baseline_has_wire_index(root, base_commit):
                print(f"wire-schema-compat: initial release validated; no baseline at {base_ref!r}")
                return 0
            baseline_reader = git_reader = GitReader(root, base_commit)
        baseline = load_repository(baseline_reader, require_deprecation_marks=False)
        if baseline.latest is None:
            print(
                f"wire-schema-compat: {candidate.latest.version} validated as the new supported "
                f"baseline; no supported release at {base_ref!r}"
            )
            return 0
        errors: list[str] = []
        for version, old_release in baseline.releases.items():
            new_release = candidate.releases.get(version)
            if new_release is None:
                errors.append(f"published release {version} was removed")
                continue
            if old_release.manifest_path != new_release.manifest_path:
                errors.append(f"published release {version} manifest path changed")
            for path in old_release.files:
                if baseline_reader.read(path) != candidate_reader.read(path):
                    if _approved_host_push_file(
                        version,
                        path,
                        _load_json(baseline_reader, path),
                        _load_json(candidate_reader, path),
                    ):
                        continue
                    errors.append(f"published release file was modified in place: {path}")
        errors.extend(compare_releases(baseline.latest, candidate.latest))
        if _semver_tuple(candidate.latest.version) < _semver_tuple(baseline.latest.version):
            errors.append("wire index latest moved backwards")
        if errors:
            print("wire-schema-compat: incompatible change:", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            return 1
        print(
            f"wire-schema-compat: {baseline.latest.version} -> "
            f"{candidate.latest.version} is fully compatible"
        )
        return 0
    except (ValueError, KeyError) as exc:
        print(f"wire-schema-compat: invalid release: {exc}", file=sys.stderr)
        return 2
    finally:
        if git_reader is not None:
            git_reader.close()


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    return run(root, os.environ.get("BH_WIRE_SCHEMA_BASE_REF", "main"))


if __name__ == "__main__":
    raise SystemExit(main())
