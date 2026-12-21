"""The advisory remote-validation contract (bh-ggzzgt.3): request and verdict schemas, artifact
names, the RemoteBackend conformance kit against the fake, and the opt-in config section.

Offline and clock-free: no git, network or hive except the one ``ingest_advisory`` agreement
test, which uses a throwaway git repo under ``tmp_path``.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from beadhive import host, validation_records
from beadhive.bootstrap import remote_validation as cli
from beadhive.config_validate import validate_config, validation_routing_problems
from beadhive.modules.config import contracts as config_contracts
from beadhive.modules.config.application import validation_routing as routing_checks
from beadhive.modules.config.application.resolution import ResolutionInputs, resolve_config
from beadhive.modules.config.contracts import RemoteValidationConfig, WorkConfig
from beadhive.modules.work.application import advisory_lane
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.contracts import remote_backend
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain import remote_validation as contract
from harness import remote_backend_conformance as kit

pytestmark = pytest.mark.reads_repo(
    paths=[
        "docs/schemas/remote-validation-request-v1.schema.json",
        "docs/schemas/remote-validation-collect-v1.schema.json",
        "docs/schemas/advisory-verdict-v1.schema.json",
        "docs/schemas/remote-verdict-v2.schema.json",
        "docs/schemas/remote-attestation-v1.schema.json",
        "src/beadhive/modules/work/**",
        "src/beadhive/schemas/contracts/v*/artifacts/config-v1.schema.json",
    ]
)
ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "docs" / "schemas"
TREE = "a" * 40
COMMIT = "b" * 40
#: Planted dummy object ids: another tree, another commit, and a wrapper commit W.
OTHER_TREE = "d" * 40
OTHER_COMMIT = "e" * 40
WRAPPER = "c" * 40
RUN_URL = "https://github.com/example/example/actions/runs/1"
FIXED_NOW = "2026-12-13T00:00:00+00:00"

PASSING = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="3">
  <testcase classname="t" name="a"/>
  <testcase classname="t" name="b"/>
  <testcase classname="t" name="c"><skipped message="planted skip"/></testcase>
</testsuite></testsuites>
"""
PASSING_COUNTS = {"passed": 2, "failed": 0, "skipped": 1, "errors": 0}


def _request(**changes) -> dict:
    value = {
        "schema": 1,
        "tree": TREE,
        "commit": COMMIT,
        "bead": "bh-x1.2",
        "requester": "dev/contract",
        "keys": [{"key": "stateful", "shards": 4}, {"key": "docs", "shards": 1}],
        "max_parallel": 20,
    }
    value.update(changes)
    return {k: v for k, v in value.items() if v is not ...}


def _verdict(**changes) -> dict:
    value = {
        "schema": 1,
        "tree": TREE,
        "key": "stateful",
        "shard": {"index": 2, "count": 4},
        "backend": "gh-actions",
        "run_url": RUN_URL,
        "job_url": RUN_URL + "/job/2",
        "wall_seconds": 12.5,
        "outcome": "pass",
        "exit_code": 0,
        "bead": "bh-x1.2",
        "sha": COMMIT,
        "junit": ["pytest-1-x.xml"],
        "counts": dict(PASSING_COUNTS),
    }
    value.update(changes)
    return {k: v for k, v in value.items() if v is not ...}


def _schema(name: str) -> Draft202012Validator:
    return Draft202012Validator(json.loads((SCHEMAS / name).read_text()))


# ---- published schemas ----------------------------------------------------------------------


def test_published_schemas_are_current_and_valid_draft_2020_12():
    for name, text in contract.published_schemas().items():
        assert (SCHEMAS / name).read_text() == text, (
            f"{name} is stale: run `uv run python -m beadhive.bootstrap.remote_validation "
            "schemas docs/schemas`"
        )
        Draft202012Validator.check_schema(json.loads(text))
    assert cli.main(["schemas", str(SCHEMAS), "--check"]) == 0


def test_schemas_check_reports_drift(tmp_path, capsys):
    assert cli.main(["schemas", str(tmp_path), "--check"]) == 1
    assert "stale remote-validation schemas" in capsys.readouterr().err
    assert cli.main(["schemas", str(tmp_path)]) == 0
    assert cli.main(["schemas", str(tmp_path), "--check"]) == 0


# ---- the request file -----------------------------------------------------------------------


def test_a_valid_request_loads_and_round_trips(tmp_path):
    path = tmp_path / "validate-request.json"
    path.write_text(json.dumps(_request()))
    request = contract.load_request(path)
    assert request.keys == (
        contract.KeyRequest("stateful", 4),
        contract.KeyRequest("docs", 1),
    )
    assert (request.tree, request.commit, request.bead) == (TREE, COMMIT, "bh-x1.2")
    assert request.requester == "dev/contract" and request.max_parallel == 20
    assert contract.parse_request(json.loads(contract.dump_request(request))) == request
    assert request.to_json() == _request()
    assert _schema(contract.REQUEST_SCHEMA_FILE).is_valid(request.to_json())
    assert contract.REQUEST_PATH == ".beadhive/validate-request.json"


INVALID_REQUESTS = [
    ("not-object", "schema", []),
    ("missing-field", "bead", _request(bead=...)),
    ("missing-field", "keys", _request(keys=...)),
    ("missing-field", "keys[0].key", _request(keys=[{"shards": 2}])),
    ("missing-field", "keys[0].shards", _request(keys=[{"key": "stateful"}])),
    ("unknown-field", "surprise", _request(surprise=1)),
    ("unknown-field", "keys[0].group", _request(keys=[{"key": "a", "shards": 1, "group": 1}])),
    ("schema-version", "schema", _request(schema=2)),
    ("schema-version", "schema", _request(schema="1")),
    ("schema-version", "schema", _request(schema=True)),
    ("tree", "tree", _request(tree="HEAD")),
    ("commit", "commit", _request(commit="b" * 39)),
    ("bead", "bead", _request(bead="bh x")),
    ("requester", "requester", _request(requester="")),
    ("keys", "keys", _request(keys=[])),
    ("key", "keys[0].key", _request(keys=[{"key": "../escape", "shards": 1}])),
    ("key", "keys[0]", _request(keys=["stateful"])),
    ("shards", "keys[0].shards", _request(keys=[{"key": "a", "shards": 0}])),
    ("shards", "keys[0].shards", _request(keys=[{"key": "a", "shards": 33}])),
    ("shards", "keys[0].shards", _request(keys=[{"key": "a", "shards": "2"}])),
    ("shards", "keys[0].shards", _request(keys=[{"key": "a", "shards": True}])),
    ("max-parallel", "max_parallel", _request(max_parallel=21)),
    ("max-parallel", "max_parallel", _request(max_parallel=0)),
]
#: Rules JSON Schema cannot express; only the loader enforces them.
LOADER_ONLY_REQUESTS = [
    (
        "duplicate-key",
        _request(keys=[{"key": "a", "shards": 1}, {"key": "a", "shards": 2}]),
    ),
    (
        "matrix-too-large",
        _request(keys=[{"key": f"k{i}", "shards": 32} for i in range(9)]),
    ),
    (
        # 8 x 32 = 256 shard jobs fit alone; the 8 collect jobs plan() adds do not.
        "matrix-too-large",
        _request(keys=[{"key": f"k{i}", "shards": 32} for i in range(8)]),
    ),
]


@pytest.mark.parametrize(
    ("code", "field", "value"),
    INVALID_REQUESTS,
    ids=[f"{code}:{field}" for code, field, _ in INVALID_REQUESTS],
)
def test_an_invalid_request_is_rejected_with_a_named_error(code, field, value):
    with pytest.raises(contract.RemoteRequestError) as excinfo:
        contract.parse_request(value)
    assert excinfo.value.code == code
    if code != "not-object":
        assert excinfo.value.field == field
        assert field.split(".")[-1].split("[")[0] in str(excinfo.value)
    # The published schema refuses every one of them too.
    assert not _schema(contract.REQUEST_SCHEMA_FILE).is_valid(value)


@pytest.mark.parametrize(
    ("code", "value"), LOADER_ONLY_REQUESTS, ids=[c for c, _ in LOADER_ONLY_REQUESTS]
)
def test_loader_only_request_rules_are_named(code, value):
    with pytest.raises(contract.RemoteRequestError) as excinfo:
        contract.parse_request(value)
    assert excinfo.value.code == code


def test_an_unreadable_request_file_is_a_named_error(tmp_path):
    bad = tmp_path / "r.json"
    bad.write_text("{not json")
    with pytest.raises(contract.RemoteRequestError) as excinfo:
        contract.load_request(bad)
    assert excinfo.value.code == "unreadable"


# ---- verdict JSON: one definition, schema and ingest agree ----------------------------------

VALID_VERDICTS = [
    _verdict(),
    _verdict(shard=..., junit=..., counts=..., job_url=None, bead=...),
    _verdict(run_attempt=1),
    _verdict(run_attempt=3),
    _verdict(shard={"index": 32, "count": 32}),
    _verdict(outcome="fail", exit_code=3),
    _verdict(outcome="error", exit_code=None),
    _verdict(outcome="error", exit_code=0),
    _verdict(junit_expected=False, junit=..., counts=...),
    _verdict(junit=[]),
    _verdict(counts=...),
    _verdict(wall_seconds=0),
]
INVALID_VERDICTS = [
    _verdict(key=...),
    _verdict(schema=2),
    _verdict(schema=True),
    _verdict(tree="HEAD"),
    _verdict(key="../escape"),
    _verdict(key="a\n"),
    _verdict(run_url="http://github.com/x"),
    _verdict(run_url="https://github.com/x y"),
    _verdict(job_url="ftp://example.invalid/1"),
    _verdict(wall_seconds=-1),
    _verdict(wall_seconds=True),
    _verdict(outcome="green"),
    _verdict(outcome="pass", exit_code=1),
    _verdict(outcome="pass", exit_code=None),
    _verdict(outcome="fail", exit_code=None),
    _verdict(exit_code=False),
    _verdict(shard={"index": 0, "count": 1}),
    _verdict(shard={"index": 3, "count": 2}),
    _verdict(shard={"index": 33, "count": 33}),
    _verdict(shard={"index": 1}),
    _verdict(junit_expected="yes"),
    _verdict(bead="bh x"),
    _verdict(sha="deadbeef"),
    _verdict(sha=...),
    _verdict(sha=None),
    _verdict(run_attempt=0),
    _verdict(run_attempt=True),
    _verdict(run_attempt="2"),
    _verdict(run_attempt=None),
    _verdict(junit=["../r.xml"]),
    _verdict(junit=["r.json"]),
    _verdict(junit="pytest-1-x.xml"),
    _verdict(junit=["pytest-1-x.xml", "pytest-1-x.xml"]),
    _verdict(counts={"passed": 2, "failed": 0, "skipped": 1}),
    _verdict(counts={"passed": -1, "failed": 0, "skipped": 1, "errors": 0}),
    _verdict(junit_expected=False, counts=...),
    _verdict(junit_expected=False, junit=...),
    _verdict(surprise=1),
]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    host.mint_if_needed()
    path = tmp_path / "ws" / "github" / "org" / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
    return path


def _report(tmp_path: Path) -> Path:
    path = tmp_path / "reports" / "pytest-1-x.xml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PASSING)
    return path


@pytest.mark.parametrize("verdict", VALID_VERDICTS)
def test_every_schema_valid_verdict_ingests(repo, tmp_path, verdict):
    assert _schema(contract.VERDICT_SCHEMA_FILE).is_valid(verdict)
    record = validation_records.ingest_advisory(
        repo, verdict, [_report(tmp_path)], now=lambda: FIXED_NOW
    )
    assert record["kind"] == "advisory" and "counts" not in record


@pytest.mark.parametrize("verdict", INVALID_VERDICTS)
def test_every_schema_invalid_verdict_is_refused_by_ingest(repo, tmp_path, verdict):
    # ``key="a\n"``: python-jsonschema's ``$`` also matches before a trailing newline, so that
    # one sample is checked against the loader only (an ECMA-262 validator refuses it).
    if verdict.get("key") != "a\n":
        assert not _schema(contract.VERDICT_SCHEMA_FILE).is_valid(verdict)
    with pytest.raises(validation_records.AdvisoryInputError):
        validation_records.ingest_advisory(repo, verdict, [_report(tmp_path)])
    assert validation_records.advisory_records(repo) == []


def test_verdict_junit_names_and_counts_are_cross_checked_against_the_reports(repo, tmp_path):
    report = _report(tmp_path)
    with pytest.raises(validation_records.AdvisoryInputError, match="not supplied"):
        validation_records.ingest_advisory(repo, _verdict(junit=["pytest-9-z.xml"]), [report])
    wrong = dict(PASSING_COUNTS, failed=1)
    with pytest.raises(validation_records.AdvisoryInputError, match="counts disagree.*failed 1"):
        validation_records.ingest_advisory(repo, _verdict(counts=wrong), [report])
    assert validation_records.advisory_records(repo) == []


def test_the_store_parses_with_the_contracts_one_definition():
    # bh-euyxw3's parser reads the contract's field sets and patterns: no second copy.
    from beadhive.modules.work.domain import advisory_verdict

    for name in ("AdvisoryInputError", "parse_advisory_verdict", "summarize_junit"):
        assert getattr(validation_records, name) is getattr(advisory_verdict, name)
    assert validation_records.ADVISORY_MAX_JUNIT_BYTES == advisory_verdict.ADVISORY_MAX_JUNIT_BYTES
    assert validation_records.ADVISORY_SCHEMA_VERSION == contract.VERDICT_SCHEMA_VERSION
    schema = contract.verdict_json_schema()
    assert set(schema["required"]) == contract.VERDICT_REQUIRED_FIELDS
    assert set(schema["properties"]) == (
        contract.VERDICT_REQUIRED_FIELDS | contract.VERDICT_OPTIONAL_FIELDS
    )


# ---- artifact names -------------------------------------------------------------------------

KEYS = ["stateful", "root-composition", "a", "x.y_z", "a-1-of-2", "k-3-of-3-1-of-1", "x-of-3"]


@pytest.mark.parametrize("key", KEYS)
def test_artifact_names_round_trip(key):
    assert contract.ARTIFACT_KINDS == ("verdict", "junit", "collect")
    for count in (2, 4, 8, 32):
        name = contract.artifact_name("collect", key, 0, count)
        assert name == f"collect-{key}-of-{count}"
        parsed = contract.parse_artifact_name(name)
        assert (parsed.kind, parsed.key, parsed.index, parsed.count) == ("collect", key, 0, count)
        assert parsed.name == name and parsed.collect_file == f"{name}.json"
    for kind in ("verdict", "junit"):
        for count in (1, 2, 4, 8, 32):
            for index in range(1, count + 1):
                name = contract.artifact_name(kind, key, index, count)
                assert name == f"{kind}-{key}-{index}-of-{count}"
                parsed = contract.parse_artifact_name(name)
                assert (parsed.kind, parsed.key, parsed.index, parsed.count) == (
                    kind,
                    key,
                    index,
                    count,
                )
                assert parsed.name == name and str(parsed) == name


def test_artifact_name_files_and_siblings():
    shard = contract.parse_artifact_name("verdict-stateful-2-of-4")
    assert shard.label == "stateful-2-of-4"
    assert shard.verdict_file == "verdict-stateful-2-of-4.json"
    assert shard.sibling("junit").name == "junit-stateful-2-of-4"
    assert sorted([shard.sibling("junit"), shard])[0].kind == "junit"
    collect = shard.sibling("collect")
    assert (collect.name, collect.label) == ("collect-stateful-of-4", "stateful-of-4")
    assert collect.collect_file == "collect-stateful-of-4.json"
    assert contract.parse_request(_request()).collects() == (collect,)


@pytest.mark.parametrize(
    "name",
    [
        "verdict-a-0-of-1",
        "verdict-a-2-of-1",
        "verdict-a-01-of-2",
        "verdict-a-1-of-33",
        "verdict-a-1-of-0",
        "other-a-1-of-1",
        "verdict--1-of-1",
        "verdict-.a-1-of-1",
        "verdict-a",
        "verdict-a-1-of-1.json",
        "verdict-a b-1-of-1",
        "collect-a-of-1",
        "collect-a-of-33",
        "collect-a-of-02",
        "collect-a",
        "collect-a-of-4.json",
        "",
    ],
)
def test_non_artifact_names_are_refused(name):
    with pytest.raises(contract.ArtifactNameError):
        contract.parse_artifact_name(name)


@pytest.mark.parametrize(
    ("kind", "key", "index", "count"),
    [
        ("verdict", "a", 0, 1),
        ("verdict", "a", 2, 1),
        ("junit", "../x", 1, 1),
        ("log", "a", 1, 1),
        ("collect", "a", 1, 4),
        ("collect", "a", 0, 1),
        ("collect", "a", 0, 33),
    ],
)
def test_artifact_name_refuses_what_it_could_not_parse_back(kind, key, index, count):
    with pytest.raises(contract.ArtifactNameError):
        contract.artifact_name(kind, key, index, count)


def test_validate_ref_names_round_trip_and_stay_under_the_prefix():
    ref = contract.validate_ref_name("bh-x1.2", COMMIT)
    assert ref == "refs/heads/bh/validate/bh-x1.2-" + "b" * 12
    assert contract.parse_validate_ref(ref) == ("bh-x1.2", "b" * 12)
    sub = contract.validate_ref_name("bh-x1", COMMIT, prefix="refs/heads/bh/validate/team/")
    assert contract.parse_validate_ref(sub, prefix="refs/heads/bh/validate/team/")[0] == "bh-x1"
    for prefix in ("refs/heads/main/", "refs/heads/bh/validate", "refs/heads/validate/"):
        with pytest.raises(ValueError):
            contract.validate_ref_name("bh-x1", COMMIT, prefix=prefix)
    with pytest.raises(ValueError):
        contract.parse_validate_ref("refs/heads/main")
    tail = "bh-x1-" + "b" * 12
    # Shadow refs parse relative to the effective prefix (default base refs/heads/bh/validate/).
    shadow = contract.REF_PREFIX + "shadow/" + tail
    assert contract.parse_validate_ref(shadow) == ("bh-x1", "b" * 12)
    for bad in ("shadow/shadow/", "other/"):
        with pytest.raises(ValueError):
            contract.parse_validate_ref(contract.REF_PREFIX + bad + tail)
    with pytest.raises(ValueError):  # a legacy-base shadow name is not under the new prefix
        contract.parse_validate_ref("refs/heads/validate/shadow/" + tail)


def test_validate_ref_names_follow_a_configured_base():
    """bh-am7yv4: the base is configurable; a prefix outside the given base is refused."""
    base = "refs/heads/alice/ci/"
    ref = contract.validate_ref_name("bh-x1", COMMIT, prefix=base, base=base)
    assert ref == base + "bh-x1-" + "b" * 12
    assert contract.parse_validate_ref(ref, prefix=base) == ("bh-x1", "b" * 12)
    with pytest.raises(ValueError, match="under refs/heads/alice/ci/"):
        contract.validate_ref_name("bh-x1", COMMIT, prefix=contract.REF_PREFIX, base=base)
    for bad_base in ("refs/heads/", "refs/tags/x/", "refs/heads/x"):
        with pytest.raises(ValueError, match="base"):
            contract.validate_ref_name("bh-x1", COMMIT, prefix=bad_base, base=bad_base)


# ---- the job plan and the runner CLI --------------------------------------------------------


def test_plan_expands_one_job_per_key_and_shard_with_the_most_shards_first():
    planned = contract.plan(contract.parse_request(_request()))
    include = planned["matrix"]["include"]
    assert [(job["job"], job["key"], job.get("index"), job["count"]) for job in include] == [
        ("shard", "stateful", 1, 4),
        ("shard", "stateful", 2, 4),
        ("shard", "stateful", 3, 4),
        ("shard", "stateful", 4, 4),
        ("shard", "docs", 1, 1),
        ("collect", "stateful", None, 4),
    ]
    assert include[1] == {
        "job": "shard",
        "key": "stateful",
        "index": 2,
        "count": 4,
        "label": "stateful-2-of-4",
        "verdict_artifact": "verdict-stateful-2-of-4",
        "junit_artifact": "junit-stateful-2-of-4",
        "verdict_file": "verdict-stateful-2-of-4.json",
    }
    # One collect job per sharded key, after the key jobs (bh-dv4eo Recommendation item 7).
    assert include[-1] == {
        "job": "collect",
        "key": "stateful",
        "count": 4,
        "label": "stateful-of-4",
        "collect_artifact": "collect-stateful-of-4",
        "collect_file": "collect-stateful-of-4.json",
    }
    assert (planned["max_parallel"], planned["tree"], planned["commit"]) == (20, TREE, COMMIT)


def test_plan_orders_the_matrix_longest_first_and_keeps_request_order_within_ties():
    # bh-dv4eo Recommendation item 7: integration shards, stateful shards, then the unsharded
    # keys in the order the requester listed them (longest-first).
    request = contract.parse_request(
        _request(
            keys=[
                {"key": "root-composition", "shards": 1},
                {"key": "stateful", "shards": 4},
                {"key": "small", "shards": 1},
                {"key": "integration", "shards": 8},
                {"key": "demos", "shards": 1},
            ],
            max_parallel=contract.DEFAULT_MAX_PARALLEL,
        )
    )
    include = contract.plan(request)["matrix"]["include"]
    assert [(job["key"], job.get("index", "collect")) for job in include] == (
        [("integration", i) for i in range(1, 9)]
        + [("stateful", i) for i in range(1, 5)]
        + [("root-composition", 1), ("small", 1), ("demos", 1)]
        + [("integration", "collect"), ("stateful", "collect")]
    )
    # bh-dv4eo Recommendation item 7's default fan-out is DEFAULT_MAX_PARALLEL jobs: 15 key
    # jobs plus the 2 collect jobs.
    assert len(include) == request.jobs() == contract.DEFAULT_MAX_PARALLEL == 17
    # The order changes no expectation: the same shards, as the request lists them.
    assert sorted(job["verdict_artifact"] for job in include if job["job"] == "shard") == sorted(
        shard.name for shard in request.shards()
    )
    assert [job["collect_artifact"] for job in include if job["job"] == "collect"] == [
        "collect-integration-of-8",
        "collect-stateful-of-4",
    ]
    assert [shard.key for shard in request.shards()][:2] == ["root-composition", "stateful"]


def test_plan_cli_prints_github_output_lines(tmp_path, capsys):
    path = tmp_path / "validate-request.json"
    path.write_text(json.dumps(_request(keys=[{"key": "docs", "shards": 1}], max_parallel=4)))
    assert cli.main(["plan", str(path), "--github-output"]) == 0
    lines = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert set(lines) == {"matrix", "max_parallel", "tree", "commit", "bead"}
    assert json.loads(lines["matrix"])["include"][0]["verdict_artifact"] == "verdict-docs-1-of-1"
    assert lines["max_parallel"] == "4" and lines["bead"] == "bh-x1.2"
    assert cli.main(["plan", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["matrix"]["include"][0]["key"] == "docs"


def test_plan_cli_refuses_a_bad_request(tmp_path, capsys):
    path = tmp_path / "validate-request.json"
    path.write_text(json.dumps(_request(schema=9)))
    assert cli.main(["plan", str(path)]) == 2
    assert "schema must be 1" in capsys.readouterr().err


def _verdict_cli(tmp_path: Path, *extra: str) -> list[str]:
    request = tmp_path / "validate-request.json"
    request.write_text(json.dumps(_request()))
    return [
        "verdict",
        "--request",
        str(request),
        "--key",
        "stateful",
        "--index",
        "2",
        "--count",
        "4",
        "--tree",
        TREE,
        "--sha",
        COMMIT,
        "--repository",
        "example/example",
        "--run-id",
        "1",
        "--run-attempt",
        "2",
        "--wall-seconds",
        "3.5",
        "--out",
        str(tmp_path / "out"),
        *extra,
    ]


def test_verdict_cli_writes_a_verdict_that_ingests(repo, tmp_path, capsys):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "pytest-1-x.xml").write_text(PASSING)
    (reports / "coverage-1-x.xml").write_text("<coverage/>")  # not a JUnit report: ignored
    argv = _verdict_cli(tmp_path, "--exit-code", "0", "--junit-dir", str(reports))
    assert cli.main(argv) == 0
    written = Path(capsys.readouterr().out.strip())
    assert written.name == "verdict-stateful-2-of-4.json"
    verdict = json.loads(written.read_text())
    assert verdict["junit"] == ["pytest-1-x.xml"] and verdict["counts"] == PASSING_COUNTS
    assert (verdict["tree"], verdict["sha"]) == (TREE, COMMIT)
    # The canonical run URL (never attempt-qualified) plus the attempt that wrote it.
    assert (verdict["run_url"], verdict["run_attempt"]) == (RUN_URL, 2)
    assert _schema(contract.VERDICT_SCHEMA_FILE).is_valid(verdict)
    record = validation_records.ingest_advisory(repo, written, [reports / "pytest-1-x.xml"])
    assert record["outcome"] == "pass" and record["shard"] == {"index": 2, "count": 4}


_FULL_PROOF = {
    "state": "fenced",
    "mechanism": "sysctl",
    "checks": {
        "flag": True,
        "home_hidden": True,
        "git_readonly": True,
        "network_closed": True,
    },
}


def _v2_run(tmp_path: Path, capsys, monkeypatch, *extra: str, proof=None, log=None) -> tuple:
    for name, value in {
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "ImageOS": "ubuntu24",
        "ImageVersion": "20261201.1",
    }.items():
        monkeypatch.setenv(name, value)
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "pytest-1-x.xml").write_text(PASSING)
    flags = ["--v2", "--producer-backend", "gh-fast"]
    if proof is not None:
        (tmp_path / "proof.json").write_text(json.dumps(proof))
        flags += ["--fence-proof", str(tmp_path / "proof.json")]
    if log is not None:
        (tmp_path / "key.log").write_text(log)
        flags += ["--key-log", str(tmp_path / "key.log")]
    argv = _verdict_cli(tmp_path, "--exit-code", "0", "--junit-dir", str(reports), *flags, *extra)
    assert cli.main(argv) == 0
    v1 = Path(capsys.readouterr().out.strip())
    return v1, v1.with_name("verdict-v2-stateful-2-of-4.json"), reports


def test_verdict_cli_v2_writes_a_remote_verdict_v2_beside_an_unchanged_v1(
    repo, tmp_path, capsys, monkeypatch
):
    v1, v2, reports = _v2_run(tmp_path, capsys, monkeypatch, proof=_FULL_PROOF)
    document = json.loads(v2.read_text())
    assert _schema(signed.VERDICT_V2_SCHEMA_FILE).is_valid(document)
    signed.parse_remote_verdict_v2(document)
    assert document["producer"] == {"backend": "gh-fast", "type": "gh-actions"}
    assert document["cmd"] == "just attest-stateful"
    assert document["fence"]["state"] == "fenced" and document["fence"]["mechanism"] == "sysctl"
    assert document["runner"]["image"] == {
        "name": "ubuntu24",
        "version": "20261201.1",
        "digest": None,
    }
    assert document["cache"] == {"mode": "none", "entries": []}
    assert list(document["junit_sha256"]) == ["pytest-1-x.xml"]
    # The v1 reader keeps working: the v1 file is the one --v2 never wrote.
    assert json.loads(v1.read_text())["schema"] == 1
    record = validation_records.ingest_advisory(repo, v1, [reports / "pytest-1-x.xml"])
    assert record["outcome"] == "pass"
    assert {k: v for k, v in document.items() if k not in signed_only} == {
        k: v for k, v in json.loads(v1.read_text()).items() if k not in ("schema", "backend")
    }


signed_only = {
    "schema",
    "producer",
    "cmd",
    "cmd_hash",
    "fence",
    "runner",
    "cache",
    "junit_sha256",
    "result_protocol",
}


@pytest.mark.parametrize(
    ("proof", "log", "state"),
    [
        (None, None, "unfenced"),
        (_FULL_PROOF, None, "fenced"),
        (_FULL_PROOF, "hermetic: DISABLED\n", "unfenced"),
        (_FULL_PROOF, "x running UNFENCED y\n", "unfenced"),
        (
            {**_FULL_PROOF, "checks": {**_FULL_PROOF["checks"], "network_closed": False}},
            None,
            "unfenced",
        ),
        ({**_FULL_PROOF, "mechanism": None}, None, "unfenced"),
        # A proof cannot make a key not-applicable: only the validator's list can (bh-08gx1e).
        ({"state": "not-applicable", "mechanism": None, "checks": {}}, None, "unfenced"),
        ("garbage", None, "unfenced"),
    ],
    ids=[
        "no-proof",
        "proven",
        "log-disabled",
        "log-unfenced",
        "one-check-false",
        "no-mechanism",
        "not-applicable",
        "malformed",
    ],
)
def test_the_v2_fence_is_asserted_from_the_checks_and_fails_closed(
    tmp_path, capsys, monkeypatch, proof, log, state
):
    _, v2, _ = _v2_run(tmp_path, capsys, monkeypatch, proof=proof, log=log)
    assert json.loads(v2.read_text())["fence"]["state"] == state


@pytest.mark.parametrize("listed", ["stateful", "docs,stateful", "docs stateful unit"])
def test_a_key_the_validator_lists_is_not_applicable_whatever_its_proof_says(
    tmp_path, capsys, monkeypatch, listed
):
    """bh-08gx1e: on a key the validator runs unfenced, the candidate ran on the bare runner and
    could have written any proof; the validator's list, not the proof, decides."""
    extra = ("--not-applicable-keys", listed)
    _, v2, _ = _v2_run(tmp_path, capsys, monkeypatch, *extra, proof=_FULL_PROOF)
    fence = json.loads(v2.read_text())["fence"]
    assert fence == {
        "state": "not-applicable",
        "mechanism": None,
        "checks": dict.fromkeys(signed.FENCE_CHECKS),
    }


def test_a_key_the_validator_does_not_list_keeps_its_proven_fence(tmp_path, capsys, monkeypatch):
    extra = ("--not-applicable-keys", "docs unit")
    _, v2, _ = _v2_run(tmp_path, capsys, monkeypatch, *extra, proof=_FULL_PROOF)
    assert json.loads(v2.read_text())["fence"]["state"] == "fenced"


def test_v2_is_not_written_without_the_flag_and_an_error_shard_still_parses(
    tmp_path, capsys, monkeypatch
):
    assert cli.main(_verdict_cli(tmp_path, "--error")) == 0
    out = Path(capsys.readouterr().out.strip()).parent
    assert not list(out.glob("verdict-v2-*"))
    assert cli.main(_verdict_cli(tmp_path, "--error", "--v2")) == 0
    document = json.loads((out / "verdict-v2-stateful-2-of-4.json").read_text())
    assert (document["outcome"], document["junit_sha256"]) == ("error", {})


def test_the_runner_object_reads_only_its_named_variables_and_fails_to_unknown():
    runner = cli.runner_from_env({"RUNNER_OS": "Linux", "SECRET_TOKEN": "dummy-planted"})
    assert runner["os"] == "Linux" and runner["arch"] == "unknown"
    assert "dummy-planted" not in json.dumps(runner)


def test_verdict_cli_reports_an_infrastructure_error_and_refuses_unrequested_shards(
    tmp_path, capsys
):
    assert cli.main(_verdict_cli(tmp_path, "--error")) == 0
    verdict = json.loads(Path(capsys.readouterr().out.strip()).read_text())
    assert (verdict["outcome"], verdict["exit_code"]) == ("error", None)
    assert "junit" not in verdict
    argv = _verdict_cli(tmp_path, "--exit-code", "0")
    argv[argv.index("--count") + 1] = "8"
    assert cli.main(argv) == 2
    assert "not in the request" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("flag", "measured", "field"),
    [("--tree", OTHER_TREE, "tree"), ("--sha", OTHER_COMMIT, "sha"), ("--sha", WRAPPER, "sha")],
    ids=["tree-mismatch", "sha-mismatch", "sha-is-the-wrapper"],
)
def test_verdict_cli_forces_error_when_the_measured_checkout_is_not_the_request(
    repo, tmp_path, capsys, flag, measured, field
):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "pytest-1-x.xml").write_text(PASSING)
    argv = _verdict_cli(tmp_path, "--exit-code", "0", "--junit-dir", str(reports))
    argv[argv.index(flag) + 1] = measured
    assert cli.main(argv) == 0
    captured = capsys.readouterr()
    assert "outcome forced to error" in captured.err and measured in captured.err
    verdict = json.loads(Path(captured.out.strip()).read_text())
    # It reports what was measured, never the request's values, and the key's 0 is discarded.
    assert verdict[field] == measured
    assert (verdict["outcome"], verdict["exit_code"]) == ("error", None)
    assert _schema(contract.VERDICT_SCHEMA_FILE).is_valid(verdict)
    record = validation_records.build_advisory_record(
        verdict, [reports / "pytest-1-x.xml"], now=lambda: FIXED_NOW
    )
    assert record["outcome"] == "error"


@pytest.mark.parametrize(
    ("tree", "sha"),
    [(OTHER_TREE, COMMIT), (TREE, OTHER_COMMIT), (OTHER_TREE, OTHER_COMMIT)],
    ids=["tree", "sha", "both"],
)
@pytest.mark.parametrize("exit_code", [0, 1, None])
def test_verdict_document_forces_error_on_any_checkout_mismatch(tree, sha, exit_code):
    request = contract.parse_request(_request())
    shard = request.shards()[1]
    assert contract.checkout_problems(request, tree=tree, sha=sha)
    verdict = contract.verdict_document(
        request,
        shard,
        tree=tree,
        sha=sha,
        backend="gh-actions",
        run_url=RUN_URL,
        wall_seconds=1.0,
        exit_code=exit_code,
    )
    assert (verdict["tree"], verdict["sha"]) == (tree, sha)
    assert (verdict["outcome"], verdict["exit_code"]) == ("error", None)
    assert "run_attempt" not in verdict


def test_verdict_document_keeps_the_outcome_when_the_checkout_is_the_request():
    request = contract.parse_request(_request())
    assert contract.checkout_problems(request, tree=TREE, sha=COMMIT) == ()
    verdict = contract.verdict_document(
        request,
        request.shards()[0],
        tree=TREE,
        sha=COMMIT,
        backend="gh-actions",
        run_url=RUN_URL,
        run_attempt=1,
        wall_seconds=1.0,
        exit_code=3,
    )
    assert (verdict["outcome"], verdict["exit_code"], verdict["run_attempt"]) == ("fail", 3, 1)


# ---- the collect document -------------------------------------------------------------------


def _collect(**changes) -> dict:
    value = {
        "schema": 1,
        "tree": TREE,
        "sha": COMMIT,
        "key": "stateful",
        "shards": 4,
        "backend": "gh-actions",
        "run_url": RUN_URL,
        "run_attempt": 1,
        "job_url": RUN_URL + "/job/9",
        "bead": "bh-x1.2",
        "outcome": "collected",
        "collected": {"selected": 19996, "total": 20503, "deselected": 507},
    }
    value.update(changes)
    return {k: v for k, v in value.items() if v is not ...}


VALID_COLLECTS = [
    _collect(),
    _collect(run_attempt=..., job_url=..., bead=...),
    _collect(job_url=None, bead=None),
    _collect(outcome="error", collected=None),
    _collect(collected={"selected": 0, "total": 0, "deselected": 0}),
    _collect(tree="1" * 64, sha="2" * 64, shards=32),
]

INVALID_COLLECTS = [
    _collect(schema=2),
    _collect(extra=1),
    _collect(collected=...),
    _collect(tree="A" * 40),
    _collect(sha=COMMIT[:12]),
    _collect(key="-x"),
    _collect(backend=""),
    _collect(shards=1),
    _collect(shards=33),
    _collect(shards=True),
    _collect(run_url="http://example.com/run"),
    _collect(job_url="ftp://x"),
    _collect(run_attempt=0),
    _collect(bead="bad bead"),
    _collect(outcome="pass"),
    _collect(outcome="error"),
    _collect(collected=None),
    _collect(collected={"selected": 1, "total": 1}),
    _collect(collected={"selected": -1, "total": 0, "deselected": 1}),
    [],
]


@pytest.mark.parametrize("document", VALID_COLLECTS)
def test_every_schema_valid_collect_document_parses(document):
    assert _schema(contract.COLLECT_SCHEMA_FILE).is_valid(document)
    parsed = contract.parse_collect(document)
    assert (parsed["key"], parsed["outcome"]) == (document["key"], document["outcome"])


@pytest.mark.parametrize("document", INVALID_COLLECTS)
def test_every_schema_invalid_collect_document_is_refused_by_the_parser(document):
    assert not _schema(contract.COLLECT_SCHEMA_FILE).is_valid(document)
    with pytest.raises(contract.CollectDocumentError):
        contract.parse_collect(document)


@pytest.mark.parametrize(
    "collected",
    [
        # selected + deselected == total cannot be a JSON Schema rule,
        {"selected": 5, "total": 6, "deselected": 0},
        # and JSON Schema's "integer" admits 1.0; the one parser enforces both.
        {"selected": 1.0, "total": 1, "deselected": 0},
    ],
)
def test_collect_rules_json_schema_cannot_express_are_the_parsers(collected):
    document = _collect(collected=collected)
    assert _schema(contract.COLLECT_SCHEMA_FILE).is_valid(document)
    with pytest.raises(contract.CollectDocumentError, match="selected \\+ deselected == total"):
        contract.parse_collect(document)


def test_the_collect_schema_names_the_parsers_fields():
    schema = contract.collect_json_schema()
    assert set(schema["required"]) == contract.COLLECT_REQUIRED_FIELDS
    assert set(schema["properties"]) == (
        contract.COLLECT_REQUIRED_FIELDS | contract.COLLECT_OPTIONAL_FIELDS
    )


def _collect_cli(tmp_path: Path, *extra: str) -> list[str]:
    request = tmp_path / "validate-request.json"
    request.write_text(json.dumps(_request()))
    return [
        "collect",
        "--request",
        str(request),
        "--key",
        "stateful",
        "--count",
        "4",
        "--tree",
        TREE,
        "--sha",
        COMMIT,
        "--repository",
        "example/example",
        "--run-id",
        "1",
        "--run-attempt",
        "2",
        "--out",
        str(tmp_path / "out"),
        *extra,
    ]


def test_collect_cli_writes_the_collect_document(tmp_path, capsys):
    argv = _collect_cli(tmp_path, "--selected", "19996", "--deselected", "507")
    assert cli.main(argv) == 0
    written = Path(capsys.readouterr().out.strip())
    assert (written.name, written.parent.name) == ("collect-stateful-of-4.json", "out")
    document = json.loads(written.read_text())
    assert _schema(contract.COLLECT_SCHEMA_FILE).is_valid(document)
    parsed = contract.parse_collect(document)
    assert parsed["collected"] == {"selected": 19996, "total": 20503, "deselected": 507}
    assert (parsed["tree"], parsed["sha"], parsed["key"], parsed["shards"]) == (
        TREE,
        COMMIT,
        "stateful",
        4,
    )
    assert (parsed["run_url"], parsed["run_attempt"], parsed["bead"]) == (RUN_URL, 2, "bh-x1.2")


@pytest.mark.parametrize(
    ("flag", "measured", "field"),
    [("--tree", OTHER_TREE, "tree"), ("--sha", OTHER_COMMIT, "sha"), ("--sha", WRAPPER, "sha")],
    ids=["tree-mismatch", "sha-mismatch", "sha-is-the-wrapper"],
)
def test_collect_cli_marks_error_when_the_measured_checkout_is_not_the_request(
    tmp_path, capsys, flag, measured, field
):
    argv = _collect_cli(tmp_path, "--selected", "12")
    argv[argv.index(flag) + 1] = measured
    assert cli.main(argv) == 0
    captured = capsys.readouterr()
    assert "outcome forced to error" in captured.err and measured in captured.err
    document = json.loads(Path(captured.out.strip()).read_text())
    assert document[field] == measured
    assert (document["outcome"], document["collected"]) == ("error", None)
    assert _schema(contract.COLLECT_SCHEMA_FILE).is_valid(document)


def test_collect_cli_reports_a_failed_collection_and_refuses_what_the_request_does_not_shard(
    tmp_path, capsys
):
    assert cli.main(_collect_cli(tmp_path, "--error")) == 0
    document = json.loads(Path(capsys.readouterr().out.strip()).read_text())
    assert (document["outcome"], document["collected"]) == ("error", None)
    argv = _collect_cli(tmp_path, "--selected", "1")
    argv[argv.index("--count") + 1] = "8"
    assert cli.main(argv) == 2
    assert "not in the request" in capsys.readouterr().err
    argv = _collect_cli(tmp_path, "--selected", "1")
    argv[argv.index("--key") + 1] = "docs"
    argv[argv.index("--count") + 1] = "1"
    assert cli.main(argv) == 2  # docs is unsharded: no collect job, no collect name
    assert "collect artifact" in capsys.readouterr().err
    assert cli.main(_collect_cli(tmp_path, "--selected", "-1")) == 2
    assert "collect document collected" in capsys.readouterr().err


def test_run_url_is_one_canonical_form_without_attempts():
    assert contract.run_url("example/example", 1) == RUN_URL
    assert "/attempts/" not in contract.run_url("o/r", 49054534587)
    for repository, run_id in [
        ("no-slash", 1),
        ("a/b/c", 1),
        ("o/r", 0),
        ("o/r", True),
        ("o/r", "5"),
    ]:
        with pytest.raises(ValueError):
            contract.run_url(repository, run_id)


def test_the_contract_module_imports_only_the_standard_library():
    import ast

    tree = ast.parse(Path(contract.__file__).read_text())
    top = [
        node
        for node in tree.body
        if isinstance(node, ast.Import | ast.ImportFrom)
        and not (isinstance(node, ast.ImportFrom) and node.module == "__future__")
    ]
    modules = {
        alias.name.split(".")[0]
        for node in top
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {node.module.split(".")[0] for node in top if isinstance(node, ast.ImportFrom)}
    assert modules <= {
        "argparse",
        "json",
        "re",
        "sys",
        "collections",
        "dataclasses",
        "pathlib",
        "typing",
    }


# ---- RemoteBackend: the conformance kit against the fake ------------------------------------


class _FakeHarness:
    ref_prefix = contract.REF_PREFIX
    max_steps = 8

    def __init__(self, workdir: Path, **script) -> None:
        self.backend = FakeRemoteBackend(workdir=workdir, **script)
        self.request = contract.parse_request(_request())

    def advance(self, ref):
        self.backend.advance(ref)


@kit.parametrize_scenarios()
def test_the_fake_backend_passes_the_conformance_kit(scenario, tmp_path):
    kit.run_scenario(scenario, lambda: _FakeHarness(tmp_path))


@kit.parametrize_scenarios()
def test_a_failing_fake_run_passes_the_conformance_kit(scenario, tmp_path):
    kit.run_scenario(
        scenario,
        lambda: _FakeHarness(
            tmp_path, failing=frozenset({"stateful-2-of-4"}), missing=frozenset({"docs-1-of-1"})
        ),
    )


@kit.parametrize_scenarios()
def test_a_fake_that_cannot_cancel_still_passes_the_conformance_kit(scenario, tmp_path):
    # The cancel scenarios skip (RemoteCancelUnsupported); every other one still runs.
    kit.run_scenario(scenario, lambda: _FakeHarness(tmp_path, can_cancel=False))


def test_the_kit_has_cancel_scenarios():
    names = {scenario.name for scenario in kit.SCENARIOS}
    assert {
        "cancel_ends_an_open_run_as_cancelled",
        "cancel_is_idempotent",
        "cancel_of_a_completed_run_changes_nothing",
    } <= names


def test_fake_cancel_stops_an_open_run_and_is_idempotent(tmp_path):
    backend = FakeRemoteBackend(workdir=tmp_path)
    ref = backend.submit(contract.parse_request(_request()))
    backend.advance(ref)
    backend.advance(ref)
    assert backend.poll(ref).state == "running"
    backend.cancel(ref)
    status = backend.poll(ref)
    assert (status.state, status.conclusion) == ("completed", "cancelled")
    assert status.run.run_id is not None
    assert backend.fetch(status.run) == []
    backend.cancel(status.run)
    assert backend.poll(ref) == status and backend.cancels == 1


def test_fake_cancel_before_the_run_is_visible_and_after_completion(tmp_path):
    backend = FakeRemoteBackend(workdir=tmp_path)
    request = contract.parse_request(_request())
    ref = backend.submit(request)
    backend.cancel(ref)  # pushed, no run visible yet
    assert backend.poll(ref).conclusion == "cancelled"
    done = backend.submit(request)  # a resubmit restarts the run (force-push)
    backend.complete(done)
    final = backend.poll(done)
    backend.cancel(final.run)
    assert backend.poll(done) == final and final.conclusion == "success"
    assert backend.cancels == 1


def test_fake_cancel_refuses_an_unknown_ref_and_reports_unsupported(tmp_path):
    with pytest.raises(remote_backend.RemoteBackendError):
        FakeRemoteBackend(workdir=tmp_path).cancel(_run_ref())
    backend = FakeRemoteBackend(workdir=tmp_path, can_cancel=False)
    ref = backend.submit(contract.parse_request(_request()))
    with pytest.raises(remote_backend.RemoteCancelUnsupported):
        backend.cancel(ref)
    assert issubclass(remote_backend.RemoteCancelUnsupported, remote_backend.RemoteBackendError)


def test_a_rerun_of_a_cancelled_fake_run_runs_again(tmp_path):
    backend = FakeRemoteBackend(workdir=tmp_path)
    ref = backend.submit(contract.parse_request(_request()))
    backend.cancel(ref)
    backend.rerun(ref)
    backend.complete(ref)
    status = backend.poll(ref)
    assert (status.conclusion, status.run.run_attempt) == ("success", 2)
    assert backend.fetch(status.run)


def test_the_fake_satisfies_the_protocol_and_reports_missing_and_failing_shards(repo, tmp_path):
    backend = FakeRemoteBackend(
        workdir=tmp_path, failing=frozenset({"stateful-3-of-4"}), missing=frozenset({"docs-1-of-1"})
    )
    assert isinstance(backend, remote_backend.RemoteBackend)
    request = contract.parse_request(_request())
    ref = backend.submit(request)
    assert backend.poll(ref).state == "queued" and backend.poll(ref).run.run_id is None
    with pytest.raises(remote_backend.RemoteRunNotComplete):
        backend.fetch(ref)
    backend.complete(ref)
    status = backend.poll(ref)
    assert (status.state, status.conclusion) == ("completed", "failure")
    verdicts = backend.fetch(status.run)
    assert [m.label for m in remote_backend.missing_shards(request, verdicts)] == ["docs-1-of-1"]
    records = [
        validation_records.ingest_advisory(repo, v.verdict, v.junit_paths, now=lambda: FIXED_NOW)
        for v in verdicts
    ]
    assert [(r["shard"]["index"], r["outcome"]) for r in records] == [
        (1, "pass"),
        (2, "pass"),
        (3, "fail"),
        (4, "pass"),
    ]
    assert all(r["run_url"] == status.run.run_url for r in records)
    # The files are where the artifact names say.
    for verdict in verdicts:
        folder = tmp_path / str(status.run.run_id)
        assert (folder / verdict.shard.name / verdict.shard.verdict_file).is_file()
        assert all(
            p.parent.name == verdict.shard.sibling("junit").name for p in verdict.junit_paths
        )


def test_a_fake_with_its_own_ref_base_submits_force_updates_and_prunes_only_under_it(tmp_path):
    """bh-am7yv4: ``ref_base: refs/heads/alice/ci/`` -- every submit, re-submit (force-update)
    and prune stays under the base; a legacy sweep takes only exact legacy lane names."""
    now = [datetime(2026, 12, 14, tzinfo=UTC)]
    backend = FakeRemoteBackend(
        workdir=tmp_path, ref_base="refs/heads/alice/ci/", clock=lambda: now[0]
    )
    assert backend.ref_prefix == "refs/heads/alice/ci/"
    request = contract.parse_request(_request())
    first = backend.submit(request)
    again = backend.submit(request)  # the same candidate: the same ref, force-updated
    shadow = backend.submit_shadow(request)
    assert first.ref == again.ref == f"refs/heads/alice/ci/{request.bead}-{request.commit[:12]}"
    assert shadow.ref.startswith("refs/heads/alice/ci/shadow/")
    outside = {
        "refs/heads/main": now[0] - timedelta(days=400),
        "refs/heads/bh/validate/bh-a-aaaaaaaaaaaa": now[0] - timedelta(days=400),
        "refs/heads/validate/bh-b-bbbbbbbbbbbb": now[0] - timedelta(days=400),
        "refs/heads/validate/shadow/bh-c-cccccccccccc": now[0] - timedelta(days=400),
        "refs/heads/validate/free-form": now[0] - timedelta(days=400),
    }
    backend.remote_refs.update(outside)
    now[0] += timedelta(days=8)
    gone = backend.prune()
    assert gone and all(ref.startswith("refs/heads/alice/ci/") for ref in gone)
    assert set(outside) <= set(backend.remote_refs)
    assert backend.prune(legacy=True) == ["refs/heads/validate/bh-b-bbbbbbbbbbbb"]
    with pytest.raises(ValueError, match="ref_prefix must be the ref_base"):
        FakeRemoteBackend(
            workdir=tmp_path, ref_base="refs/heads/alice/ci/", ref_prefix=contract.REF_PREFIX
        )


def test_the_fake_refuses_an_unknown_ref(tmp_path):
    backend = FakeRemoteBackend(workdir=tmp_path)
    ref = _run_ref()
    with pytest.raises(remote_backend.RemoteBackendError):
        backend.poll(ref)


def _run_ref(**changes) -> remote_backend.RunRef:
    value = {
        "backend": "gh-actions",
        "repository": "example/example",
        "ref": "refs/heads/validate/bh-x-" + COMMIT[:12],
        "head_sha": WRAPPER,
        "commit": COMMIT,
        "tree": TREE,
        "bead": "bh-x",
    }
    value.update(changes)
    return remote_backend.RunRef(**value)


def test_run_status_and_run_ref_invariants():
    ref = _run_ref()
    with pytest.raises(ValueError):
        remote_backend.RunStatus(state="completed", run=ref)
    with pytest.raises(ValueError):
        remote_backend.RunStatus(state="running", run=ref, conclusion="success")
    with pytest.raises(ValueError):
        remote_backend.RunStatus(state="finished", run=ref)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        remote_backend.RunRef(**{**ref.__dict__, "repository": "no-slash"})
    with pytest.raises(ValueError):
        remote_backend.RunRef(**{**ref.__dict__, "run_id": 5})  # no attempt
    with pytest.raises(ValueError):
        remote_backend.RunRef(**{**ref.__dict__, "run_attempt": 1})  # no run id
    with pytest.raises(ValueError):
        remote_backend.RunRef(**{**ref.__dict__, "run_id": 5, "run_attempt": 0})
    with pytest.raises(ValueError):
        remote_backend.RunRef(**{**ref.__dict__, "run_id": True, "run_attempt": 1})
    with pytest.raises(ValueError):
        remote_backend.RunRef(**{**ref.__dict__, "commit": "HEAD"})
    assert ref.run_url is None
    found = ref.with_run(5)
    assert found.same_request(ref) and found != ref and found.run_attempt == 1
    # The URL is derived, canonical, and the same for every attempt of the run.
    assert found.run_url == contract.run_url("example/example", 5)
    assert ref.with_run(5, 3).run_url == found.run_url
    assert ref.with_run(5, 3).same_request(found)


def _identity_verdict(**changes) -> dict:
    value = {"run_url": contract.run_url("example/example", 5), "bead": "bh-x"}
    value.update(changes)
    return _verdict(**value)


def test_verdict_identity_accepts_any_attempt_of_the_correlated_run():
    ref = _run_ref().with_run(5, 2)
    assert remote_backend.verdict_identity_problem(ref, _identity_verdict()) is None
    for attempt in (1, 2):
        verdict = _identity_verdict(run_attempt=attempt)
        assert remote_backend.verdict_identity_problem(ref, verdict) is None
    assert remote_backend.verdict_identity_problem(ref, _identity_verdict(bead=...)) is None


@pytest.mark.parametrize(
    ("changes", "needle"),
    [
        ({"sha": WRAPPER}, "sha"),  # the wrapper W, not the candidate C
        ({"sha": OTHER_COMMIT}, "sha"),
        ({"sha": ...}, "sha"),
        ({"tree": OTHER_TREE}, "tree"),
        ({"run_url": "https://github.com/example/example/actions/runs/5/attempts/2"}, "run_url"),
        ({"run_url": "https://github.com/example/example/actions/runs/6"}, "run_url"),
        ({"run_url": "https://github.com/other/example/actions/runs/5"}, "run_url"),
        ({"run_attempt": 3}, "run_attempt"),
        ({"run_attempt": 0}, "run_attempt"),
        ({"run_attempt": True}, "run_attempt"),
        ({"backend": "other"}, "backend"),
        ({"bead": "bh-y"}, "bead"),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_verdict_identity_fails_closed_on_each_mismatch(changes, needle):
    ref = _run_ref().with_run(5, 2)
    problem = remote_backend.verdict_identity_problem(ref, _identity_verdict(**changes))
    assert problem is not None and needle in problem


def test_verdict_identity_needs_a_found_run():
    problem = remote_backend.verdict_identity_problem(_run_ref(), _identity_verdict())
    assert problem is not None and "not been found" in problem


def test_a_fake_rerun_keeps_the_run_id_and_url_and_bumps_the_attempt(tmp_path):
    backend = FakeRemoteBackend(workdir=tmp_path)
    request = contract.parse_request(_request())
    ref = backend.submit(request)
    with pytest.raises(remote_backend.RemoteBackendError):
        backend.rerun(ref)  # not completed yet
    backend.complete(ref)
    first = backend.poll(ref).run
    stale = backend.fetch(first)[0].verdict
    assert (first.run_attempt, stale["run_attempt"]) == (1, 1)
    backend.rerun(ref)
    assert backend.poll(ref).state == "queued"
    backend.complete(ref)
    second = backend.poll(ref).run
    assert (second.run_id, second.run_url, second.run_attempt) == (
        first.run_id,
        first.run_url,
        2,
    )
    fresh = backend.fetch(second)
    assert {v.verdict["run_attempt"] for v in fresh} == {2}
    assert all(remote_backend.verdict_identity_problem(second, v.verdict) is None for v in fresh)
    # Any attempt of the run counts against the latest ref; a newer attempt than a stale ref
    # knows of does not.
    assert remote_backend.verdict_identity_problem(second, stale) is None
    assert "run_attempt" in remote_backend.verdict_identity_problem(first, fresh[0].verdict)


def test_the_port_and_fake_reference_the_store_and_define_no_record_model():
    # The record model is bh-euyxw3's: the conformance kit builds records with its function, and
    # no module of this contract defines an advisory record, its schema or its store.
    assert kit.record_of.__module__ == "harness.remote_backend_conformance"
    from beadhive.modules.work.application import remote_backend_fake

    store = {
        "ADVISORY_KIND",
        "ADVISORY_OUTCOMES",
        "advisory_outcome",
        "advisory_records",
        "build_advisory_record",
        "ingest_advisory",
        "is_advisory_record",
    }
    for module in (contract, remote_backend, remote_backend_fake, cli):
        assert not store & set(vars(module)), module.__name__


def test_the_contract_and_port_modules_import_no_root_module():
    import ast

    for module in (contract, remote_backend):
        tree = ast.parse(Path(module.__file__).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                assert node.level <= 2, (module.__name__, node.module)
            if isinstance(node, ast.ImportFrom) and not node.level:
                assert not (node.module or "").startswith("beadhive"), node.module


# ---- shard reconciliation (bh-dv4eo Recommendation item 6) ----------------------------------

#: Each planted shard's JUnit counts sum to 3 tests (PASSING_COUNTS), so 4 shards ran 12.
RECONCILE_REF = _run_ref().with_run(5, 2)
STATEFUL = contract.KeyRequest("stateful", 4)


def _shard_verdict(index: int, count: int = 4, key: str = "stateful", **changes):
    body = _identity_verdict(key=key, shard={"index": index, "count": count}, **changes)
    return remote_backend.RemoteVerdict(
        shard=contract.ArtifactName("verdict", key, index, count), verdict=body
    )


def _reconcile_inputs() -> tuple[dict, list]:
    collect = _collect(
        run_url=contract.run_url("example/example", 5),
        run_attempt=2,
        bead="bh-x",
        collected={"selected": 12, "total": 12, "deselected": 0},
    )
    verdicts = [_shard_verdict(index) for index in range(1, 5)]
    verdicts.append(_shard_verdict(1, count=1, key="docs"))  # another key: ignored
    return collect, verdicts


def _with_collect(**changes):
    return lambda collect, verdicts: ({**collect, **changes}, verdicts)


def _replace_shard(position: int, verdict):
    def change(collect, verdicts):
        verdicts = list(verdicts)
        verdicts[position] = verdict
        return collect, verdicts

    return change


RECONCILE_FAILURES = [
    ("collect-missing", lambda c, v: (None, v), "no collect document"),
    (
        "collect-unparsable",
        _with_collect(collected={"selected": 12, "total": 13, "deselected": 0}),
        "selected + deselected == total",
    ),
    ("collect-other-tree", _with_collect(tree=OTHER_TREE), "collect document tree"),
    ("collect-other-sha", _with_collect(sha=OTHER_COMMIT), "collect document sha"),
    ("collect-names-the-wrapper", _with_collect(sha=WRAPPER), "collect document sha"),
    (
        "collect-other-run",
        _with_collect(run_url=contract.run_url("example/example", 6)),
        "collect document run_url",
    ),
    ("collect-later-attempt", _with_collect(run_attempt=3), "collect document run_attempt"),
    ("collect-other-backend", _with_collect(backend="other"), "collect document backend"),
    ("collect-other-bead", _with_collect(bead="bh-y"), "collect document bead"),
    ("collect-other-key", _with_collect(key="integration"), "collect document names key"),
    ("collect-other-count", _with_collect(shards=8), "planned for 8 shards"),
    (
        "collect-error",
        _with_collect(outcome="error", collected=None),
        "collect job reported error",
    ),
    (
        "shard-of-another-count",
        _replace_shard(1, _shard_verdict(2, count=8)),
        "shard 2/8 is not one of 1..4",
    ),
    ("shard-twice", _replace_shard(1, _shard_verdict(1)), "shard 1 was fetched twice"),
    (
        "shard-json-disagrees-with-its-artifact",
        _replace_shard(
            2,
            remote_backend.RemoteVerdict(
                shard=contract.ArtifactName("verdict", "stateful", 3, 4),
                verdict=_shard_verdict(2).verdict,
            ),
        ),
        "artifact verdict-stateful-3-of-4 holds the verdict of another shard",
    ),
    ("shard-missing", lambda c, v: (c, v[:2] + v[3:]), "missing shard(s) 3"),
    (
        "test-dropped",
        _with_collect(collected={"selected": 13, "total": 13, "deselected": 0}),
        "the shards ran 12 tests but the key collected 13",
    ),
    (
        "test-run-twice",
        _with_collect(collected={"selected": 11, "total": 11, "deselected": 0}),
        "the shards ran 12 tests but the key collected 11",
    ),
    (
        "collect-vacuous",
        _with_collect(collected={"selected": 0, "total": 3, "deselected": 3}),
        "the key collected 0 tests (vacuous)",
    ),
    (
        "shard-without-counts",
        _replace_shard(3, _shard_verdict(4, counts=...)),
        "shard 4 has no JUnit counts",
    ),
    (
        "shard-unparsable",
        _replace_shard(0, _shard_verdict(1, counts={"passed": -1})),
        "advisory verdict counts",
    ),
]


def test_a_reconciling_shard_set_has_no_problems():
    collect, verdicts = _reconcile_inputs()
    assert contract.parse_collect(collect)
    assert remote_backend.reconcile_shards(RECONCILE_REF, STATEFUL, collect, verdicts) == ()
    # Any attempt of the run counts, as for a verdict.
    collect["run_attempt"] = 1
    assert remote_backend.reconcile_shards(RECONCILE_REF, STATEFUL, collect, verdicts) == ()


@pytest.mark.parametrize(
    ("change", "needle"),
    [case[1:] for case in RECONCILE_FAILURES],
    ids=[case[0] for case in RECONCILE_FAILURES],
)
def test_shard_reconciliation_fails_closed(change, needle):
    collect, verdicts = change(*_reconcile_inputs())
    problems = remote_backend.reconcile_shards(RECONCILE_REF, STATEFUL, collect, verdicts)
    assert problems and any(needle in problem for problem in problems), problems
    assert all(problem.startswith("stateful (4 shards): ") for problem in problems)


def test_an_unreconciled_key_is_recorded_as_errors(repo, tmp_path):
    report = _report(tmp_path)
    verdict = _shard_verdict(2)
    verdict = remote_backend.RemoteVerdict(verdict.shard, verdict.verdict, (report,))
    downgraded = remote_backend.unreconciled(verdict, ["stateful (4 shards): planted"])
    assert downgraded.problems == ("stateful (4 shards): planted",)
    assert (downgraded.verdict["outcome"], downgraded.verdict["exit_code"]) == ("error", None)
    assert {k: v for k, v in downgraded.verdict.items() if k not in ("outcome", "exit_code")} == {
        k: v for k, v in verdict.verdict.items() if k not in ("outcome", "exit_code")
    }
    assert verdict.verdict["outcome"] == "pass"  # the original is not mutated
    record = validation_records.ingest_advisory(
        repo, downgraded.verdict, downgraded.junit_paths, now=lambda: FIXED_NOW
    )
    assert record["outcome"] == "error"


def test_an_unreconciled_genuine_failure_keeps_its_fail(repo, tmp_path):
    # bh-ggzzgt.3 r3 nit N1: a shard that failed stays "fail", it is not weakened to "error".
    report = tmp_path / "pytest-1-x.xml"
    report.write_text(
        '<testsuites><testsuite name="pytest" tests="3">'
        '<testcase classname="t" name="a"><failure message="x"/></testcase>'
        '<testcase classname="t" name="b"/><testcase classname="t" name="c"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    failed = _shard_verdict(
        2, outcome="fail", exit_code=1, counts={"passed": 2, "failed": 1, "skipped": 0, "errors": 0}
    )
    failed = remote_backend.RemoteVerdict(failed.shard, failed.verdict, (report,))
    kept = remote_backend.unreconciled(failed, ["stateful (4 shards): planted"])
    assert kept.problems == ("stateful (4 shards): planted",)
    assert kept.verdict == failed.verdict
    record = validation_records.ingest_advisory(
        repo, kept.verdict, kept.junit_paths, now=lambda: FIXED_NOW
    )
    assert record["outcome"] == "fail"


def test_a_vacuous_collect_is_a_problem_even_when_the_shards_agree():
    # bh-ggzzgt.3 r3 nit N2: 0 selected and 0 run "reconcile" by counts, yet prove nothing.
    collect, _ = _reconcile_inputs()
    collect["collected"] = {"selected": 0, "total": 0, "deselected": 0}
    empty = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    verdicts = [_shard_verdict(index, counts=empty) for index in range(1, 5)]
    problems = remote_backend.reconcile_shards(RECONCILE_REF, STATEFUL, collect, verdicts)
    assert problems == ("stateful (4 shards): the key collected 0 tests (vacuous)",)


def test_a_fake_run_writes_collect_documents_and_reconciles(tmp_path):
    backend = FakeRemoteBackend(workdir=tmp_path)
    ref = backend.submit(contract.parse_request(_request()))
    backend.complete(ref)
    status = backend.poll(ref)
    verdicts = backend.fetch(status.run)
    assert not [v for v in verdicts if v.problems]
    written = tmp_path / str(status.run.run_id) / "collect-stateful-of-4"
    document = json.loads((written / "collect-stateful-of-4.json").read_text())
    assert _schema(contract.COLLECT_SCHEMA_FILE).is_valid(document)
    assert contract.parse_collect(document)["collected"]["selected"] == 4
    assert remote_backend.verdict_identity_problem(status.run, document) is None
    assert not (tmp_path / str(status.run.run_id) / "collect-docs-of-1").exists()


def test_a_fake_run_that_drops_a_test_fails_the_conformance_kit(repo, tmp_path):
    # Every job is green, yet the shards ran one test fewer than the key selects.
    harness = _FakeHarness(tmp_path, dropped=frozenset({"stateful"}))
    reconcile = next(
        s for s in kit.SCENARIOS if s.name == "sharded_keys_reconcile_or_record_errors"
    )
    with pytest.raises(AssertionError, match="do not reconcile"):
        reconcile.run(harness)
    backend = FakeRemoteBackend(workdir=tmp_path / "again", dropped=frozenset({"stateful"}))
    ref = backend.submit(contract.parse_request(_request()))
    backend.complete(ref)
    status = backend.poll(ref)
    assert status.conclusion == "success"
    verdicts = backend.fetch(status.run)
    records = {
        (v.shard.key, v.shard.index): validation_records.ingest_advisory(
            repo, v.verdict, v.junit_paths, now=lambda: FIXED_NOW
        )["outcome"]
        for v in verdicts
    }
    assert records == {**{("stateful", i): "error" for i in range(1, 5)}, ("docs", 1): "pass"}
    assert all(
        v.problems == ("stateful (4 shards): the shards ran 4 tests but the key collected 5",)
        for v in verdicts
        if v.shard.key == "stateful"
    )


def test_a_fake_run_without_its_collect_document_records_errors(tmp_path):
    backend = FakeRemoteBackend(workdir=tmp_path, missing=frozenset({"stateful-of-4"}))
    ref = backend.submit(contract.parse_request(_request()))
    backend.complete(ref)
    status = backend.poll(ref)
    assert status.conclusion == "failure"
    stateful = [v for v in backend.fetch(status.run) if v.shard.key == "stateful"]
    assert len(stateful) == 4
    assert all(v.verdict["outcome"] == "error" for v in stateful)
    assert all("no collect document" in v.problems[0] for v in stateful)


# ---- work.validation_remote -----------------------------------------------------------------


def _cfg(section: dict) -> dict:
    return {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": {"validation_remote": section},
    }


def test_the_section_is_disabled_by_default():
    section = WorkConfig().validation_remote
    assert section.enabled is False and section.problems() == []
    assert section.ref_prefix == section.ref_base == contract.REF_PREFIX
    assert section.max_parallel == contract.DEFAULT_MAX_PARALLEL == 17
    assert (section.backend, section.keys, section.shards) == ("gh-actions", [], {})


def test_config_bounds_are_the_wire_contracts():
    assert config_contracts.REMOTE_VALIDATION_REF_PREFIX == contract.REF_PREFIX
    assert config_contracts.REMOTE_VALIDATION_REF_BASE == contract.REF_PREFIX
    assert config_contracts.REMOTE_VALIDATION_LEGACY_REF_BASE == contract.LEGACY_REF_PREFIX
    assert contract.REF_PREFIX == "refs/heads/bh/validate/"
    assert config_contracts.REMOTE_VALIDATION_MAX_PARALLEL == contract.MAX_PARALLEL == 20
    assert config_contracts.REMOTE_VALIDATION_DEFAULT_MAX_PARALLEL == contract.DEFAULT_MAX_PARALLEL
    assert config_contracts.REMOTE_VALIDATION_MAX_SHARDS == contract.MAX_SHARDS


def test_a_complete_section_validates():
    section = {
        "enabled": True,
        "repository": "beadhive/beadhive",
        "keys": ["stateful", "docs"],
        "shards": {"stateful": 4},
        "max_parallel": 12,
        "ref_prefix": "refs/heads/bh/validate/",
    }
    errors = [p for p in validate_config(_cfg(section)) if p["level"] == "error"]
    assert errors == []
    model = RemoteValidationConfig(**section)
    assert model.problems() == []
    assert (model.shard_count("stateful"), model.shard_count("docs")) == (4, 1)


@pytest.mark.parametrize(
    ("section", "needle"),
    [
        ({"max_parallel": 21}, "max_parallel"),
        ({"max_parallel": 0}, "max_parallel"),
        ({"ref_prefix": "refs/heads/main/"}, "ref_prefix"),
        ({"ref_prefix": "refs/heads/bh/validate"}, "ref_prefix"),
        ({"ref_prefix": "refs/heads/bh/validate/../main/"}, "ref_prefix"),
        ({"ref_prefix": "refs/tags/bh/validate/"}, "ref_prefix"),
        ({"ref_prefix": "refs/heads/wt/bead/"}, "ref_prefix"),
        ({"ref_base": "refs/heads/"}, "ref_base"),
        ({"ref_base": "refs/heads/main/"}, "ref_base"),
        ({"ref_base": "refs/heads/wt/"}, "ref_base"),
        ({"ref_base": "refs/tags/x/"}, "ref_base"),
        ({"ref_base": "refs/heads/bh/validate"}, "ref_base"),
        ({"ref_base": "refs/heads/a..b/"}, "ref_base"),
        ({"backend": "jenkins"}, "backend"),
        ({"repository": "no-slash"}, "repository"),
        ({"keys": ["a", "a"]}, "keys"),
        ({"keys": ["a"], "shards": {"a": 33}}, "shards"),
        ({"keys": ["a"], "shards": {"a": 0}}, "shards"),
        ({"surprise": 1}, "surprise"),
    ],
)
def test_an_invalid_section_is_rejected(section, needle):
    with pytest.raises(ValidationError, match=needle):
        RemoteValidationConfig(**section)
    errors = [p for p in validate_config(_cfg(section)) if p["level"] == "error"]
    assert errors and any(needle in p["message"] for p in errors), errors


def test_a_sub_prefix_of_validate_is_allowed():
    assert RemoteValidationConfig(ref_prefix="refs/heads/bh/validate/team/").ref_prefix.endswith(
        "team/"
    )


def test_the_ref_prefix_follows_the_effective_ref_base():
    """bh-am7yv4: ``ref_prefix`` defaults to ``ref_base``; one outside it loads (a layer may be
    partial) and the merged, enabled section names it in ``problems()``."""
    section = RemoteValidationConfig(ref_base="refs/heads/alice/ci/")
    assert section.ref_prefix == "refs/heads/alice/ci/"
    assert section.model_dump(exclude_unset=True) == {"ref_base": "refs/heads/alice/ci/"}
    narrowed = RemoteValidationConfig(
        ref_base="refs/heads/alice/ci/", ref_prefix="refs/heads/alice/ci/team/"
    )
    assert narrowed.ref_prefix == "refs/heads/alice/ci/team/"
    outside = RemoteValidationConfig(
        enabled=True,
        repository="example/example",
        keys=["unit"],
        ref_base="refs/heads/alice/ci/",
        ref_prefix=contract.REF_PREFIX,
    )
    [problem] = outside.problems()
    assert "ref_prefix (refs/heads/bh/validate/) must be the effective ref_base" in problem
    assert "(refs/heads/alice/ci/)" in problem
    legacy = RemoteValidationConfig(ref_base=contract.LEGACY_REF_PREFIX)
    assert legacy.ref_prefix == contract.LEGACY_REF_PREFIX


@pytest.mark.parametrize(
    "prefix", ["refs/heads/validate/", "refs/heads/validate/team/", "refs/heads/validate/a/b/"]
)
def test_a_legacy_ref_prefix_without_a_ref_base_keeps_the_legacy_base(prefix):
    """bh-am7yv4 review: the pre-upgrade runbook's ``ref_prefix: refs/heads/validate/`` (no
    ``ref_base``) still loads, and its effective base is the legacy one, so it pushes, prunes
    and (with no stranded namespace) sweeps nothing, exactly where it did before."""
    section = {"enabled": True, "repository": "example/example", "keys": ["unit"]}
    section["ref_prefix"] = prefix
    errors = [p for p in validate_config(_cfg(section)) if p["level"] == "error"]
    assert errors == []
    model = RemoteValidationConfig(**section)
    assert (model.ref_base, model.ref_prefix) == (contract.LEGACY_REF_PREFIX, prefix)
    assert model.problems() == []
    assert model.model_dump(exclude_unset=True)["ref_prefix"] == prefix
    assert "ref_base" not in model.model_dump(exclude_unset=True)


def test_a_layer_that_sets_only_ref_base_loads():
    """bh-am7yv4 review: the defaults layer does not pin a derived ``ref_prefix``, so a fleet
    document that sets only ``ref_base`` loads and moves the prefix with it."""
    section = {"ref_base": "refs/heads/alice/ci/"}
    assert [p for p in validate_config(_cfg(section)) if p["level"] == "error"] == []
    resolved = resolve_config(ResolutionInputs(fleet=_cfg(section))).settings
    remote = resolved.work.validation_remote
    assert (remote.ref_base, remote.ref_prefix) == ("refs/heads/alice/ci/", "refs/heads/alice/ci/")
    legacy = resolve_config(
        ResolutionInputs(fleet=_cfg({"ref_prefix": "refs/heads/validate/"}))
    ).settings.work.validation_remote
    assert legacy.ref_base == contract.LEGACY_REF_PREFIX


def test_only_a_dump_asked_to_omits_the_derived_namespace():
    """The ordinary dump keeps every effective value; only the resolution defaults layer
    (:data:`DUMP_OMIT_DERIVED`) leaves a derived ``ref_base`` / ``ref_prefix`` out."""
    section = RemoteValidationConfig(ref_base="refs/heads/alice/ci/")
    assert section.model_dump()["ref_prefix"] == "refs/heads/alice/ci/"
    omitted = section.model_dump(context={config_contracts.DUMP_OMIT_DERIVED: True})
    assert omitted["ref_base"] == "refs/heads/alice/ci/" and "ref_prefix" not in omitted


@pytest.mark.parametrize(
    ("base", "needle"),
    [
        ("refs/heads/", "at least one namespace segment"),
        ("refs/heads/main/", "refs/heads/main"),
        ("refs/heads/main/x/", "refs/heads/main"),
        ("refs/heads/wt/", "refs/heads/wt"),
        ("refs/heads/wt/bead/", "refs/heads/wt"),
        ("refs/tags/x/", "must start with refs/heads/"),
        ("refs/heads/bh/validate", "must end with '/'"),
        ("refs/heads/a..b/", "valid ref name"),
        ("refs/heads/x.lock/", "valid ref name"),
        ("refs/heads//", "at least one namespace segment"),
        ("refs/heads/a//b/", "valid ref name"),
        ("refs/heads/a b/", "valid ref name"),
    ],
)
def test_a_ref_base_outside_the_hard_limits_is_refused_with_a_clear_message(base, needle):
    with pytest.raises(ValidationError, match=re.escape(needle)):
        RemoteValidationConfig(ref_base=base)
    assert config_contracts.ref_base_problem(base) is not None


def _hive(work: dict) -> dict:
    return {"provider": "github", "org": "o", "repo": "r", "prefix": "r", "work": work}


def _merged_problems(global_work: dict, hive_work: dict) -> list[str]:
    return list(routing_checks.check_scope(global_work, hive_work).problems)


_LANE_ON = {"enabled": True, "repository": "example/example", "keys": ["unit"]}


def test_a_hive_may_narrow_a_fleet_ref_base_with_its_own_ref_prefix():
    """bh-am7yv4 review outcome 1: fleet ``ref_base`` + a narrower hive ``ref_prefix`` loads
    (each layer alone) and the merged section is clean."""
    fleet = {"validation_remote": {**_LANE_ON, "ref_base": "refs/heads/alice/ci/"}}
    hive = {"validation_remote": {"ref_prefix": "refs/heads/alice/ci/x/"}}
    cfg = {"schema_version": config_contracts.SCHEMA_VERSION, "work": fleet}
    cfg["managed_repos"] = [_hive(hive)]
    assert [p for p in validate_config(cfg) if p["level"] == "error"] == []
    assert _merged_problems(fleet, hive) == []
    lane = advisory_lane.resolve_config(fleet["validation_remote"], hive["validation_remote"])
    assert (lane.ref_base, lane.ref_prefix) == ("refs/heads/alice/ci/", "refs/heads/alice/ci/x/")
    assert lane.problems() == []


def test_a_fleet_ref_base_clears_a_hive_integration_branch_named_like_the_default():
    """bh-am7yv4 review outcome 2: fleet ``ref_base: refs/heads/alice/ci/`` + a hive whose
    integration branch is ``bh`` and which turns the lane on is accepted: the default base
    (``refs/heads/bh/validate/``) that would overlap ``bh`` is not the effective one."""
    fleet = {"validation_remote": {"ref_base": "refs/heads/alice/ci/"}}
    hive = {"integration_branch": "bh", "validation_remote": dict(_LANE_ON)}
    cfg = {"schema_version": config_contracts.SCHEMA_VERSION, "work": fleet}
    cfg["managed_repos"] = [_hive(hive)]
    assert [p for p in validate_config(cfg) if p["level"] == "error"] == []
    assert _merged_problems(fleet, hive) == []
    lane = advisory_lane.resolve_config(fleet["validation_remote"], hive["validation_remote"])
    assert lane.problems(integration_branch="bh") == []
    # Without the fleet base, the same hive's lane is refused on the merged config.
    [problem] = _merged_problems({}, hive)
    assert "refs/heads/bh" in problem


def test_a_fleet_ref_base_overlapping_the_hive_integration_branch_is_refused_on_the_lane(
    tmp_path,
):
    """bh-am7yv4 review outcome 3: fleet ``ref_base: refs/heads/develop/ci/`` with the lane on
    and a hive whose integration branch is ``develop``: each layer loads, the merged check
    flags it, and the lane refuses to push (nothing is built)."""
    fleet = {"validation_remote": {**_LANE_ON, "ref_base": "refs/heads/develop/ci/"}}
    hive = {"integration_branch": "develop"}
    cfg = {"schema_version": config_contracts.SCHEMA_VERSION, "work": fleet}
    cfg["managed_repos"] = [_hive(hive)]
    assert [p for p in validate_config(cfg) if p["level"] == "error"] == []
    [problem] = _merged_problems(fleet, hive)
    assert "work.validation_remote.ref_base (refs/heads/develop/ci/)" in problem
    assert "refs/heads/develop" in problem
    routed = [p["message"] for p in validation_routing_problems(cfg)]
    assert any("refs/heads/develop" in message for message in routed), routed
    lane = advisory_lane.resolve_config(fleet["validation_remote"], {})
    built = []
    result = advisory_lane.kick_off(
        lane,
        bead="bh-x1",
        commit="c" * 40,
        tree="a" * 40,
        requester="dev/test",
        runs_dir=tmp_path / "runs",
        backend=lambda: built.append(1),
        integration_branch="develop",
    )
    assert built == [] and result.run is None
    [warning] = result.warnings
    assert "not started" in warning and "refs/heads/develop" in warning
    pruned = advisory_lane.prune_if_due(
        lane,
        runs_dir=tmp_path / "runs",
        backend=lambda: built.append(1),
        integration_branch="develop",
    )
    assert built == [] and pruned.lines == () and pruned.warnings == ()
    # The same section in a hive whose integration branch is main is fine.
    assert lane.problems() == []


def test_the_ref_base_hard_limits_agree_with_git_check_ref_format(tmp_path):
    """Every base the validator accepts is a valid git ref prefix; the rejected ``..`` and
    ``.lock`` shapes are ones git itself refuses."""

    def git_ok(ref: str) -> bool:
        done = subprocess.run(
            ["git", "check-ref-format", ref], cwd=tmp_path, capture_output=True, check=False
        )
        return done.returncode == 0

    for base in ("refs/heads/bh/validate/", "refs/heads/alice/ci/", "refs/heads/a.b_c-d/"):
        assert config_contracts.ref_base_problem(base) is None
        assert git_ok(base + "bh-x1-" + "b" * 12)
    for base in ("refs/heads/a..b/", "refs/heads/x.lock/"):
        assert config_contracts.ref_base_problem(base) is not None
        assert not git_ok(base + "bh-x1-" + "b" * 12)


def test_an_enabled_but_incomplete_effective_section_names_its_problems():
    partial = RemoteValidationConfig(enabled=True, shards={"stateful": 2})
    problems = partial.problems()
    assert any("repository" in p for p in problems)
    assert any("keys is empty" in p for p in problems)
    assert any("not in keys" in p for p in problems)
    assert RemoteValidationConfig(shards={"x": 2}).problems() == []  # off: nothing to refuse


def test_the_published_config_schema_carries_the_section():
    from beadhive.contract_release import RELEASE_VERSION

    schema_path = (
        ROOT / f"src/beadhive/schemas/contracts/v{RELEASE_VERSION}/artifacts/config-v1.schema.json"
    )
    text = schema_path.read_text()
    assert "RemoteValidationConfig" in text and "validation_remote" in text
    schema = json.loads(text)
    validator = Draft202012Validator(schema)
    doc = copy.deepcopy(_cfg({"max_parallel": 21}))
    assert not validator.is_valid(doc)
