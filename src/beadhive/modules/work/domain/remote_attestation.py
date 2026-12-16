"""The signed-shape wire documents: ``remote-verdict-v2`` and ``remote-attestation-v1``.

The remote-verdict trust ADR (``docs/design/remote-verdict-trust-adr.md``, section 6) defines two
wire documents beside the advisory v1 contract of :mod:`.remote_validation`:

* **a. The shard verdict, ``remote-verdict-v2``** (:func:`remote_verdict_v2_json_schema`): what
  one shard job knows about its own run.  It is the v1 advisory verdict with ``backend``
  replaced by ``producer`` (``{backend: <routing entry name>, type: <backend type>}``) and with
  the key's unexpanded ``cmd`` and its ``cmd_hash``, the shard's ``fence`` proof, its
  ``runner``, what it did with the ``cache``, one ``junit_sha256`` digest per JUnit report and
  the folded ``result_protocol``.  ``schema`` is the constant ``2``; a v1 reader (``schema``
  const 1, no unknown fields) refuses it rather than misreading it.  It stays unsigned and
  relayed: the aggregate job folds the shard verdicts into the key attestation.
* **b. The key attestation, ``remote-attestation-v1``** (:func:`remote_attestation_json_schema`):
  written once per key by the aggregate (signing) job after it reconciles the shards, and signed
  as one subject of the run's one attestation.  ``schema`` is the constant
  ``"beadhive.remote-attestation/v1"``.

Both schemas are rendered from the constants here and published under ``docs/schemas/`` beside
the v1 schemas by ``uv run python -m beadhive.bootstrap.remote_validation schemas docs/schemas``.
The Python parsers (:func:`parse_remote_verdict_v2`, :func:`parse_remote_attestation`) validate
a document against the SAME schema dict with a small standard-library interpreter of the JSON
Schema keywords those schemas use (:func:`schema_problems`), then add the rules JSON Schema cannot
express: ``cmd_hash`` is ``sha256(cmd)[:16]`` (:func:`command_hash`, the ledger's ``cmd_hash``);
a v2 verdict's ``junit_sha256`` names exactly the reports in ``junit``; an attestation's per-shard
lists name each shard index once, within ``shards.count``.  One definition, two readers.

Validity is not acceptance.  A document that parses may still be advisory: the trust seam
(``modules.work.contracts.trust_seam``) and the verifier decide whether it counts (trust ADR
sections 1, 5 and 7).  The schemas only refuse what is malformed or self-contradictory.

Pure: standard library and :mod:`.remote_validation` only; no I/O.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Literal

from . import remote_validation as contract

__all__ = [
    "ATTESTATION_FENCE_STATES",
    "ATTESTATION_OUTCOMES",
    "ATTESTATION_SCHEMA",
    "ATTESTATION_SCHEMA_FILE",
    "BACKEND_TYPES",
    "CACHE_MODES",
    "CMD_HASH_PATTERN",
    "FENCE_CHECKS",
    "REMOTE_BACKEND_TYPES",
    "RESULT_PROTOCOL_VERDICTS",
    "SHA256_PATTERN",
    "SHARD_FENCE_STATES",
    "VERDICT_V2_REQUIRED_FIELDS",
    "VERDICT_V2_SCHEMA_FILE",
    "VERDICT_V2_SCHEMA_VERSION",
    "BackendType",
    "RemoteAttestationError",
    "RemoteVerdictV2Error",
    "attestation_text",
    "command_hash",
    "fence_for_key",
    "parse_fence_not_applicable_keys",
    "parse_remote_attestation",
    "parse_remote_verdict_v2",
    "published_schemas",
    "remote_attestation_json_schema",
    "remote_verdict_v2_json_schema",
    "schema_problems",
    "verdict_v2_text",
]

# ---- names and enumerations -----------------------------------------------------------------

#: Every backend type of the trust ADR ("Terms"): ``producer.type``.  Forgejo is a variant of
#: ``gitea-act``, not a type of its own.  ``hyperqueue`` and ``k8s-kueue`` are reserved.
BackendType = Literal["local", "gh-actions", "gitea-act", "hyperqueue", "k8s-kueue"]
BACKEND_TYPES: tuple[BackendType, ...] = (
    "local",
    "gh-actions",
    "gitea-act",
    "hyperqueue",
    "k8s-kueue",
)
#: The types a remote document may name: a ``local`` run never writes one (and the verifier
#: refuses ``local`` as an attestation's producer, trust ADR section 6b).
REMOTE_BACKEND_TYPES: tuple[BackendType, ...] = tuple(t for t in BACKEND_TYPES if t != "local")

VERDICT_V2_SCHEMA_VERSION = 2
ATTESTATION_SCHEMA = "beadhive.remote-attestation/v1"
VERDICT_V2_SCHEMA_FILE = "remote-verdict-v2.schema.json"
ATTESTATION_SCHEMA_FILE = "remote-attestation-v1.schema.json"

#: A shard's fence state (section 6a); ``not-applicable`` for keys with no fenced leg.
SHARD_FENCE_STATES = ("fenced", "unfenced", "not-applicable")
#: The attestation's folded fence state (section 6b): ``mixed`` when the shards disagree.
ATTESTATION_FENCE_STATES = ("fenced", "unfenced", "mixed", "not-applicable")
#: The four checks of bh-q442v's ``fence.py``; each ``true``, ``false`` or ``null`` (not run).
FENCE_CHECKS = ("flag", "home_hidden", "git_readonly", "network_closed")
#: What a job did with the cache (section 6a; condition 9).
CACHE_MODES = ("none", "restore-verified", "restore-unverified", "save")
#: ``beadhive-validation-result/v1`` verdicts (section 9).
RESULT_PROTOCOL_VERDICTS = ("green", "red", "none")
#: A key attestation's outcome, derived from its shard verdicts.
ATTESTATION_OUTCOMES = ("pass", "fail", "error", "vacuous")

#: ``cmd_hash``: the first 16 hex digits of ``sha256(cmd)`` (``validation_ledger.cmd_hash``).
CMD_HASH_PATTERN = r"^[0-9a-f]{16}$"
#: A sha256 digest in lowercase hex.
SHA256_PATTERN = r"^[0-9a-f]{64}$"
_UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
_RFC3339_PATTERN = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?"
    r"(?:Z|[+-][0-9]{2}:[0-9]{2})$"
)
_IMAGE_DIGEST_PATTERN = r"^sha256:[0-9a-f]{64}$"
_FULL_REF_PATTERN = r"^refs/[^\s\x00-\x1f\x7f~^:?*\[\\]{1,250}$"
_WORKFLOW_PATH_PATTERN = (
    r"^\.(?:github|gitea|forgejo)/workflows/[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.ya?ml$"
)
_REPO_PATH_PATTERN = r"^[^/\x00-\x1f\x7f][^\x00-\x1f\x7f]{0,1023}$"
_TEXT_PATTERN = r"^[^\x00-\x1f\x7f]{1,256}$"
_COMMAND_PATTERN = r"^[^\x00-\x1f\x7f]{1,4096}$"
_MAX_PROBLEMS = 256
_MAX_TEXT = 4096

_VERDICT_V2_ADDED = frozenset(
    {"producer", "cmd", "cmd_hash", "fence", "runner", "cache", "junit_sha256", "result_protocol"}
)
#: v1's required fields without ``backend``, plus every field v2 adds: none of them defaults.
VERDICT_V2_REQUIRED_FIELDS = (contract.VERDICT_REQUIRED_FIELDS - {"backend"}) | _VERDICT_V2_ADDED


class RemoteVerdictV2Error(ValueError):
    """A document that is not a valid ``remote-verdict-v2`` shard verdict."""


class RemoteAttestationError(ValueError):
    """A document that is not a valid ``remote-attestation-v1`` key attestation."""


def command_hash(cmd: str) -> str:
    """``sha256(cmd)[:16]`` -- the same value as ``validation_ledger.cmd_hash(cmd)``."""
    return hashlib.sha256(cmd.encode()).hexdigest()[:16]


# ---- the validator's fence cap (bh-08gx1e) ----------------------------------------------------


def parse_fence_not_applicable_keys(text: str | None) -> frozenset[str]:
    """The validator's list of keys it runs unfenced: comma- or space-separated key names.

    The workflow holds the list (``FENCE_NOT_APPLICABLE_KEYS``) and hands it to the runner, the
    verdict writer and the attestation writer; it is never read from a candidate's recipe or
    verdict.  Raises ``ValueError`` on an entry that is not a key name.
    """
    keys = frozenset(part for part in re.split(r"[\s,]+", text or "") if part)
    bad = sorted(key for key in keys if not contract.is_name(key))
    if bad:
        raise ValueError(f"not a key name in the fence not-applicable list: {bad}")
    return keys


def fence_for_key(fence: Mapping, *, not_applicable: bool) -> dict:
    """A shard's ``fence`` object under the validator's cap (trust ADR 7, amendment F1).

    A key the validator runs unfenced (``not_applicable``) is ``not-applicable`` whatever its
    shard says: the candidate ran on the bare runner there, so anything its job wrote, the proof
    included, may be the candidate's.  Every other key runs inside the validator's fence, so a
    shard that says ``not-applicable`` for it is ``unfenced``, never a pass for the fence.
    """
    if not_applicable:
        return {"state": "not-applicable", "mechanism": None, "checks": dict.fromkeys(FENCE_CHECKS)}
    capped = {
        "state": fence.get("state"),
        "mechanism": fence.get("mechanism"),
        "checks": dict(fence.get("checks") or {}),
    }
    if capped["state"] == "not-applicable":
        capped["state"] = "unfenced"
    return capped


# ---- schema fragments -----------------------------------------------------------------------


def _string(pattern: str) -> dict:
    return {"type": "string", "pattern": pattern}


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


def _object(properties: Mapping[str, dict], *, required: Sequence[str] | None = None) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": sorted(properties if required is None else required),
        "properties": dict(properties),
    }


def _text() -> dict:
    return _string(_TEXT_PATTERN)


def _count() -> dict:
    return {"type": "integer", "minimum": 0}


def _index() -> dict:
    return {"type": "integer", "minimum": 1, "maximum": contract.MAX_SHARDS}


def _name() -> dict:
    return _string(contract.NAME_PATTERN)


def _object_id() -> dict:
    return _string(contract.OBJECT_ID_PATTERN)


def _sha256() -> dict:
    return _string(SHA256_PATTERN)


def _producer() -> dict:
    return _object({"backend": _name(), "type": {"enum": list(REMOTE_BACKEND_TYPES)}})


def _runner_properties() -> dict[str, dict]:
    return {
        "environment": _text(),
        "os": _text(),
        "arch": _text(),
        "image": _object(
            {
                "name": _text(),
                "version": _text(),
                "digest": _nullable(_string(_IMAGE_DIGEST_PATTERN)),
            }
        ),
        "runner_version": _nullable(_text()),
        "label": _nullable(_text()),
    }


def _result_protocol() -> dict:
    return _object(
        {
            "verdict": {"enum": list(RESULT_PROTOCOL_VERDICTS)},
            "reason": _nullable({"type": "string", "maxLength": _MAX_TEXT}),
        }
    )


def _protocol_verdict_is(verdict: str) -> dict:
    # A null result_protocol must not satisfy the condition: require the object and the field.
    return {
        "type": "object",
        "required": ["verdict"],
        "properties": {"verdict": {"const": verdict}},
    }


def _shard_fence() -> dict:
    checks = {check: {"type": ["boolean", "null"]} for check in FENCE_CHECKS}
    return {
        **_object(
            {
                "state": {"enum": list(SHARD_FENCE_STATES)},
                "mechanism": _nullable(_name()),
                "checks": _object(checks),
            }
        ),
        # Fenced is asserted by the four checks, never inferred: all must hold, by a named
        # mechanism (trust ADR section 7).
        "allOf": [
            {
                "if": {"properties": {"state": {"const": "fenced"}}},
                "then": {
                    "properties": {
                        "mechanism": _name(),
                        "checks": {
                            "properties": {check: {"const": True} for check in FENCE_CHECKS}
                        },
                    }
                },
            }
        ],
    }


def _shard_cache() -> dict:
    entry = _object(
        {"key": _text(), "exact": {"type": "boolean"}, "manifest_sha256": _nullable(_sha256())}
    )
    return {
        **_object(
            {
                "mode": {"enum": list(CACHE_MODES)},
                "entries": {"type": "array", "maxItems": 256, "items": entry},
            }
        ),
        "allOf": [
            {
                "if": {"properties": {"mode": {"const": "none"}}},
                "then": {"properties": {"entries": {"maxItems": 0}}},
            },
            {
                # restore-verified: exact keys only, each checked against a signed manifest.
                "if": {"properties": {"mode": {"const": "restore-verified"}}},
                "then": {
                    "properties": {
                        "entries": {
                            "minItems": 1,
                            "items": {
                                "properties": {
                                    "exact": {"const": True},
                                    "manifest_sha256": _sha256(),
                                }
                            },
                        }
                    }
                },
            },
        ],
    }


# ---- remote-verdict-v2 ----------------------------------------------------------------------


def remote_verdict_v2_json_schema() -> dict:
    """The v2 shard verdict's JSON Schema (published as :data:`VERDICT_V2_SCHEMA_FILE`).

    Built from the v1 verdict schema (``remote_validation.verdict_json_schema``): every v1
    property and conditional except ``backend``, which ``producer`` replaces, plus the section
    6a fields, all required.  :func:`parse_remote_verdict_v2` adds the ``cmd_hash`` and
    ``junit_sha256`` cross-checks JSON Schema cannot express.
    """
    v1 = contract.verdict_json_schema()
    properties = {k: v for k, v in v1["properties"].items() if k != "backend"}
    properties.update(
        {
            "schema": {"const": VERDICT_V2_SCHEMA_VERSION},
            "producer": _producer(),
            "cmd": _string(_COMMAND_PATTERN),
            "cmd_hash": _string(CMD_HASH_PATTERN),
            "fence": _shard_fence(),
            "runner": _object(_runner_properties()),
            "cache": _shard_cache(),
            "junit_sha256": {
                "type": "object",
                "maxProperties": contract.MAX_JUNIT_FILES,
                "propertyNames": {"pattern": contract.JUNIT_FILE_PATTERN},
                "additionalProperties": _sha256(),
            },
            "result_protocol": _nullable(_result_protocol()),
        }
    )
    all_of = copy.deepcopy(v1["allOf"])
    all_of.extend(
        [
            {
                # Only an infrastructure error may have no exit code.
                "if": {"properties": {"outcome": {"enum": ["pass", "fail"]}}},
                "then": {"properties": {"exit_code": {"type": "integer"}}},
            },
            {
                "if": {
                    "properties": {"junit_expected": {"const": False}},
                    "required": ["junit_expected"],
                },
                "then": {"properties": {"junit_sha256": {"maxProperties": 0}}},
            },
            {
                # The fixed protocol mapping (section 9): red is fail, none is error.
                "if": {"properties": {"result_protocol": _protocol_verdict_is("red")}},
                "then": {"properties": {"outcome": {"const": "fail"}}},
            },
            {
                "if": {"properties": {"result_protocol": _protocol_verdict_is("none")}},
                "then": {"properties": {"outcome": {"const": "error"}}},
            },
        ]
    )
    return {
        "$schema": v1["$schema"],
        "$id": v1["$id"].replace(contract.VERDICT_SCHEMA_FILE, VERDICT_V2_SCHEMA_FILE),
        "title": "Beadhive remote verdict v2",
        "description": (
            "One key/shard result of a remote validation run with its provenance: the producer "
            "(routing entry name and backend type), the key's command and cmd_hash, the fence "
            "proof, the runner, the cache state and the JUnit digests. Unsigned; the aggregate "
            "job folds the shard verdicts into a remote-attestation-v1 key attestation. "
            "Generated by `python -m beadhive.bootstrap.remote_validation schemas`; do not edit."
        ),
        "type": "object",
        "additionalProperties": False,
        "required": sorted(VERDICT_V2_REQUIRED_FIELDS),
        "properties": properties,
        "allOf": all_of,
    }


def parse_remote_verdict_v2(value: object) -> dict:
    """Validate a ``remote-verdict-v2`` document; return it as a plain dict (a deep copy).

    Raises :class:`RemoteVerdictV2Error` listing every problem: each schema violation, a
    ``cmd_hash`` that is not ``command_hash(cmd)``, and ``junit_sha256`` naming other reports
    than ``junit``.
    """
    problems = list(schema_problems(remote_verdict_v2_json_schema(), value))
    if not problems and isinstance(value, Mapping):
        if value["cmd_hash"] != command_hash(value["cmd"]):
            problems.append("cmd_hash: is not sha256(cmd)[:16]")
        if set(value["junit_sha256"]) != set(value.get("junit", [])):
            problems.append("junit_sha256: must name exactly the reports listed in junit")
    if problems:
        raise RemoteVerdictV2Error("invalid remote-verdict-v2: " + "; ".join(problems))
    return copy.deepcopy(dict(value))  # type: ignore[arg-type]


def verdict_v2_text(verdict: Mapping) -> str:
    """The canonical file text of a v2 verdict: sorted keys, two-space indent, final newline."""
    return json.dumps(verdict, indent=2, sort_keys=True) + "\n"


# ---- remote-attestation-v1 ------------------------------------------------------------------


def remote_attestation_json_schema() -> dict:
    """The key attestation's JSON Schema (published as :data:`ATTESTATION_SCHEMA_FILE`).

    Every field of trust ADR section 6b, all required with its exact type: a missing field
    fails and never defaults (condition 11).  :func:`parse_remote_attestation` adds the
    ``cmd_hash`` and per-shard index cross-checks.
    """
    shard_runner = _object({"index": _index(), **_runner_properties()})
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": contract.verdict_json_schema()["$id"].replace(
            contract.VERDICT_SCHEMA_FILE, ATTESTATION_SCHEMA_FILE
        ),
        "title": "Beadhive remote attestation v1",
        "description": (
            "One key's result of a remote validation run, written by the run's aggregate job "
            "after it reconciles the shards and signed as one subject of the run's attestation. "
            "Validity is not acceptance: the trust seam and the offline verifier decide whether "
            "it counts. Generated by `python -m beadhive.bootstrap.remote_validation schemas`; "
            "do not edit."
        ),
        **_object(
            {
                "schema": {"const": ATTESTATION_SCHEMA},
                "producer": _producer(),
                "candidate": _object({"commit": _object_id(), "tree": _object_id()}),
                "request": _object(
                    {
                        "bead": _name(),
                        "corr": _string(_UUID_PATTERN),
                        "wrapper": _nullable(_object_id()),
                    }
                ),
                "key": _name(),
                "cmd": _string(_COMMAND_PATTERN),
                "cmd_hash": _string(CMD_HASH_PATTERN),
                "outcome": {"enum": list(ATTESTATION_OUTCOMES)},
                "exit_code": {"type": ["integer", "null"]},
                "problems": {
                    "type": "array",
                    "maxItems": _MAX_PROBLEMS,
                    "items": {"type": "string", "maxLength": _MAX_TEXT},
                },
                "shards": _object(
                    {
                        "count": _index(),
                        "reconciled": {"type": "boolean"},
                        "disjoint": {"type": "boolean"},
                        "collected_selected": _nullable(_count()),
                        "verdict_sha256": {
                            "type": "array",
                            "maxItems": contract.MAX_SHARDS,
                            "items": _sha256(),
                        },
                    }
                ),
                "junit": _object(
                    {
                        "expected": {"type": "boolean"},
                        "sha256": _nullable(_sha256()),
                        "tests": _count(),
                        "passed": _count(),
                        "failed": _count(),
                        "errors": _count(),
                        "skipped": _count(),
                    }
                ),
                "fence": {
                    **_object(
                        {
                            "state": {"enum": list(ATTESTATION_FENCE_STATES)},
                            "mechanisms": {
                                "type": "array",
                                "uniqueItems": True,
                                "maxItems": contract.MAX_SHARDS,
                                "items": _name(),
                            },
                            "shards": {
                                "type": "array",
                                "maxItems": contract.MAX_SHARDS,
                                "items": _object(
                                    {
                                        "index": _index(),
                                        "state": {"enum": list(SHARD_FENCE_STATES)},
                                        "mechanism": _nullable(_name()),
                                    }
                                ),
                            },
                        }
                    ),
                    "allOf": [
                        {
                            "if": {"properties": {"state": {"const": "fenced"}}},
                            "then": {"properties": {"mechanisms": {"minItems": 1}}},
                        }
                    ],
                },
                "runner": _object(
                    {
                        "signer": _object(_runner_properties()),
                        "shards": {
                            "type": "array",
                            "maxItems": contract.MAX_SHARDS,
                            "items": shard_runner,
                        },
                    }
                ),
                "workflow": _object(
                    {
                        "repository": {
                            "type": "string",
                            "pattern": contract.NAME_PATTERN[:-1] + "/" + contract.NAME_PATTERN[1:],
                        },
                        "repository_id": {"type": "integer", "minimum": 1},
                        "path": _string(_WORKFLOW_PATH_PATTERN),
                        "ref": _string(_FULL_REF_PATTERN),
                        "sha": _object_id(),
                        "event": _name(),
                        "run_id": {"type": "integer", "minimum": 1},
                        "run_attempt": {"type": "integer", "minimum": 1},
                        "run_url": _string(contract.HTTPS_URL_PATTERN),
                    }
                ),
                "validator": _object(
                    {
                        "digest": _sha256(),
                        "paths": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 4096,
                            "uniqueItems": True,
                            "items": _string(_REPO_PATH_PATTERN),
                        },
                    }
                ),
                "cache": _object(
                    {
                        "signer": {"enum": list(CACHE_MODES)},
                        "shards": {
                            "type": "array",
                            "maxItems": contract.MAX_SHARDS,
                            "items": _object(
                                {
                                    "index": _index(),
                                    "mode": {"enum": list(CACHE_MODES)},
                                    "manifests": {
                                        "type": "array",
                                        "maxItems": 256,
                                        "items": _sha256(),
                                    },
                                }
                            ),
                        },
                    }
                ),
                "result_protocol": _object(
                    {
                        "applied": {"type": "boolean"},
                        "verdicts": {
                            "type": "array",
                            "maxItems": contract.MAX_SHARDS,
                            "items": _object(
                                {"index": _index(), **_result_protocol()["properties"]}
                            ),
                        },
                    }
                ),
                "created_at": _string(_RFC3339_PATTERN),
                "wall_seconds": {"type": "number", "minimum": 0},
            }
        ),
        "allOf": [
            {
                # A pass is a clean pass: exit 0 and no problems.
                "if": {"properties": {"outcome": {"const": "pass"}}},
                "then": {"properties": {"exit_code": {"const": 0}, "problems": {"maxItems": 0}}},
            },
            {
                "if": {"properties": {"outcome": {"const": "fail"}}},
                "then": {"properties": {"exit_code": {"type": "integer"}}},
            },
        ],
    }


_SHARD_LISTS = (
    ("fence", "shards"),
    ("runner", "shards"),
    ("cache", "shards"),
    ("result_protocol", "verdicts"),
)


def parse_remote_attestation(value: object) -> dict:
    """Validate a ``remote-attestation-v1`` document; return it as a plain dict (a deep copy).

    Raises :class:`RemoteAttestationError` listing every problem: each schema violation, a
    ``cmd_hash`` that is not ``command_hash(cmd)``, and a per-shard list (``fence.shards``,
    ``runner.shards``, ``cache.shards``, ``result_protocol.verdicts``) that names a shard index
    twice or one above ``shards.count``.
    """
    problems = list(schema_problems(remote_attestation_json_schema(), value))
    if not problems and isinstance(value, Mapping):
        if value["cmd_hash"] != command_hash(value["cmd"]):
            problems.append("cmd_hash: is not sha256(cmd)[:16]")
        count = value["shards"]["count"]
        for section, field in _SHARD_LISTS:
            indexes = [item["index"] for item in value[section][field]]
            if len(indexes) != len(set(indexes)):
                problems.append(f"{section}.{field}: names a shard index twice")
            if any(index > count for index in indexes):
                problems.append(f"{section}.{field}: names a shard above shards.count {count}")
    if problems:
        raise RemoteAttestationError("invalid remote-attestation-v1: " + "; ".join(problems))
    return copy.deepcopy(dict(value))  # type: ignore[arg-type]


def attestation_text(attestation: Mapping) -> str:
    """The canonical file text of an attestation: sorted keys, two-space indent, final newline."""
    return json.dumps(attestation, indent=2, sort_keys=True) + "\n"


def published_schemas() -> dict[str, str]:
    """``{file name: text}`` of the two signed-shape schemas, exactly as ``schemas`` writes them."""
    return {
        VERDICT_V2_SCHEMA_FILE: _schema_text(remote_verdict_v2_json_schema()),
        ATTESTATION_SCHEMA_FILE: _schema_text(remote_attestation_json_schema()),
    }


def _schema_text(schema: dict) -> str:
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


# ---- a JSON Schema subset interpreter -------------------------------------------------------
#
# The parsers validate against the published schema dicts themselves, so the schema and the
# parser cannot drift.  Only the keywords these schemas use are implemented; any other keyword
# is a programming error (KeyError below), never silently ignored.  Two choices are STRICTER
# than JSON Schema, both fail-closed: "integer" excludes 1.0, and a number must be finite.

_ANNOTATIONS = frozenset({"$schema", "$id", "title", "description", "$comment"})
_KEYWORDS = frozenset(
    {
        "type",
        "const",
        "enum",
        "pattern",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "properties",
        "required",
        "additionalProperties",
        "propertyNames",
        "maxProperties",
        "items",
        "minItems",
        "maxItems",
        "uniqueItems",
        "anyOf",
        "allOf",
        "not",
        "if",
        "then",
        "else",
    }
)
_COMPILED: dict[str, re.Pattern[str]] = {}


def _is_type(value: object, name: str) -> bool:
    if name == "null":
        return value is None
    if name == "boolean":
        return type(value) is bool
    if name == "integer":
        return type(value) is int
    if name == "number":
        return (type(value) is int) or (type(value) is float and math.isfinite(value))
    if name == "string":
        return isinstance(value, str)
    if name == "array":
        return isinstance(value, list)
    if name == "object":
        return isinstance(value, dict)
    raise KeyError(f"unsupported JSON Schema type {name!r}")


def _canonical(value: object) -> object:
    """A hashable form in which JSON values compare as JSON does (``true`` is not ``1``)."""
    if isinstance(value, bool) or value is None:
        return ("b", value)
    if isinstance(value, int | float):
        return ("n", value)
    if isinstance(value, str):
        return ("s", value)
    if isinstance(value, list):
        return ("a", tuple(_canonical(item) for item in value))
    if isinstance(value, dict):
        return ("o", tuple(sorted((key, _canonical(item)) for key, item in value.items())))
    return ("?", repr(value))


def _search(pattern: str, value: str) -> bool:
    compiled = _COMPILED.get(pattern)
    if compiled is None:
        compiled = _COMPILED[pattern] = re.compile(pattern)
    # Every pattern here is anchored; fullmatch also refuses a trailing newline before ``$``.
    if pattern.startswith("^") and pattern.endswith("$"):
        return compiled.fullmatch(value) is not None
    return compiled.search(value) is not None


def schema_problems(schema: Mapping, value: object, path: str = "") -> tuple[str, ...]:
    """Every way ``value`` violates ``schema``; empty when it is valid.

    Interprets the JSON Schema 2020-12 keywords the remote-validation schemas use.  Each
    problem is ``<json path>: <what is wrong>`` (the root is ``$``).
    """
    return tuple(_problems(schema, value, path or "$"))


def _problems(schema: Mapping, value: object, path: str) -> list[str]:
    unknown = set(schema) - _KEYWORDS - _ANNOTATIONS
    if unknown:
        raise KeyError(f"unsupported JSON Schema keyword(s): {sorted(unknown)}")
    out: list[str] = []
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, name) for name in names):
            return [f"{path}: must be of type {' or '.join(names)}"]
    if "const" in schema and _canonical(value) != _canonical(schema["const"]):
        out.append(f"{path}: must be {json.dumps(schema['const'])}")
    if "enum" in schema and _canonical(value) not in {_canonical(v) for v in schema["enum"]}:
        out.append(f"{path}: must be one of {', '.join(json.dumps(v) for v in schema['enum'])}")
    if isinstance(value, str):
        if "pattern" in schema and not _search(schema["pattern"], value):
            out.append(f"{path}: does not match {schema['pattern']}")
        if "minLength" in schema and len(value) < schema["minLength"]:
            out.append(f"{path}: is shorter than {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            out.append(f"{path}: is longer than {schema['maxLength']}")
    if _is_type(value, "number"):
        if "minimum" in schema and value < schema["minimum"]:  # type: ignore[operator]
            out.append(f"{path}: is below {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:  # type: ignore[operator]
            out.append(f"{path}: is above {schema['maximum']}")
    if isinstance(value, dict):
        out.extend(_object_problems(schema, value, path))
    if isinstance(value, list):
        out.extend(_array_problems(schema, value, path))
    for sub in schema.get("allOf", ()):
        out.extend(_problems(sub, value, path))
    if "anyOf" in schema and not any(not _problems(sub, value, path) for sub in schema["anyOf"]):
        out.append(f"{path}: matches none of the allowed shapes")
    if "not" in schema and not _problems(schema["not"], value, path):
        out.append(f"{path}: matches a forbidden shape")
    if "if" in schema:
        branch = "then" if not _problems(schema["if"], value, path) else "else"
        if branch in schema:
            out.extend(_problems(schema[branch], value, path))
    return out


def _object_problems(schema: Mapping, value: dict, path: str) -> list[str]:
    out: list[str] = []
    properties = schema.get("properties", {})
    for name in schema.get("required", ()):
        if name not in value:
            out.append(f"{path}: is missing {name}")
    if "maxProperties" in schema and len(value) > schema["maxProperties"]:
        out.append(f"{path}: has more than {schema['maxProperties']} properties")
    extra = schema.get("additionalProperties", True)
    for name, item in value.items():
        where = f"{path}.{name}"
        if not isinstance(name, str):
            out.append(f"{path}: has a non-string property name")
            continue
        if "propertyNames" in schema:
            out.extend(_problems(schema["propertyNames"], name, f"{path}[{name!r}]"))
        if name in properties:
            out.extend(_problems(properties[name], item, where))
        elif extra is False:
            out.append(f"{path}: has unknown property {name}")
        elif isinstance(extra, Mapping):
            out.extend(_problems(extra, item, where))
    return out


def _array_problems(schema: Mapping, value: list, path: str) -> list[str]:
    out: list[str] = []
    if "minItems" in schema and len(value) < schema["minItems"]:
        out.append(f"{path}: has fewer than {schema['minItems']} items")
    if "maxItems" in schema and len(value) > schema["maxItems"]:
        out.append(f"{path}: has more than {schema['maxItems']} items")
    if schema.get("uniqueItems") and len({_canonical(v) for v in value}) != len(value):
        out.append(f"{path}: has duplicate items")
    if "items" in schema:
        for index, item in enumerate(value):
            out.extend(_problems(schema["items"], item, f"{path}[{index}]"))
    return out
