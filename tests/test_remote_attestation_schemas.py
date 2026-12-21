"""remote-verdict-v2 and remote-attestation-v1 (trust ADR section 6a/6b): generated, current,
valid and invalid examples, round trips, and the parser agreeing with the published schema.

Offline: no git, network or hive.  Every document here is a planted dummy.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from beadhive import validation_ledger
from beadhive.bootstrap import remote_validation as cli
from beadhive.modules.work.domain import advisory_verdict
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain import remote_validation as contract

pytestmark = pytest.mark.reads_repo(
    paths=[
        "docs/schemas/remote-verdict-v2.schema.json",
        "docs/schemas/remote-attestation-v1.schema.json",
        "docs/schemas/remote-validation-request-v1.schema.json",
        "docs/schemas/remote-validation-collect-v1.schema.json",
        "docs/schemas/advisory-verdict-v1.schema.json",
    ]
)
ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "docs" / "schemas"
TREE = "a" * 40
COMMIT = "b" * 40
WRAPPER = "c" * 40
WORKFLOW_SHA = "d" * 40
DIGEST = "e" * 64
CMD = "just attest-stateful"
RUN_URL = "https://github.com/example/example/actions/runs/1"


def _runner() -> dict:
    return {
        "environment": "github-hosted",
        "os": "Linux",
        "arch": "X64",
        "image": {"name": "ubuntu24", "version": "20261201.1", "digest": None},
        "runner_version": None,
        "label": None,
    }


def _fence(state: str = "fenced") -> dict:
    holds = state == "fenced"
    return {
        "state": state,
        "mechanism": "sysctl" if holds else None,
        "checks": {
            "flag": holds,
            "home_hidden": holds,
            "git_readonly": holds,
            "network_closed": holds,
        },
    }


def _verdict_v2(**changes) -> dict:
    value = {
        "schema": 2,
        "tree": TREE,
        "sha": COMMIT,
        "key": "stateful",
        "shard": {"index": 2, "count": 4},
        "producer": {"backend": "gh-actions", "type": "gh-actions"},
        "run_url": RUN_URL,
        "run_attempt": 1,
        "job_url": RUN_URL + "/job/2",
        "wall_seconds": 12.5,
        "outcome": "pass",
        "exit_code": 0,
        "bead": "bh-x1.2",
        "junit": ["pytest-1-x.xml"],
        "counts": {"passed": 2, "failed": 0, "skipped": 1, "errors": 0},
        "cmd": CMD,
        "cmd_hash": signed.command_hash(CMD),
        "fence": _fence(),
        "runner": _runner(),
        "cache": {"mode": "none", "entries": []},
        "junit_sha256": {"pytest-1-x.xml": DIGEST},
        "result_protocol": None,
    }
    value.update(changes)
    return {k: v for k, v in value.items() if v is not ...}


def _attestation(**changes) -> dict:
    value = {
        "schema": "beadhive.remote-attestation/v1",
        "producer": {"backend": "gh-phase2", "type": "gh-actions"},
        "candidate": {"commit": COMMIT, "tree": TREE},
        "request": {
            "bead": "bh-x1.2",
            "corr": "0f8fad5b-d9cb-469f-a165-70867728950e",
            "wrapper": None,
        },
        "key": "stateful",
        "cmd": CMD,
        "cmd_hash": signed.command_hash(CMD),
        "outcome": "pass",
        "exit_code": 0,
        "problems": [],
        "shards": {
            "count": 2,
            "reconciled": True,
            "disjoint": True,
            "collected_selected": 6,
            "verdict_sha256": [DIGEST, "f" * 64],
        },
        "junit": {
            "expected": True,
            "sha256": DIGEST,
            "tests": 6,
            "passed": 5,
            "failed": 0,
            "errors": 0,
            "skipped": 1,
        },
        "fence": {
            "state": "fenced",
            "mechanisms": ["sysctl"],
            "shards": [
                {"index": 1, "state": "fenced", "mechanism": "sysctl"},
                {"index": 2, "state": "fenced", "mechanism": "sysctl"},
            ],
        },
        "runner": {"signer": _runner(), "shards": [{"index": 1, **_runner()}]},
        "workflow": {
            "repository": "example/example",
            "repository_id": 123456789,
            "path": ".github/workflows/validate-dispatch.yml",
            "ref": "refs/heads/main",
            "sha": WORKFLOW_SHA,
            "event": "workflow_dispatch",
            "run_id": 1,
            "run_attempt": 1,
            "run_url": RUN_URL,
        },
        "validator": {"digest": DIGEST, "paths": [".github/workflows/validate-dispatch.yml"]},
        "cache": {"signer": "none", "shards": [{"index": 1, "mode": "none", "manifests": []}]},
        "result_protocol": {"applied": False, "verdicts": []},
        "created_at": "2026-12-14T10:00:00Z",
        "wall_seconds": 420.0,
    }
    value.update(changes)
    return {k: v for k, v in value.items() if v is not ...}


def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(json.loads((SCHEMAS / name).read_text()))


def _set(document: dict, dotted: str, value) -> dict:
    out = copy.deepcopy(document)
    *parents, last = dotted.split(".")
    node = out
    for part in parents:
        node = node[int(part)] if isinstance(node, list) else node[part]
    if value is ...:
        del node[last]
    elif isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value
    return out


# ---- generated and current ------------------------------------------------------------------


def test_the_signed_shape_schemas_are_published_current_and_valid_draft_2020_12():
    published = signed.published_schemas()
    assert set(published) == {"remote-verdict-v2.schema.json", "remote-attestation-v1.schema.json"}
    for name, text in published.items():
        assert (SCHEMAS / name).read_text() == text, (
            f"{name} is stale: run `uv run python -m beadhive.bootstrap.remote_validation "
            "schemas docs/schemas`"
        )
        Draft202012Validator.check_schema(json.loads(text))
    assert cli.main(["schemas", str(SCHEMAS), "--check"]) == 0


def test_the_schemas_command_writes_all_five_beside_each_other(tmp_path):
    assert cli.main(["schemas", str(tmp_path)]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        [*contract.published_schemas(), *signed.published_schemas()]
    )
    (tmp_path / "remote-attestation-v1.schema.json").write_text("{}\n")
    assert cli.main(["schemas", str(tmp_path), "--check"]) == 1


def test_v2_is_v1_plus_the_section_6a_fields():
    v1 = contract.verdict_json_schema()
    v2 = signed.remote_verdict_v2_json_schema()
    assert set(v2["properties"]) == (set(v1["properties"]) - {"backend"}) | {
        "producer",
        "cmd",
        "cmd_hash",
        "fence",
        "runner",
        "cache",
        "junit_sha256",
        "result_protocol",
    }
    assert v2["properties"]["schema"] == {"const": 2}
    assert v2["additionalProperties"] is False
    for rule in v1["allOf"]:
        assert rule in v2["allOf"]


# ---- valid examples, round trips ------------------------------------------------------------

VALID_VERDICTS = [
    _verdict_v2(),
    _verdict_v2(shard=..., junit=..., counts=..., junit_expected=False, junit_sha256={}),
    _verdict_v2(outcome="fail", exit_code=1),
    _verdict_v2(outcome="error", exit_code=None),
    _verdict_v2(fence=_fence("unfenced")),
    _verdict_v2(fence=_fence("not-applicable")),
    _verdict_v2(producer={"backend": "factory-gitea", "type": "gitea-act"}),
    _verdict_v2(
        cache={
            "mode": "restore-verified",
            "entries": [{"key": "uv-linux-abc", "exact": True, "manifest_sha256": DIGEST}],
        }
    ),
    _verdict_v2(
        cache={
            "mode": "restore-unverified",
            "entries": [{"key": "uv-linux-", "exact": False, "manifest_sha256": None}],
        }
    ),
    _verdict_v2(result_protocol={"verdict": "green", "reason": None}),
    _verdict_v2(result_protocol={"verdict": "red", "reason": "planted"}, outcome="fail"),
    _verdict_v2(result_protocol={"verdict": "none", "reason": "infra"}, outcome="error"),
    _verdict_v2(
        runner={
            **_runner(),
            "image": {"name": "act", "version": "1", "digest": "sha256:" + DIGEST},
            "runner_version": "0.2.11",
            "label": "bh-validate",
        }
    ),
]

VALID_ATTESTATIONS = [
    _attestation(),
    _attestation(outcome="fail", exit_code=1, problems=["stateful: shard 2 failed"]),
    _attestation(outcome="vacuous", exit_code=0, problems=["collected 0 tests"]),
    _attestation(outcome="error", exit_code=None, problems=["missing shard 2"]),
    _attestation(
        fence={"state": "mixed", "mechanisms": ["sysctl"], "shards": []},
        cache={"signer": "save", "shards": []},
    ),
    _attestation(
        request={"bead": "bh-x", "corr": "0f8fad5b-d9cb-469f-a165-70867728950e", "wrapper": WRAPPER}
    ),
    _attestation(
        junit={
            "expected": False,
            "sha256": None,
            "tests": 0,
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "skipped": 0,
        }
    ),
    _attestation(
        result_protocol={
            "applied": True,
            "verdicts": [{"index": 1, "verdict": "green", "reason": None}],
        }
    ),
]


@pytest.mark.parametrize("document", VALID_VERDICTS)
def test_valid_v2_verdicts_parse_validate_and_round_trip(document):
    assert _validator("remote-verdict-v2.schema.json").is_valid(document)
    parsed = signed.parse_remote_verdict_v2(document)
    assert parsed == document and parsed is not document
    text = signed.verdict_v2_text(document)
    assert signed.parse_remote_verdict_v2(json.loads(text)) == document
    assert signed.verdict_v2_text(json.loads(text)) == text


@pytest.mark.parametrize("document", VALID_ATTESTATIONS)
def test_valid_attestations_parse_validate_and_round_trip(document):
    assert _validator("remote-attestation-v1.schema.json").is_valid(document)
    parsed = signed.parse_remote_attestation(document)
    assert parsed == document and parsed is not document
    text = signed.attestation_text(document)
    assert signed.parse_remote_attestation(json.loads(text)) == document
    assert signed.attestation_text(json.loads(text)) == text


# ---- invalid examples -----------------------------------------------------------------------

INVALID_VERDICTS = [
    ("schema 1", _verdict_v2(schema=1)),
    ("v1 backend field", _verdict_v2(backend="gh-actions")),
    ("missing producer", _verdict_v2(producer=...)),
    ("missing cmd_hash", _verdict_v2(cmd_hash=...)),
    ("missing fence", _verdict_v2(fence=...)),
    ("missing runner", _verdict_v2(runner=...)),
    ("missing cache", _verdict_v2(cache=...)),
    ("missing junit_sha256", _verdict_v2(junit_sha256=...)),
    ("missing result_protocol", _verdict_v2(result_protocol=...)),
    ("local producer", _verdict_v2(producer={"backend": "x", "type": "local"})),
    ("unknown producer type", _verdict_v2(producer={"backend": "x", "type": "jenkins"})),
    ("bad producer name", _verdict_v2(producer={"backend": "-x", "type": "gh-actions"})),
    ("cmd_hash too long", _verdict_v2(cmd_hash="0" * 17)),
    ("unknown fence state", _set(_verdict_v2(), "fence.state", "mixed")),
    ("fenced without mechanism", _set(_verdict_v2(), "fence.mechanism", None)),
    ("fenced with a failed check", _set(_verdict_v2(), "fence.checks.network_closed", False)),
    ("fence check missing", _set(_verdict_v2(), "fence.checks.flag", ...)),
    ("unknown cache mode", _set(_verdict_v2(), "cache.mode", "restore")),
    (
        "cache none with entries",
        _set(
            _verdict_v2(), "cache.entries", [{"key": "k", "exact": True, "manifest_sha256": None}]
        ),
    ),
    (
        "restore-verified prefix restore",
        _verdict_v2(
            cache={
                "mode": "restore-verified",
                "entries": [{"key": "k", "exact": False, "manifest_sha256": DIGEST}],
            }
        ),
    ),
    (
        "restore-verified without manifest",
        _verdict_v2(
            cache={
                "mode": "restore-verified",
                "entries": [{"key": "k", "exact": True, "manifest_sha256": None}],
            }
        ),
    ),
    (
        "restore-verified with no entry",
        _verdict_v2(cache={"mode": "restore-verified", "entries": []}),
    ),
    ("bad junit digest", _verdict_v2(junit_sha256={"pytest-1-x.xml": "0" * 63})),
    ("junit digest for a bad name", _verdict_v2(junit_sha256={"../x.xml": DIGEST})),
    (
        "junit digests when not expected",
        _verdict_v2(shard=..., junit=..., counts=..., junit_expected=False),
    ),
    ("protocol red but pass", _verdict_v2(result_protocol={"verdict": "red", "reason": None})),
    ("protocol none but pass", _verdict_v2(result_protocol={"verdict": "none", "reason": None})),
    ("protocol unknown verdict", _verdict_v2(result_protocol={"verdict": "ok", "reason": None})),
    ("pass with nonzero exit", _verdict_v2(exit_code=1)),
    ("fail with null exit", _verdict_v2(outcome="fail", exit_code=None)),
    ("vacuous is the store's", _verdict_v2(outcome="vacuous")),
    ("bool as exit code", _verdict_v2(outcome="fail", exit_code=True)),
    ("image digest not sha256:", _set(_verdict_v2(), "runner.image.digest", DIGEST)),
    ("runner text with a control char", _set(_verdict_v2(), "runner.os", "Lin\tux")),
    ("unknown runner field", _set(_verdict_v2(), "runner.kernel", "6.1")),
    ("not an object", [1, 2]),
]

INVALID_ATTESTATIONS = [
    ("wrong schema", _attestation(schema="beadhive.remote-attestation/v2")),
    ("schema as int", _attestation(schema=1)),
    ("missing workflow", _attestation(workflow=...)),
    ("missing validator", _attestation(validator=...)),
    ("missing created_at", _attestation(created_at=...)),
    ("unknown top-level field", _attestation(signature="x")),
    ("local producer", _attestation(producer={"backend": "local", "type": "local"})),
    ("candidate tree not an id", _set(_attestation(), "candidate.tree", "W")),
    ("corr not a uuid", _set(_attestation(), "request.corr", "corr-1")),
    ("pass with problems", _attestation(problems=["x"])),
    ("pass with nonzero exit", _attestation(exit_code=2)),
    ("fail with null exit", _attestation(outcome="fail", exit_code=None, problems=["x"])),
    ("unknown outcome", _attestation(outcome="green")),
    ("shard count zero", _set(_attestation(), "shards.count", 0)),
    ("shard count above max", _set(_attestation(), "shards.count", 33)),
    ("verdict digest malformed", _set(_attestation(), "shards.verdict_sha256", ["x"])),
    ("junit missing tally", _set(_attestation(), "junit.tests", ...)),
    ("negative tally", _set(_attestation(), "junit.failed", -1)),
    ("fenced with no mechanism", _set(_attestation(), "fence.mechanisms", [])),
    ("shard fence mixed", _set(_attestation(), "fence.shards.0.state", "mixed")),
    ("signer cache unknown", _set(_attestation(), "cache.signer", "warm")),
    ("manifest malformed", _set(_attestation(), "cache.shards.0.manifests", ["x"])),
    ("repository not owner/name", _set(_attestation(), "workflow.repository", "example")),
    ("repository id zero", _set(_attestation(), "workflow.repository_id", 0)),
    ("repository id as string", _set(_attestation(), "workflow.repository_id", "123")),
    ("workflow path outside workflows", _set(_attestation(), "workflow.path", "x.yml")),
    ("workflow ref not full", _set(_attestation(), "workflow.ref", "main")),
    ("run url not https", _set(_attestation(), "workflow.run_url", "http://x/y")),
    ("validator digest short", _set(_attestation(), "validator.digest", "0" * 63)),
    ("validator paths empty", _set(_attestation(), "validator.paths", [])),
    ("validator path absolute", _set(_attestation(), "validator.paths", ["/etc/passwd"])),
    ("validator paths duplicated", _set(_attestation(), "validator.paths", ["a", "a"])),
    ("created_at not rfc3339", _attestation(created_at="2026-12-14 10:00")),
    ("wall seconds negative", _attestation(wall_seconds=-1)),
    (
        "protocol verdict unknown",
        _attestation(
            result_protocol={
                "applied": True,
                "verdicts": [{"index": 1, "verdict": "pass", "reason": None}],
            }
        ),
    ),
]

#: Rules JSON Schema cannot express: only the parser refuses these.
PARSER_ONLY_VERDICTS = [
    ("cmd_hash is not sha256(cmd)[:16]", _verdict_v2(cmd_hash="0" * 16)),
    ("junit_sha256 names another report", _verdict_v2(junit_sha256={"pytest-2-x.xml": DIGEST})),
    ("junit_sha256 misses a report", _verdict_v2(junit_sha256={})),
]
PARSER_ONLY_ATTESTATIONS = [
    ("cmd_hash is not sha256(cmd)[:16]", _attestation(cmd_hash="0" * 16)),
    ("fence shard index twice", _set(_attestation(), "fence.shards.1.index", 1)),
    ("runner shard above count", _set(_attestation(), "runner.shards.0.index", 3)),
    ("cache shard above count", _set(_attestation(), "cache.shards.0.index", 9)),
]


@pytest.mark.parametrize(
    ("why", "document"), INVALID_VERDICTS, ids=[w for w, _ in INVALID_VERDICTS]
)
def test_invalid_v2_verdicts_are_refused_by_schema_and_parser(why, document):
    assert not _validator("remote-verdict-v2.schema.json").is_valid(document), why
    with pytest.raises(signed.RemoteVerdictV2Error):
        signed.parse_remote_verdict_v2(document)


@pytest.mark.parametrize(
    ("why", "document"), INVALID_ATTESTATIONS, ids=[w for w, _ in INVALID_ATTESTATIONS]
)
def test_invalid_attestations_are_refused_by_schema_and_parser(why, document):
    assert not _validator("remote-attestation-v1.schema.json").is_valid(document), why
    with pytest.raises(signed.RemoteAttestationError):
        signed.parse_remote_attestation(document)


@pytest.mark.parametrize(
    ("why", "document"), PARSER_ONLY_VERDICTS, ids=[w for w, _ in PARSER_ONLY_VERDICTS]
)
def test_parser_only_verdict_rules(why, document):
    assert _validator("remote-verdict-v2.schema.json").is_valid(document), why
    with pytest.raises(signed.RemoteVerdictV2Error):
        signed.parse_remote_verdict_v2(document)


@pytest.mark.parametrize(
    ("why", "document"), PARSER_ONLY_ATTESTATIONS, ids=[w for w, _ in PARSER_ONLY_ATTESTATIONS]
)
def test_parser_only_attestation_rules(why, document):
    assert _validator("remote-attestation-v1.schema.json").is_valid(document), why
    with pytest.raises(signed.RemoteAttestationError):
        signed.parse_remote_attestation(document)


def test_every_missing_required_field_is_refused():
    # Condition 11: a missing field fails; it never defaults.
    for name in signed.VERDICT_V2_REQUIRED_FIELDS:
        with pytest.raises(signed.RemoteVerdictV2Error, match=name):
            signed.parse_remote_verdict_v2(_verdict_v2(**{name: ...}))
    for name in signed.remote_attestation_json_schema()["required"]:
        with pytest.raises(signed.RemoteAttestationError, match=name):
            signed.parse_remote_attestation(_attestation(**{name: ...}))


# ---- the readers around them ----------------------------------------------------------------


def test_a_v1_reader_refuses_a_v2_verdict():
    # The fail-closed direction: v1's schema is const 1 with no unknown fields.
    with pytest.raises(advisory_verdict.AdvisoryInputError):
        advisory_verdict.parse_advisory_verdict(_verdict_v2())
    assert not _validator("advisory-verdict-v1.schema.json").is_valid(_verdict_v2())


def test_command_hash_is_the_ledgers_cmd_hash():
    for cmd in (CMD, "just attest-unit", "", "just attest-x --flag 'a b'"):
        assert signed.command_hash(cmd) == validation_ledger.cmd_hash(cmd)


def test_the_subset_interpreter_refuses_unknown_keywords():
    with pytest.raises(KeyError):
        signed.schema_problems({"type": "string", "format": "uri"}, "x")


def test_the_subset_interpreter_is_json_typed():
    # true is not 1, 1 is not true, and integers exclude booleans.
    assert signed.schema_problems({"const": 1}, True)
    assert signed.schema_problems({"enum": [True]}, 1)
    assert signed.schema_problems({"type": "integer"}, False)
    assert signed.schema_problems({"type": "number"}, float("nan"))
    assert not signed.schema_problems({"type": "number"}, 1)
    assert not signed.schema_problems({"const": {"a": [1, 2]}}, {"a": [1, 2]})
