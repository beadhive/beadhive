"""Pure validation of persisted HQ documents before publication and on read.

The settings JSON Schema is generated from the canonical Pydantic contract. It
checks raw wire types before Pydantic's settings coercion; pure resolution then
checks field and cross-field policy without consulting ambient settings sources.
No validated document is rewritten or normalized here.
"""

from __future__ import annotations

import json
import re
import threading
import tomllib
from collections import OrderedDict
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import ValidationError
from ruamel.yaml import YAML

from .beadyard_identity import DOCUMENT_PATH, BeadyardIdentityError, parse_document
from .complexity import tier_names
from .hive_schema_contracts import HiveSchemaRecord
from .host_manifest_contracts import DEPRECATED_ROLE_ALIASES, HostManifest
from .modules.config.adapters import validation_verdicts
from .modules.config.application import plugin_settings
from .modules.config.application.resolution import (
    ConfigResolutionError,
    ResolutionInputs,
    resolve_config,
)
from .modules.config.contracts import (
    HIVE_PLUGINS_HINT,
    SCHEMA_VERSION,
    BeadhiveConfig,
    LegacyBeadsConfig,
    ManagedRepoEntry,
    RoutingTierConfig,
    iter_schema_fields,
)
from .modules.config.domain.ports import FleetConfigDocument, ordered_documents_digest

_HOST_PATH = re.compile(r"hosts/([A-Za-z0-9_-]+)\.yaml\Z")
_HIVE_PATH = re.compile(r"hives/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)\.yaml\Z")
_WORKSPACE_PATH = re.compile(r"workspace(?:-[A-Za-z0-9_-]+)?\.toml\Z")
_PROVIDERS = frozenset({"github", "gitlab", "gitea"})
_PROVIDER_STRINGS = frozenset({"name", "path", "url", "env_var"})
_PROVIDER_LISTS = frozenset({"include", "exclude"})


class DocumentValidationError(ValueError):
    """A value-free, path-specific failure of a persisted document contract."""

    def __init__(self, kind: str, path: str, code: str, hint: str = ""):
        self.kind, self.path, self.code, self.hint = kind, path, code, hint
        text = f"{kind} document invalid at {path}: {code}"
        super().__init__(f"{text}: {hint}" if hint else text)


@lru_cache(maxsize=1)
def _settings_validator() -> Draft202012Validator:
    # The official v1 JSON Schema is a published compatibility artifact. Its
    # historical before-validators advertised the *output* enum shape, while
    # persisted YAML supplies canonical tier names and legacy empty literals.
    # Derive only those input exceptions from the canonical validators for this
    # private raw-input gate; leave the public wire schema unchanged.
    schema = BeadhiveConfig.model_json_schema()
    routing = schema["$defs"]["RoutingTierConfig"]["properties"]
    tier_fields = RoutingTierConfig.__pydantic_decorators__.field_validators[
        "_canonical_complexity_tier"
    ].info.fields
    for field in tier_fields:
        routing[field] = {"type": "string", "enum": list(tier_names())}
    repo = schema["$defs"]["ManagedRepoEntry"]["properties"]
    empty_fields = ManagedRepoEntry.__pydantic_decorators__.field_validators[
        "_empty_string_is_unset"
    ].info.fields
    for field in empty_fields:
        repo[field]["anyOf"].append({"const": ""})
    beads = schema["$defs"]["LegacyBeadsConfig"]["properties"]
    legacy_engine_fields = LegacyBeadsConfig.__pydantic_decorators__.field_validators[
        "_empty_engine_is_default"
    ].info.fields
    for field in legacy_engine_fields:
        beads[field]["anyOf"].append({"const": ""})
    # `work.runtime` is syntax-only at load (names plugins register are checked where the value
    # is used), so the private raw gate drops the published built-in enum for every scope that
    # embeds WorkConfig (host, and per-hive ManagedRepoEntry.work).
    schema["$defs"]["WorkConfig"]["properties"]["runtime"] = {"type": "string", "minLength": 1}
    return Draft202012Validator(schema)


@lru_cache(maxsize=1)
def _host_validator() -> Draft202012Validator:
    schema = HostManifest.model_json_schema()
    # The canonical before-validator still accepts these explicitly deprecated
    # spellings so existing enrolled hosts remain readable until re-recorded.
    schema["properties"]["role"]["enum"].extend(DEPRECATED_ROLE_ALIASES)
    return Draft202012Validator(schema)


@lru_cache(maxsize=1)
def _hive_validator() -> Draft202012Validator:
    return Draft202012Validator(HiveSchemaRecord.model_json_schema())


def _schema_hint(path: tuple) -> str:
    """The value-free rule behind a refusal at ``path``, where it is worth stating."""
    per_hive_plugins = len(path) == 3 and path[0] == "managed_repos" and path[2] == "plugins"
    return HIVE_PLUGINS_HINT if per_hive_plugins else ""


def _check_raw_schema(kind: str, validator: Draft202012Validator, raw: Mapping) -> None:
    for violation in validator.iter_errors(raw):
        raise DocumentValidationError(
            kind,
            _safe_path(violation.absolute_path),
            f"schema_{violation.validator}",
            _schema_hint(tuple(violation.absolute_path)),
        ) from None


def _type_failure(kind: str, exc: ValidationError) -> DocumentValidationError:
    first = exc.errors(include_input=False, include_context=False, include_url=False)[0]
    path = _safe_path(first["loc"])
    return DocumentValidationError(kind, path, f"validation_{first['type']}")


@lru_cache(maxsize=1)
def _known_path_parts() -> frozenset[str]:
    return (
        frozenset(
            part.removesuffix("[]")
            for field in iter_schema_fields()
            for part in field.path.split(".")
        )
        | frozenset(HostManifest.model_fields)
        | frozenset(HiveSchemaRecord.model_fields)
    )


def _safe_path(parts) -> str:
    # Dynamic map keys and array values come from operator input and can carry
    # credentials. Only canonical field names may appear in diagnostics.
    return (
        ".".join(
            str(part) if isinstance(part, str) and part in _known_path_parts() else "<item>"
            for part in parts
        )
        or "<root>"
    )


#: Scopes whose EMPTY document has validated. With no keys the result depends only on the
#: schema and defaults (no env, no credentials), so it cannot change within a process; it was
#: about 30 ms, paid twice per subprocess a bh process without config files spawns (``run``
#: resolves ``GIT_WORKSPACE`` from the config), e.g. a sandboxed HQ frame (bh-fz61i).
_EMPTY_VALID: set[str] = set()


def validate_settings_mapping(document: Mapping[str, Any], *, scope: str) -> None:
    """Validate a HOST or FLEET fragment without env, credentials, or HOST bootstrap.

    A missing version is legacy input, checked against today's full canonical
    contract without adding a stamp. Every explicitly declared version must be
    the current positive integer, including when it appears in a HOST fragment.
    """

    if scope not in {"host", "fleet"}:
        raise ValueError("settings scope must be host or fleet")
    if not isinstance(document, Mapping):
        raise DocumentValidationError(scope, "<root>", "mapping_required")
    if not document and scope in _EMPTY_VALID:
        return
    _validate_mapping(document, scope=scope)
    if not document:
        _EMPTY_VALID.add(scope)


def _validate_mapping(document: Mapping[str, Any], *, scope: str) -> None:
    if "schema_version" in document:
        version = document["schema_version"]
        if type(version) is not int or version != SCHEMA_VERSION:
            raise DocumentValidationError(scope, "schema_version", "unsupported_schema_version")
    _check_raw_schema(scope, _settings_validator(), document)
    try:
        if scope == "fleet":
            resolve_config(ResolutionInputs(fleet=document))
        else:
            resolve_config(ResolutionInputs(host=document))
    except ConfigResolutionError as exc:
        first = exc.diagnostics[0]
        # Keep the established actionable hint for this canonical cross-field
        # rejection without rendering the rejected root path or other values.
        code = first.code
        if first.path == "git_workspace" and code == "validation_value_error":
            code = "internal_root_forbidden_use_BH_HOME"
        raise DocumentValidationError(
            scope, _safe_path(first.path.split(".")), code, first.hint
        ) from None


def _parse_yaml(content: str, kind: str) -> Mapping[str, Any]:
    try:
        yaml = YAML(typ="safe", pure=True)
        yaml.allow_duplicate_keys = False
        parsed = yaml.load(content)
    except Exception:
        raise DocumentValidationError(kind, "<root>", "yaml_syntax") from None
    if not isinstance(parsed, Mapping):
        raise DocumentValidationError(kind, "<root>", "mapping_required")
    return parsed


FLEET_JSON_PATH = "fleet.json"


#: Largest magnitude a float64 holds exactly (2**53 - 1).
_MAX_SAFE_INT = 2**53 - 1


def _json_safe(node: Any) -> Any:
    """Plain JSON data only: a YAML value JSON cannot carry exactly is refused, never coerced."""
    if node is None or isinstance(node, (bool, str)):
        return node
    if isinstance(node, int):
        # A Go/JS float64 reader loses integers beyond 2**53 silently; the fleet schema does not
        # bound integers, so refuse rather than publish a projection a reader would misread.
        if abs(node) > _MAX_SAFE_INT:
            raise DocumentValidationError("fleet_json", "<root>", "integer_out_of_safe_range")
        return node
    if isinstance(node, float):
        if node != node or node in (float("inf"), float("-inf")):
            raise DocumentValidationError("fleet_json", "<root>", "non_finite_number")
        return node
    if isinstance(node, Mapping):
        if not all(isinstance(key, str) for key in node):
            raise DocumentValidationError("fleet_json", "<root>", "non_string_key")
        return {key: _json_safe(value) for key, value in node.items()}
    if isinstance(node, (list, tuple)):
        return [_json_safe(item) for item in node]
    raise DocumentValidationError("fleet_json", "<root>", "non_json_value")


def canonical_fleet_json(fleet_yaml: str) -> str:
    """The canonical JSON projection of ``fleet.yaml`` (the ``fleet.json`` document, bh-vrqne).

    Canonical means the ruamel safe, duplicate-key-refusing load of ``fleet.yaml`` (the same load
    :func:`validate_document` applies) dumped with sorted keys, compact ``(",", ":")`` separators,
    ``ensure_ascii=False`` (raw UTF-8, not ``\\u`` escapes), ``allow_nan=False`` and NO trailing
    newline: the convention of the repo's other canonical-JSON helpers. A value JSON cannot carry
    exactly (a YAML date or timestamp, a non-string key, NaN/Infinity) raises
    :class:`DocumentValidationError` rather than being coerced, so no projection can diverge
    silently from the YAML.
    """
    parsed = _json_safe(_parse_yaml(fleet_yaml, "fleet"))
    return json.dumps(
        parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def with_fleet_json(
    documents: tuple[FleetConfigDocument, ...],
) -> tuple[FleetConfigDocument, ...]:
    """``documents`` with ``fleet.json`` regenerated from ``fleet.yaml``, right after it.

    Any incoming ``fleet.json`` is dropped and recomputed (a caller republishing a read-back
    snapshot never carries a stale one); idempotent. Placement after ``fleet.yaml`` is
    deterministic and keeps the beadyard identity document last. ``fleet.yaml`` is NOT validated
    here: callers validate first, so a refused fleet never gets a projection. No ``fleet.yaml``
    returns the documents unchanged for the caller's own refusal.
    """
    base = tuple(doc for doc in documents if doc.path != FLEET_JSON_PATH)
    fleet = next((doc for doc in base if doc.path == "fleet.yaml"), None)
    if fleet is None:
        return base
    projection = FleetConfigDocument(FLEET_JSON_PATH, canonical_fleet_json(fleet.content))
    index = base.index(fleet) + 1
    return (*base[:index], projection, *base[index:])


def _validate_fleet_json(content: str) -> None:
    try:
        parsed = json.loads(content)
    except ValueError:
        raise DocumentValidationError("fleet_json", "<root>", "json_syntax") from None
    if not isinstance(parsed, dict):
        raise DocumentValidationError("fleet_json", "<root>", "mapping_required")


def _validate_workspace(content: str) -> None:
    try:
        parsed = tomllib.loads(content)
    except (ValueError, UnicodeError):
        raise DocumentValidationError("workspace", "<root>", "toml_syntax") from None
    providers = parsed.get("provider", [])
    if not isinstance(providers, list):
        raise DocumentValidationError("workspace", "provider", "array_required")
    for index, entry in enumerate(providers):
        path = f"provider.{index}"
        if not isinstance(entry, dict):
            raise DocumentValidationError("workspace", path, "mapping_required")
        if not isinstance(entry.get("provider"), str) or entry["provider"] not in _PROVIDERS:
            raise DocumentValidationError("workspace", path + ".provider", "unknown_provider")
        for key in ("name", "path"):
            if key not in entry:
                raise DocumentValidationError("workspace", path + "." + key, "required")
        for key in _PROVIDER_STRINGS & entry.keys():
            if not isinstance(entry[key], str):
                raise DocumentValidationError("workspace", path + "." + key, "string_required")
        for key in _PROVIDER_LISTS & entry.keys():
            if not isinstance(entry[key], list) or any(
                not isinstance(item, str) for item in entry[key]
            ):
                raise DocumentValidationError(
                    "workspace", path + "." + key, "string_array_required"
                )
        bool_keys = {"auth_http"}
        if entry["provider"] in {"github", "gitea"}:
            bool_keys.add("skip_forks")
        for key in bool_keys & entry.keys():
            if type(entry[key]) is not bool:
                raise DocumentValidationError("workspace", path + "." + key, "bool_required")
        # Unknown keys are opaque and ignored by pinned git-workspace 1.10.1.


def validate_document(path: str, content: str) -> None:
    """Validate one canonical HQ document without changing its content."""

    if not isinstance(path, str) or not isinstance(content, str):
        raise DocumentValidationError("document", "<root>", "path_or_content_type")
    if path == DOCUMENT_PATH:
        try:
            parse_document(content)
        except BeadyardIdentityError:
            raise DocumentValidationError("beadyard", "beadyard_id", "canonical_uuid4") from None
        return
    if path == "fleet.yaml":
        validate_settings_mapping(_parse_yaml(content, "fleet"), scope="fleet")
        return
    if path == FLEET_JSON_PATH:
        _validate_fleet_json(content)
        return
    if match := _HOST_PATH.fullmatch(path):
        raw = dict(_parse_yaml(content, "host"))
        # Existing hosts.load and fleet_roster.load read an unstamped legacy
        # manifest as active, including older pre-frame records.
        raw.setdefault("state", "active")
        _check_raw_schema("host", _host_validator(), raw)
        try:
            manifest = HostManifest.model_validate(raw)
        except ValidationError as exc:
            raise _type_failure("host", exc) from None
        if manifest.host_id != match.group(1):
            raise DocumentValidationError("host", "host_id", "path_identity_mismatch")
        return
    if match := _HIVE_PATH.fullmatch(path):
        raw = _parse_yaml(content, "hive")
        _check_raw_schema("hive", _hive_validator(), raw)
        try:
            record = HiveSchemaRecord.model_validate(raw)
        except ValidationError as exc:
            raise _type_failure("hive", exc) from None
        if (record.provider, record.org, record.repo) != match.groups():
            raise DocumentValidationError("hive", "identity", "path_identity_mismatch")
        return
    if _WORKSPACE_PATH.fullmatch(path):
        _validate_workspace(content)
        return
    if path == "allowed_signers":
        from .signer_policy import SignerPolicyError, validate_allowed_signers

        try:
            validate_allowed_signers(content)
        except SignerPolicyError as exc:
            raise DocumentValidationError("allowed_signers", f"line.{exc.line}", exc.code) from None
        return
    raise DocumentValidationError("document", "<root>", "unsupported_path")


def validate_documents(documents: tuple[FleetConfigDocument, ...]) -> bool:
    """Validate every ordered raw document; never derive a replacement snapshot.

    ``False``: the per-document checks were remembered from an earlier process, not run."""

    if not isinstance(documents, tuple):
        raise DocumentValidationError("snapshot", "<root>", "tuple_required")
    # Each document's own checks are remembered for these exact ordered bytes (bh-kynhns);
    # the checks across documents run every time.
    key = validation_verdicts.documents_key(documents)
    remembered = validation_verdicts.passed("documents", key)
    seen: set[str] = set()
    for document in documents:
        if not isinstance(document, FleetConfigDocument):
            raise DocumentValidationError("snapshot", "<root>", "document_required")
        if not isinstance(document.path, str):
            raise DocumentValidationError("snapshot", "<root>", "document_path_type")
        if document.path in seen:
            raise DocumentValidationError("snapshot", "<root>", "duplicate_path")
        seen.add(document.path)
        if not remembered:
            validate_document(document.path, document.content)
    if "fleet.yaml" not in seen:
        raise DocumentValidationError("snapshot", "fleet.yaml", "required")
    _check_fleet_json_matches(documents)
    if remembered:
        return False
    validation_verdicts.record("documents", key)
    return True


def _check_fleet_json_matches(documents: tuple[FleetConfigDocument, ...]) -> None:
    """A present ``fleet.json`` must be exactly the projection of the ``fleet.yaml`` beside it."""
    projection = next((doc for doc in documents if doc.path == FLEET_JSON_PATH), None)
    if projection is None:
        return
    fleet = next(doc for doc in documents if doc.path == "fleet.yaml")
    if projection.content != canonical_fleet_json(fleet.content):
        raise DocumentValidationError("fleet_json", "<root>", "projection_mismatch")


def _fleet_mapping(documents: tuple[FleetConfigDocument, ...]) -> Mapping[str, Any]:
    content = next((doc.content for doc in documents if doc.path == "fleet.yaml"), None)
    if content is None:
        return {}
    try:
        return _parse_yaml(content, "fleet")
    except DocumentValidationError:
        return {}  # an unreadable previous carrier (repair): every setting counts as changed


def check_publication_plugin_settings(
    documents: tuple[FleetConfigDocument, ...],
    previous: tuple[FleetConfigDocument, ...] = (),
) -> None:
    """Refuse a PUBLICATION whose changed third-party plugin settings fail the plugin's check.

    Publication only, and beside :func:`validate_document` rather than inside it: reading a
    committed document must stay a pure function of its bytes, so a plugin installed on a reader
    can never make the fleet config unreadable. The check is the one the publisher has installed;
    settings this publication leaves unchanged from ``previous`` are not judged again.
    """
    problems = plugin_settings.publication_problems(
        _fleet_mapping(previous), _fleet_mapping(documents)
    )
    if problems:
        raise DocumentValidationError(
            "fleet",
            problems[0].shown,
            "plugin_settings_refused",
            "; ".join(row.render() for row in problems),
        )


#: Ordered-snapshot digests that already passed :func:`validate_documents` in this process.
#: Bounded: only the current committed revision (plus a few just-superseded ones) is useful.
_VALIDATED_SNAPSHOTS_MAX = 8
_validated_snapshots: OrderedDict[str, None] = OrderedDict()
_validated_snapshots_lock = threading.Lock()


def validate_documents_memoized(documents: tuple[FleetConfigDocument, ...]) -> None:
    """:func:`validate_documents`, skipping a byte-identical snapshot already proven valid.

    Validation is a pure function of the ordered ``(path, content)`` pairs (no env, clock,
    or ambient settings), so a *success* is keyed by their canonical ordered digest. A
    failure is never memoized and any content/order/path change is a new key, so this only
    removes repeated parsing of the same committed revision (bh-931we: ~66 YAML parses per
    SQL-backed ``config.load()``). It caches no snapshot: callers still read and requalify
    the committed revision, floor and finite validity on every call.
    """
    if not isinstance(documents, tuple) or not all(
        isinstance(item, FleetConfigDocument)
        and isinstance(item.path, str)
        and isinstance(item.content, str)
        for item in documents
    ):
        validate_documents(documents)  # the canonical typed diagnostics
        return
    key = ordered_documents_digest(documents)
    with _validated_snapshots_lock:
        if key in _validated_snapshots:
            _validated_snapshots.move_to_end(key)
            return
    if validate_documents(documents) is False:
        return  # as for the carrier: a remembered pass is not a live one to memoize
    with _validated_snapshots_lock:
        _validated_snapshots[key] = None
        while len(_validated_snapshots) > _VALIDATED_SNAPSHOTS_MAX:
            _validated_snapshots.popitem(last=False)


def clear_validated_snapshots() -> None:
    """Forget every memoized validation success (tests / explicit invalidation)."""
    with _validated_snapshots_lock:
        _validated_snapshots.clear()


def validate_repair_carrier(documents: tuple[FleetConfigDocument, ...]) -> None:
    """Check a privileged opaque repair view without granting settings validity.

    A malformed declared schema may be repaired, but the carrier still has to
    be bounded, parseable, on an allowed path, and free of embedded credentials.
    The bytes and order are left untouched.
    """
    if not isinstance(documents, tuple) or not documents:
        raise DocumentValidationError("snapshot", "<root>", "tuple_required")
    seen: set[str] = set()
    size = 0

    def reject_secrets(node: Any) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                if re.fullmatch(
                    r"(?i)(?:password|secret|token|api[_-]?key|private[_-]?key|credential)",
                    str(key),
                ):
                    raise DocumentValidationError("snapshot", "<root>", "credential_key")
                reject_secrets(value)
        elif isinstance(node, list):
            for item in node:
                reject_secrets(item)
        elif isinstance(node, str) and re.search(r"://[^/@\s]+:[^/@\s]+@", node):
            raise DocumentValidationError("snapshot", "<root>", "credential_uri")

    for document in documents:
        if not isinstance(document, FleetConfigDocument) or not isinstance(document.content, str):
            raise DocumentValidationError("snapshot", "<root>", "document_required")
        path = document.path
        if not isinstance(path, str) or path in seen:
            raise DocumentValidationError("snapshot", "<root>", "duplicate_or_invalid_path")
        seen.add(path)
        size += len(path.encode("utf-8")) + len(document.content.encode("utf-8"))
        if size > 4 * 1024 * 1024:
            raise DocumentValidationError("snapshot", "<root>", "size_bound")
        if path == "allowed_signers":
            if "PRIVATE KEY" in document.content:
                raise DocumentValidationError("snapshot", "<root>", "private_key")
            continue
        if path == DOCUMENT_PATH:
            validate_document(path, document.content)
            continue
        if path == FLEET_JSON_PATH:
            _validate_fleet_json(document.content)
            continue
        if _WORKSPACE_PATH.fullmatch(path):
            try:
                parsed = tomllib.loads(document.content)
            except (ValueError, UnicodeError):
                raise DocumentValidationError("snapshot", "<root>", "toml_syntax") from None
        elif path == "fleet.yaml" or _HOST_PATH.fullmatch(path) or _HIVE_PATH.fullmatch(path):
            parsed = _parse_yaml(document.content, "snapshot")
        else:
            raise DocumentValidationError("snapshot", "<root>", "unsupported_path")
        reject_secrets(parsed)
    if "fleet.yaml" not in seen:
        raise DocumentValidationError("snapshot", "fleet.yaml", "required")


__all__ = (
    "FLEET_JSON_PATH",
    "DocumentValidationError",
    "canonical_fleet_json",
    "check_publication_plugin_settings",
    "with_fleet_json",
    "clear_validated_snapshots",
    "validate_document",
    "validate_documents",
    "validate_documents_memoized",
    "validate_repair_carrier",
    "validate_settings_mapping",
)
