"""The phase-2 workflow's plan check and key-attestation writer (bh-rvl3a7).

No network and no GitHub: git runs only in throwaway repos under ``tmp_path`` (hermetic config,
planted identity), shard verdicts are built by the runner's own builders, and the workflow
identity comes from planted ``GITHUB_*`` values.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from beadhive.bootstrap import remote_attestation_writer as writer
from beadhive.bootstrap import remote_validation as cli
from beadhive.modules.work.application.validator_digest import validator_digest
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain import remote_validation as contract
from beadhive.modules.work.domain.validator_digest import validator_paths

WORKFLOW_PATH = ".github/workflows/validate-dispatch.yml"
REPOSITORY = "example/example"
RUN_ID = 77
CORR = "0f6b6c1e-3c1d-4c43-9a43-1b1d0c7e5a10"
PASSING = (
    '<testsuites><testsuite name="s" tests="3">'
    '<testcase classname="t.a" name="one"/><testcase classname="t.a" name="two"/>'
    '<testcase classname="t.b" name="three"/></testsuite></testsuites>'
)
FAILING = (
    '<testsuite name="s" tests="2"><testcase classname="t.c" name="one"/>'
    '<testcase classname="t.c" name="two"><failure message="no"/></testcase></testsuite>'
)
SKIPPING = (
    '<testsuite name="s"><testcase classname="t.d" name="one"><skipped/></testcase></testsuite>'
)
SIGNER = {
    "environment": "github-hosted",
    "os": "Linux",
    "arch": "X64",
    "image": {"name": "ubuntu24", "version": "20261201.1", "digest": None},
    "runner_version": None,
    "label": None,
}
FENCED = {
    "state": "fenced",
    "mechanism": "sysctl",
    "checks": {"flag": True, "home_hidden": True, "git_readonly": True, "network_closed": True},
}


UNFENCED = frozenset({"architecture-contracts", "docs", "rust", "unit"})


@pytest.fixture
def git_env(monkeypatch):
    # Hermetic git: no system or user config (no signing, no hooks), planted identity and dates.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "planted")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "planted@example.invalid")
        monkeypatch.setenv(f"GIT_{who}_DATE", "2026-12-14T00:00:00+00:00")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str = "planted") -> str:
    for path, text in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _request(commit: str, tree: str, keys=(("docs", 1),), bead: str = "bh-x") -> dict:
    return {
        "schema": 1,
        "tree": tree,
        "commit": commit,
        "bead": bead,
        "requester": "dev/planted",
        "keys": [{"key": key, "shards": shards} for key, shards in keys],
        "max_parallel": 4,
    }


@pytest.fixture
def wrapped(tmp_path, git_env):
    """A repo with the validator path set planted, a candidate C and its wrapper W."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    files = {path: f"planted {path}\n" for path in validator_paths(WORKFLOW_PATH)}
    files[".github/actions/validate-setup/action.yml"] = "planted action\n"
    del files[".github/actions/validate-setup/"]
    validator = _commit(repo, files, "validator")
    candidate = _commit(repo, {"src/thing.py": "planted = 1\n"}, "candidate")
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    body = _request(candidate, tree, keys=(("docs", 1), ("stateful", 2)))
    wrapper = _commit(repo, {contract.REQUEST_PATH: json.dumps(body)}, "wrapper")
    return repo, validator, candidate, tree, wrapper, body


# ---- dispatch-plan ----------------------------------------------------------------------------


def _plan(repo, wrapper, candidate, **changes):
    inputs = {"wrapper": wrapper, "sha": candidate, "bead": "bh-x", "corr": CORR}
    inputs["backend"] = "gh-actions"
    inputs.update(changes)
    return writer.dispatch_plan(repo, **inputs)


def test_dispatch_plan_accepts_a_wrapper_of_the_candidate(wrapped):
    repo, _, candidate, tree, wrapper, body = wrapped
    request, planned = _plan(repo, wrapper, candidate)
    assert request == contract.parse_request(body)
    assert (planned["commit"], planned["tree"]) == (candidate, tree)
    split = writer.split_matrix(planned, UNFENCED)
    fenced = json.loads(split["fenced_matrix"])["include"]
    unfenced = json.loads(split["unfenced_matrix"])["include"]
    collects = json.loads(split["collect_matrix"])["include"]
    # The fenced shards run apart from the unfenced ones, each with its binding slot
    # (bh-m0ze1f); every entry is otherwise the contract's, unedited.
    assert [(entry["label"], entry["slot"]) for entry in fenced] == [
        ("stateful-1-of-2", 0),
        ("stateful-2-of-2", 1),
    ]
    assert [entry["label"] for entry in unfenced] == ["docs-1-of-1"]
    assert "slot" not in unfenced[0]
    include = planned["matrix"]["include"]
    assert [{k: v for k, v in e.items() if k != "slot"} for e in fenced] == include[:2]
    assert unfenced == include[2:3]
    # Each collect entry gains the slot of the partition job's binding output (bh-f0r49c).
    assert [(entry["label"], entry["slot"]) for entry in collects] == [("stateful-of-2", 0)]
    assert [{k: v for k, v in e.items() if k != "slot"} for e in collects] == include[3:]
    assert (split["has_fenced"], split["has_unfenced"], split["has_collect"]) == ("true",) * 3
    assert (split["fenced_max_parallel"], split["unfenced_max_parallel"]) == ("3", "1")


@pytest.mark.parametrize(
    "total,fenced,unfenced,expected",
    [
        (17, 21, 4, (15, 2)),
        (4, 2, 1, (3, 1)),
        (4, 3, 0, (4, 1)),  # alone, a job takes the whole budget
        (4, 0, 3, (1, 4)),
        (2, 5, 5, (1, 1)),
        (20, 1, 30, (1, 19)),
    ],
)
def test_the_two_shard_jobs_share_the_max_parallel_budget(total, fenced, unfenced, expected):
    split = writer.split_parallel(total, fenced, unfenced)
    assert split == expected
    if fenced and unfenced and total >= 2:
        assert sum(split) <= total


def test_a_plan_with_more_fenced_shards_than_binding_slots_is_refused():
    def planned(*extra: tuple[str, int]) -> dict:
        keys = (("stateful", 32), ("integration", 32), ("docs", 4), *extra)
        return contract.plan(contract.parse_request(_request("e" * 40, "f" * 40, keys=keys)))

    assert writer.BIND_SLOTS == 64
    fits = writer.split_matrix(planned(), UNFENCED)  # the unfenced docs shards take no slot
    slots = [entry["slot"] for entry in json.loads(fits["fenced_matrix"])["include"]]
    assert slots == list(range(writer.BIND_SLOTS))
    with pytest.raises(writer.DispatchPlanError, match="at most 64 can bind"):
        writer.split_matrix(planned(("lint", 1)), UNFENCED)


def test_a_plan_with_more_sharded_keys_than_collect_binding_slots_is_refused():
    """bh-f0r49c: the partition job declares one collect binding output per slot."""

    def split(sharded: int) -> dict[str, str]:
        keys = tuple((f"k{n}", 2) for n in range(sharded))
        request = contract.parse_request(_request("e" * 40, "f" * 40, keys=keys))
        # Unfenced keys take no verdict slot, so only the collect slots can run out.
        return writer.split_matrix(contract.plan(request), {key for key, _ in keys})

    assert writer.COLLECT_BIND_SLOTS == 32
    fits = json.loads(split(writer.COLLECT_BIND_SLOTS)["collect_matrix"])["include"]
    assert [entry["slot"] for entry in fits] == list(range(writer.COLLECT_BIND_SLOTS))
    with pytest.raises(writer.DispatchPlanError, match="at most 32 can bind their collect"):
        split(writer.COLLECT_BIND_SLOTS + 1)


@pytest.mark.parametrize(
    "field,value",
    [
        ("wrapper", "W"),
        ("sha", "abc"),
        ("bead", "-bad"),
        ("corr", "not-a-uuid"),
        ("corr", CORR.upper()),
        ("backend", "a b"),
    ],
)
def test_dispatch_plan_refuses_malformed_inputs_before_any_use(wrapped, field, value):
    repo, _, candidate, _, wrapper, _ = wrapped
    inputs = {"wrapper": wrapper, "sha": candidate, field: value}
    wrapper, candidate = inputs.pop("wrapper"), inputs.pop("sha")
    with pytest.raises(writer.DispatchPlanError, match=f"input {field} is malformed"):
        _plan(repo, wrapper, candidate, **inputs)


def test_dispatch_plan_refuses_inputs_that_disagree_with_the_request(wrapped):
    repo, validator, candidate, _, wrapper, _ = wrapped
    with pytest.raises(writer.DispatchPlanError, match="exactly one parent, the candidate"):
        _plan(repo, wrapper, validator)  # sha is not W's parent
    with pytest.raises(writer.DispatchPlanError, match="input bead bh-y disagrees"):
        _plan(repo, wrapper, candidate, bead="bh-y")
    with pytest.raises(writer.DispatchPlanError, match="not available"):
        _plan(repo, "0" * 40, candidate)


def test_dispatch_plan_refuses_a_wrapper_that_is_not_one(wrapped):
    repo, _, candidate, tree, wrapper, body = wrapped
    # W adds another file besides the request.
    _git(repo, "checkout", "-q", candidate)
    extra = _commit(repo, {contract.REQUEST_PATH: json.dumps(body), "x.txt": "planted\n"})
    with pytest.raises(writer.DispatchPlanError, match="differ from its parent"):
        _plan(repo, extra, candidate)
    # The request names another commit than W's parent.
    _git(repo, "checkout", "-q", candidate)
    other = _commit(repo, {contract.REQUEST_PATH: json.dumps({**body, "commit": "1" * 40})})
    with pytest.raises(writer.DispatchPlanError, match="disagrees with the request's commit"):
        _plan(repo, other, candidate)
    # The request's tree is not the candidate's.
    _git(repo, "checkout", "-q", candidate)
    wrong = _commit(repo, {contract.REQUEST_PATH: json.dumps({**body, "tree": "2" * 40})})
    with pytest.raises(writer.DispatchPlanError, match="not the tree of the candidate"):
        _plan(repo, wrong, candidate)
    # An invalid request file.
    _git(repo, "checkout", "-q", candidate)
    broken = _commit(repo, {contract.REQUEST_PATH: "{"})
    with pytest.raises(writer.DispatchPlanError, match="request file is invalid"):
        _plan(repo, broken, candidate)


def test_dispatch_plan_cli_prints_every_job_output(wrapped, capsys):
    repo, _, candidate, tree, wrapper, body = wrapped
    argv = ["dispatch-plan", "--repo", str(repo), "--wrapper", wrapper, "--sha", candidate]
    argv += ["--bead", "bh-x", "--corr", CORR, "--backend", "gh-fast"]
    argv += ["--not-applicable-keys", "architecture-contracts docs rust unit", "--github-output"]
    assert writer.main(argv) == 0
    lines = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert set(lines) == {
        "matrix",
        "max_parallel",
        "tree",
        "commit",
        "bead",
        "fenced_matrix",
        "unfenced_matrix",
        "has_fenced",
        "has_unfenced",
        "fenced_max_parallel",
        "unfenced_max_parallel",
        "collect_matrix",
        "has_collect",
        "leg_matrix",
        "has_legs",
        "leg_max_parallel",
        "legs_matrix",
        "request",
        "wrapper",
        "corr",
        "backend",
    }
    unfenced = json.loads(lines["unfenced_matrix"])["include"]
    assert [entry["key"] for entry in unfenced] == ["docs"]
    assert (lines["commit"], lines["tree"], lines["wrapper"]) == (candidate, tree, wrapper)
    assert (lines["corr"], lines["backend"]) == (CORR, "gh-fast")
    assert contract.parse_request(json.loads(lines["request"])) == contract.parse_request(body)
    assert writer.main([*argv[:-7], "--corr", "x", "--backend", "gh"]) == 2
    assert "corr is malformed" in capsys.readouterr().err


# ---- a leg-split key's legs (bh-b0sb1d) --------------------------------------------------------


def _leg_plan(keys, legs="rust:5", unfenced=UNFENCED):
    request = contract.parse_request(_request("e" * 40, "f" * 40, keys=keys))
    return writer.split_matrix(contract.plan(request), unfenced, writer.parse_leg_keys(legs))


def test_a_leg_key_leaves_the_shard_jobs_for_its_legs_and_one_combine_entry():
    split = _leg_plan((("stateful", 2), ("rust", 1), ("docs", 1)))
    unfenced = json.loads(split["unfenced_matrix"])["include"]
    assert [entry["key"] for entry in unfenced] == ["docs"]
    fenced = json.loads(split["fenced_matrix"])["include"]
    assert {entry["key"] for entry in fenced} == {"stateful"}
    legs = json.loads(split["leg_matrix"])["include"]
    assert legs == [
        {
            "key": "rust",
            "leg": leg,
            "legs": 5,
            "label": f"rust-leg-{leg}-of-5",
            "leg_artifact": f"leg-rust-leg-{leg}-of-5",
        }
        for leg in range(1, 6)
    ]
    (combine,) = json.loads(split["legs_matrix"])["include"]
    # The combine entry IS the key's planned shard: the same verdict and JUnit artifact names.
    shard = next(
        entry
        for entry in contract.plan(
            contract.parse_request(_request("e" * 40, "f" * 40, keys=(("rust", 1),)))
        )["matrix"]["include"]
    )
    assert combine == shard | {"legs": 5}
    assert combine["verdict_artifact"] == "verdict-rust-1-of-1"
    assert (split["has_legs"], split["leg_max_parallel"]) == ("true", "5")


def test_a_request_without_a_leg_key_plans_no_legs():
    split = _leg_plan((("docs", 1),))
    assert split["has_legs"] == "false" and json.loads(split["leg_matrix"]) == {"include": []}
    assert json.loads(split["legs_matrix"]) == {"include": []}
    assert writer.split_matrix(contract.plan(REQUEST), UNFENCED)["has_legs"] == "false"


def test_a_sharded_or_fenced_leg_key_is_refused():
    with pytest.raises(writer.DispatchPlanError, match="never sharded by tests"):
        _leg_plan((("rust", 2),))
    with pytest.raises(writer.DispatchPlanError, match="not-applicable list"):
        _leg_plan((("stateful", 1),), legs="stateful:2")


@pytest.mark.parametrize(
    "text", ["rust", "rust:1", "rust:17", "rust:x", "rust:5 rust:4", "-x:2", "rust:05"]
)
def test_a_malformed_leg_list_is_refused(text):
    with pytest.raises(writer.DispatchPlanError):
        writer.parse_leg_keys(text)


def test_the_leg_list_parses_comma_or_space_separated():
    assert writer.parse_leg_keys("rust:5, docs:2") == {"rust": 5, "docs": 2}
    assert writer.parse_leg_keys("") == {}


def test_dispatch_plan_cli_plans_the_legs_of_the_validators_leg_keys(tmp_path, git_env, capsys):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    candidate = _commit(repo, {"src/thing.py": "planted = 1\n"}, "candidate")
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    body = _request(candidate, tree, keys=(("rust", 1), ("docs", 1)))
    wrapper = _commit(repo, {contract.REQUEST_PATH: json.dumps(body)}, "wrapper")
    argv = ["dispatch-plan", "--repo", str(repo), "--wrapper", wrapper, "--sha", candidate]
    argv += ["--bead", "bh-x", "--corr", CORR, "--backend", "gh-fast"]
    argv += ["--not-applicable-keys", "architecture-contracts docs rust unit", "--github-output"]
    assert writer.main([*argv, "--leg-keys", "rust:5"]) == 0
    lines = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert len(json.loads(lines["leg_matrix"])["include"]) == 5
    assert [e["key"] for e in json.loads(lines["unfenced_matrix"])["include"]] == ["docs"]
    assert writer.main([*argv, "--leg-keys", "rust:1"]) == 2
    assert "legs 2.." in capsys.readouterr().err


# ---- the workflow identity --------------------------------------------------------------------


def _workflow_env(sha: str = "a" * 40, **changes) -> dict[str, str]:
    env = {
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_REPOSITORY_ID": "1297186619",
        "GITHUB_WORKFLOW_REF": f"{REPOSITORY}/{WORKFLOW_PATH}@refs/heads/main",
        "GITHUB_WORKFLOW_SHA": sha,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_RUN_ID": str(RUN_ID),
        "GITHUB_RUN_ATTEMPT": "1",
    }
    env.update(changes)
    return env


def test_the_workflow_identity_is_read_first_hand_from_the_runner():
    assert writer.workflow_from_env(_workflow_env()) == {
        "repository": REPOSITORY,
        "repository_id": 1297186619,
        "path": WORKFLOW_PATH,
        "ref": "refs/heads/main",
        "sha": "a" * 40,
        "event": "workflow_dispatch",
        "run_id": RUN_ID,
        "run_attempt": 1,
        "run_url": contract.run_url(REPOSITORY, RUN_ID),
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"GITHUB_WORKFLOW_SHA": ""},
        {"GITHUB_WORKFLOW_SHA": "main"},
        {"GITHUB_RUN_ID": "0"},
        {"GITHUB_REPOSITORY_ID": "x"},
        {"GITHUB_WORKFLOW_REF": f"other/repo/{WORKFLOW_PATH}@refs/heads/main"},
        {"GITHUB_WORKFLOW_REF": f"{REPOSITORY}/{WORKFLOW_PATH}"},
        {"GITHUB_REPOSITORY": "no-slash"},
    ],
)
def test_the_workflow_identity_is_never_guessed(changes):
    with pytest.raises(ValueError):
        writer.workflow_from_env(_workflow_env(**changes))


# ---- the key attestation ----------------------------------------------------------------------


def _shard(
    tmp_path: Path,
    request: contract.RemoteRequest,
    key: str,
    index: int,
    count: int,
    *,
    report: str | None = PASSING,
    exit_code: int | None = 0,
    proof: dict | None = FENCED,
    backend: str = "gh-fast",
    tree: str | None = None,
    run_id: int = RUN_ID,
    cmd: str | None = None,
) -> tuple[bytes, dict[str, Path]]:
    """One shard's v2 verdict bytes and reports, built by the runner's own builders."""
    folder = tmp_path / f"junit-{key}-{index}-of-{count}"
    folder.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    if report is not None:
        (folder / "pytest-1.xml").write_text(report)
        paths = [folder / "pytest-1.xml"]
    shard = contract.ArtifactName("verdict", key, index, count)
    verdict = cli.build_verdict(
        request,
        shard,
        tree=tree or request.tree,
        sha=request.commit,
        backend="gh-actions",
        run_url=contract.run_url(REPOSITORY, run_id),
        run_attempt=1,
        wall_seconds=float(index),
        exit_code=exit_code,
        junit_paths=paths,
        junit_expected=report is not None,
    )
    document = cli.build_verdict_v2(
        verdict,
        producer_backend=backend,
        producer_type="gh-actions",
        cmd=cmd or f"just attest-{key}",
        fence=cli.fence_from_proof(proof),
        runner=SIGNER,
        junit_paths=paths,
    )
    return signed.verdict_v2_text(document).encode(), {path.name: path for path in paths}


def _collect(request, key, count, selected, **changes) -> dict:
    document = contract.collect_document(
        request,
        contract.ArtifactName("collect", key, 0, count),
        tree=request.tree,
        sha=request.commit,
        backend="gh-actions",
        run_url=contract.run_url(REPOSITORY, RUN_ID),
        selected=selected,
    )
    document.update(changes)
    return document


def _attest(tmp_path, request, item, shards, collect=None, **changes) -> dict:
    files = {index: data for index, (data, _) in shards.items()}
    reports = {index: found for index, (_, found) in shards.items()}
    for index in range(1, item.shards + 1):
        files.setdefault(index, None)
    arguments = {
        "candidate": {"commit": request.commit, "tree": request.tree},
        "corr": CORR,
        "backend": "gh-fast",
        "wrapper": "c" * 40,
        "shard_files": files,
        "shard_reports": reports,
        "collect": collect,
        "workflow": writer.workflow_from_env(_workflow_env()),
        "validator": {"digest": "d" * 64, "paths": [WORKFLOW_PATH]},
        "signer": SIGNER,
        "created_at": "2026-12-14T00:00:00Z",
        "merged_junit": tmp_path / f"junit-{item.key}.xml",
    }
    arguments.update(changes)
    return writer.build_key_attestation(request, item, **arguments)


REQUEST = contract.parse_request(
    _request("e" * 40, "f" * 40, keys=(("docs", 1), ("stateful", 2), ("unit", 1)))
)
DOCS, STATEFUL, UNIT = REQUEST.keys


def test_a_green_unsharded_key_attests_pass_with_first_hand_fields(tmp_path):
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: _shard(tmp_path, REQUEST, "unit", 1, 1)})
    assert attestation["outcome"] == "pass" and attestation["exit_code"] == 0
    assert attestation["problems"] == []
    assert attestation["producer"] == {"backend": "gh-fast", "type": "gh-actions"}
    assert attestation["cmd"] == "just attest-unit"
    assert attestation["cmd_hash"] == signed.command_hash("just attest-unit")
    assert attestation["request"] == {"bead": "bh-x", "corr": CORR, "wrapper": "c" * 40}
    assert attestation["workflow"]["run_url"] == contract.run_url(REPOSITORY, RUN_ID)
    merged = tmp_path / "junit-unit.xml"
    assert attestation["junit"] == {
        "expected": True,
        "sha256": hashlib.sha256(merged.read_bytes()).hexdigest(),
        "tests": 3,
        "passed": 3,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
    }
    assert attestation["shards"]["reconciled"] and attestation["shards"]["disjoint"]
    data = _shard(tmp_path / "again", REQUEST, "unit", 1, 1)[0]
    assert attestation["shards"]["verdict_sha256"] == [hashlib.sha256(data).hexdigest()]
    assert attestation["fence"] == {
        "state": "fenced",
        "mechanisms": ["sysctl"],
        "shards": [{"index": 1, "state": "fenced", "mechanism": "sysctl"}],
    }
    assert attestation["cache"] == {
        "signer": "none",
        "shards": [{"index": 1, "mode": "none", "manifests": []}],
    }
    signed.parse_remote_attestation(attestation)


def test_a_key_with_no_junit_needs_no_report(tmp_path):
    shard = _shard(tmp_path, REQUEST, "docs", 1, 1, report=None, proof=None)
    attestation = _attest(tmp_path, REQUEST, DOCS, {1: shard})
    assert attestation["outcome"] == "pass"
    assert attestation["junit"]["expected"] is False and attestation["junit"]["sha256"] is None
    assert attestation["fence"]["state"] == "unfenced"  # no proof: unfenced, fail closed
    assert not (tmp_path / "junit-docs.xml").exists()


def test_a_sharded_key_reconciles_against_its_collect_document(tmp_path):
    shards = {i: _shard(tmp_path, REQUEST, "stateful", i, 2) for i in (1, 2)}
    attestation = _attest(tmp_path, REQUEST, STATEFUL, shards, _collect(REQUEST, "stateful", 2, 6))
    assert attestation["outcome"] == "pass"
    assert attestation["shards"] == {
        "count": 2,
        "reconciled": True,
        "disjoint": True,
        "collected_selected": 6,
        "verdict_sha256": [hashlib.sha256(shards[i][0]).hexdigest() for i in (1, 2)],
    }
    assert attestation["junit"]["tests"] == 6
    merged = (tmp_path / "junit-stateful.xml").read_text()
    assert merged.count("<testsuite ") == 2


@pytest.mark.parametrize(
    "collect,problem",
    [
        (None, "no collect document"),
        ("count", "ran 6 tests but the key collected 7"),
        ("error", "collect job reported error"),
        ("run", "names another run"),
    ],
)
def test_a_sharded_key_that_does_not_reconcile_is_an_error(tmp_path, collect, problem):
    shards = {i: _shard(tmp_path, REQUEST, "stateful", i, 2) for i in (1, 2)}
    document = {
        None: None,
        "count": _collect(REQUEST, "stateful", 2, 7),
        "error": _collect(REQUEST, "stateful", 2, None),
        "run": _collect(REQUEST, "stateful", 2, 6, run_url=contract.run_url(REPOSITORY, 1)),
    }[collect]
    attestation = _attest(tmp_path, REQUEST, STATEFUL, shards, document)
    assert attestation["outcome"] == "error" and attestation["exit_code"] is None
    assert not attestation["shards"]["reconciled"]
    assert any(problem in item for item in attestation["problems"]), attestation["problems"]


def test_a_missing_shard_is_an_error_and_the_fence_is_mixed(tmp_path):
    shards = {1: _shard(tmp_path, REQUEST, "stateful", 1, 2)}
    attestation = _attest(tmp_path, REQUEST, STATEFUL, shards, _collect(REQUEST, "stateful", 2, 6))
    assert attestation["outcome"] == "error"
    assert "stateful-2-of-2: no remote-verdict-v2" in attestation["problems"][0]
    assert attestation["fence"]["state"] == "mixed"  # a missing shard counts as unfenced


@pytest.mark.parametrize(
    "changes,problem",
    [
        ({"tree": "9" * 40}, "does not name the candidate"),
        ({"run_id": 5}, "names another run"),
        ({"backend": "gh-other"}, "names another producer"),
        ({"cmd": "just attest-unit --planted"}, "cmd_hash is not the validator's"),
    ],
)
def test_a_foreign_shard_is_refused_and_never_passes(tmp_path, changes, problem):
    shard = _shard(tmp_path, REQUEST, "unit", 1, 1, **changes)
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: shard})
    assert attestation["outcome"] == "error"
    assert any(problem in item for item in attestation["problems"]), attestation["problems"]
    assert attestation["shards"]["verdict_sha256"] == []


def test_a_report_that_does_not_match_its_digest_is_refused(tmp_path):
    data, reports = _shard(tmp_path, REQUEST, "unit", 1, 1)
    reports["pytest-1.xml"].write_text(PASSING.replace("three", "four"))
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: (data, reports)})
    assert attestation["outcome"] == "error"
    assert "does not match its digest" in attestation["problems"][0]
    missing = _attest(tmp_path, REQUEST, UNIT, {1: (data, {})})
    assert "pytest-1.xml is missing" in missing["problems"][0]


def test_a_malformed_shard_verdict_is_an_error(tmp_path):
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: (b'{"schema": 2}', {})})
    assert attestation["outcome"] == "error"
    assert attestation["problems"][0].startswith("unit-1-of-1: invalid remote-verdict-v2")


def test_a_genuine_failure_keeps_fail_and_its_exit_code(tmp_path):
    shards = {
        1: _shard(tmp_path, REQUEST, "stateful", 1, 2),
        2: _shard(tmp_path, REQUEST, "stateful", 2, 2, report=FAILING, exit_code=1),
    }
    attestation = _attest(tmp_path, REQUEST, STATEFUL, shards, _collect(REQUEST, "stateful", 2, 5))
    assert attestation["outcome"] == "fail" and attestation["exit_code"] == 1
    assert attestation["junit"]["failed"] == 1


def test_a_key_whose_tests_all_skipped_is_vacuous_not_pass(tmp_path):
    shard = _shard(tmp_path, REQUEST, "unit", 1, 1, report=SKIPPING)
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: shard})
    assert attestation["outcome"] == "vacuous"
    assert attestation["problems"]


def test_an_error_shard_is_an_error(tmp_path):
    shard = _shard(tmp_path, REQUEST, "unit", 1, 1, report=None, exit_code=None)
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: shard})
    assert attestation["outcome"] == "error"


def test_merge_junit_refuses_a_doctype(tmp_path):
    report = tmp_path / "pytest-1.xml"
    report.write_text('<!DOCTYPE x [<!ENTITY a "b">]><testsuite/>')
    with pytest.raises(ValueError, match="DOCTYPE|entity"):
        writer.merge_junit([report])


# ---- the attestation CLI, end to end ----------------------------------------------------------


def test_the_attestation_cli_writes_one_signed_subject_per_key(
    wrapped, tmp_path, monkeypatch, capsys
):
    repo, validator_commit, candidate, tree, wrapper, body = wrapped
    for name, value in _workflow_env(sha=validator_commit).items():
        monkeypatch.setenv(name, value)
    for name, value in {
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "ImageOS": "ubuntu24",
        "ImageVersion": "20261201.1",
    }.items():
        monkeypatch.setenv(name, value)
    request = contract.parse_request(body)
    artifacts, bound = tmp_path / "artifacts", tmp_path / "bound"
    plan = [("docs", 1, 1, None), ("stateful", 1, 2, PASSING), ("stateful", 2, 2, PASSING)]
    for key, index, count, report in plan:
        data, _ = _shard(artifacts, request, key, index, count, report=report)
        name = contract.ArtifactName("verdict", key, index, count)
        # Downloaded by name, and -- for a fenced key -- by the id its own job bound.
        for folder in (artifacts, bound) if key == "stateful" else (artifacts,):
            (folder / name.name).mkdir(parents=True)
            (folder / name.name / f"verdict-v2-{name.label}.json").write_bytes(data)
    # The collect document is read only as the partition job bound it (bh-f0r49c).
    collect = contract.ArtifactName("collect", "stateful", 0, 2)
    (bound / collect.name).mkdir()
    (bound / collect.name / collect.collect_file).write_text(
        json.dumps(_collect(request, "stateful", 2, 6))
    )
    (tmp_path / "request.json").write_text(json.dumps(body))
    out = tmp_path / "attestation"
    argv = ["attestation", "--request", str(tmp_path / "request.json"), "--repo", str(repo)]
    argv += ["--artifacts", str(artifacts), "--commit", candidate, "--wrapper", wrapper]
    argv += ["--corr", CORR, "--backend", "gh-fast", "--out", str(out)]
    argv += ["--not-applicable-keys", "architecture-contracts docs rust unit"]
    argv += ["--bound", str(bound)]
    assert writer.main(argv) == 0, capsys.readouterr().err
    expected = validator_digest(validator_commit, workflow=WORKFLOW_PATH, repo=repo)
    fences = {"docs": "not-applicable", "stateful": "fenced"}  # the validator's cap (bh-08gx1e)
    for key in ("docs", "stateful"):
        attestation = signed.parse_remote_attestation(
            json.loads((out / f"attestation-{key}.json").read_text())
        )
        assert attestation["outcome"] == "pass", attestation["problems"]
        assert attestation["fence"]["state"] == fences[key]
        assert attestation["candidate"] == {"commit": candidate, "tree": tree}
        assert attestation["validator"] == expected.to_json()
        assert attestation["workflow"]["sha"] == validator_commit
        assert attestation["request"]["wrapper"] == wrapper
    assert (out / "junit-stateful.xml").is_file()
    assert f"validator digest {expected.digest}" in capsys.readouterr().out
    # The candidate is resolved first-hand: a commit the repo does not hold is refused.
    assert writer.main([*argv[:8], "1" * 40, *argv[9:]]) == 2
    assert "not available" in capsys.readouterr().err


@pytest.mark.parametrize(
    "proof,state",
    [
        (FENCED, "fenced"),
        (None, "unfenced"),  # a missing proof is unfenced
        ({**FENCED, "state": "unfenced"}, "unfenced"),  # the port's own state is honoured
        ({**FENCED, "state": "mixed"}, "unfenced"),
        ({k: v for k, v in FENCED.items() if k != "state"}, "unfenced"),
        # Only the validator's list makes a key not-applicable, never a proof (bh-08gx1e).
        ({**FENCED, "state": "not-applicable"}, "unfenced"),
    ],
)
def test_the_shard_fence_follows_the_proof_state(proof, state):
    assert cli.fence_from_proof(proof)["state"] == state
    assert cli.fence_from_proof(proof, not_applicable=True)["state"] == "not-applicable"


def _forged_shard(tmp_path, request, key, index, count, fence: dict) -> tuple[bytes, dict]:
    """A shard whose v2 verdict carries *fence* verbatim: what a candidate that controls its own
    job could upload (bh-qpxui E10 row 2)."""
    data, reports = _shard(tmp_path, request, key, index, count)
    document = json.loads(data)
    document["fence"] = fence
    return signed.verdict_v2_text(signed.parse_remote_verdict_v2(document)).encode(), reports


def test_a_fenced_claim_for_a_key_the_validator_runs_unfenced_is_capped(tmp_path):
    """bh-08gx1e: the docs key runs on the bare runner, so its job could claim anything."""
    shards = {1: _forged_shard(tmp_path, REQUEST, "docs", 1, 1, cli.fence_from_proof(FENCED))}
    capped = _attest(tmp_path, REQUEST, DOCS, shards, fence_not_applicable=True)
    assert capped["fence"] == {
        "state": "not-applicable",
        "mechanisms": [],
        "shards": [{"index": 1, "state": "not-applicable", "mechanism": None}],
    }
    # The same shard for a key the validator fences keeps its proven state.
    kept = _attest(tmp_path, REQUEST, DOCS, shards)
    assert kept["fence"]["state"] == "fenced"


def test_a_not_applicable_claim_for_a_key_the_validator_fences_is_unfenced(tmp_path):
    forged = cli.fence_from_proof(None, not_applicable=True)
    shards = {
        1: _forged_shard(tmp_path, REQUEST, "stateful", 1, 2, forged),
        2: _forged_shard(tmp_path, REQUEST, "stateful", 2, 2, forged),
    }
    attestation = _attest(tmp_path, REQUEST, STATEFUL, shards, _collect(REQUEST, "stateful", 2, 6))
    assert attestation["fence"]["state"] == "unfenced"
    assert {s["state"] for s in attestation["fence"]["shards"]} == {"unfenced"}


def test_a_planted_unfenced_shard_makes_the_aggregate_mixed(tmp_path):
    shards = {
        1: _shard(tmp_path, REQUEST, "stateful", 1, 2),
        2: _shard(tmp_path, REQUEST, "stateful", 2, 2, proof=None),
    }
    attestation = _attest(tmp_path, REQUEST, STATEFUL, shards, _collect(REQUEST, "stateful", 2, 6))
    assert attestation["fence"]["state"] == "mixed"
    assert [s["state"] for s in attestation["fence"]["shards"]] == ["fenced", "unfenced"]


@pytest.mark.parametrize("sharded", [False, True])
def test_a_missing_artifact_after_a_failed_upload_is_infra_never_fail_or_pass(tmp_path, sharded):
    """An upload that failed after bounded retries leaves no verdict and no collect document
    (bh-rlgnua.4).  The signer records an error (infra/unknown): never a red key, and never a
    pass the candidate could reach by making the upload fail."""
    if sharded:
        attestation = _attest(tmp_path, REQUEST, STATEFUL, {1: (None, {}), 2: (None, {})}, None)
    else:
        attestation = _attest(tmp_path, REQUEST, UNIT, {1: (None, {})}, None)
    assert attestation["outcome"] == "error"
    assert attestation["exit_code"] is None
    assert attestation["outcome"] not in {"fail", "pass", "vacuous"}
    assert any("artifact is missing" in item for item in attestation["problems"])


# ---- each fenced verdict artifact is bound to its job (bh-m0ze1f) -----------------------------


def _verdict_dir(root: Path, name: contract.ArtifactName, data: bytes) -> None:
    (root / name.name).mkdir(parents=True, exist_ok=True)
    (root / name.name / f"verdict-v2-{name.label}.json").write_bytes(data)


@pytest.mark.parametrize(
    "held,own,expected",
    [
        ("real", "real", (b"real", None)),  # bound, and still what holds the name
        (None, None, (None, None)),  # no artifact at all: missing, as before
        ("forged", None, (None, "not uploaded by its fenced job")),  # unbound squat
        ("forged", "real", (None, "not the one its fenced job uploaded")),  # replaced later
        (None, "real", (None, "not the one its fenced job uploaded")),  # name deleted
    ],
)
def test_a_fenced_verdict_counts_only_as_its_jobs_bound_artifact(tmp_path, held, own, expected):
    name = contract.ArtifactName("verdict", "stateful", 1, 2)
    artifacts, bound = tmp_path / "artifacts", tmp_path / "bound"
    if held is not None:
        _verdict_dir(artifacts, name, held.encode())
    if own is not None:
        _verdict_dir(bound, name, own.encode())
    data, problem = writer.bound_verdict(bound, artifacts, name)
    assert data == expected[0]
    if expected[1] is None:
        assert problem is None
    else:
        assert expected[1] in problem and "refused" in problem


def test_a_refused_shard_is_a_problem_and_never_a_pass(tmp_path):
    shards = {1: _shard(tmp_path, REQUEST, "stateful", 1, 2), 2: (None, {})}
    attestation = _attest(
        tmp_path,
        REQUEST,
        STATEFUL,
        shards,
        _collect(REQUEST, "stateful", 2, 6),
        refused={2: "verdict-stateful-2-of-2 was not uploaded by its fenced job"},
    )
    assert attestation["outcome"] == "error"
    assert (
        "stateful-2-of-2: verdict-stateful-2-of-2 was not uploaded by its fenced job"
        in (attestation["problems"])
    )
    assert [shard["index"] for shard in attestation["fence"]["shards"]] == [1]


FENCED_MATRIX = {
    "include": [
        {"label": "stateful-1-of-2", "slot": 0},
        {"label": "stateful-2-of-2", "slot": 1},
        {"label": "integration-1-of-1", "slot": 2},
    ]
}


@pytest.mark.parametrize(
    "outputs,ids",
    [
        ({"verdict_id_00": "11", "verdict_id_01": "12", "verdict_id_02": "13"}, [11, 12, 13]),
        ({"verdict_id_02": "13", "verdict_id_00": "11"}, [11, 13]),  # slot 1 never uploaded
        ({"verdict_id_00": "11", "verdict_id_01": "", "verdict_id_02": "x1"}, [11]),
        ({"verdict_id_00": "11", "verdict_id_01": "11", "verdict_id_02": "13"}, [13]),  # shared
        ({"verdict_id_03": "14", "other": "15", "verdict_id_00": "011"}, []),  # not planned
        ({}, []),
    ],
)
def test_bound_ids_take_one_well_formed_id_per_planned_slot(outputs, ids):
    assert writer.bound_ids(FENCED_MATRIX, outputs) == ids


def test_the_bound_ids_cli_prints_the_download_list(capsys):
    outputs = json.dumps({"verdict_id_01": "12", "verdict_id_00": "11"})
    argv = ["bound-ids", "--matrix", json.dumps(FENCED_MATRIX), "--outputs", outputs]
    assert writer.main(argv) == 0
    captured = capsys.readouterr()
    assert captured.out == "ids=11,12\n"
    assert "1 of 3 fenced verdicts are not bound" in captured.err
    assert writer.main(["bound-ids", "--matrix", "{}", "--outputs", "[]"]) == 2


def _bind(
    tmp_path,
    *,
    artifact_id: str,
    first: str = "success",
    slot: str = "7",
    name: str = "verdict-stateful-2-of-4",
) -> str:
    output = tmp_path / "github-output"
    argv = ["bind", "--slot", slot, "--name", name]
    argv += ["--artifact-id", artifact_id, "--first-attempt", first]
    argv += ["--github-output", str(output)]
    code = writer.main(argv)
    return f"{code}|{output.read_text() if output.exists() else ''}"


def test_bind_publishes_the_uploads_id_under_the_shards_slot(tmp_path, capsys):
    assert _bind(tmp_path, artifact_id="4242") == "0|verdict_id_07=4242\n"
    assert "::warning" not in capsys.readouterr().out


def test_bind_warns_when_the_upload_was_retried_over_the_name(tmp_path, capsys):
    assert _bind(tmp_path, artifact_id="4242", first="failure") == "0|verdict_id_07=4242\n"
    out = capsys.readouterr().out
    assert out.startswith("::warning title=verdict upload retried::verdict-stateful-2-of-4")
    assert "squatted" in out and "4242" in out


def test_bind_binds_nothing_when_the_upload_failed(tmp_path, capsys):
    assert _bind(tmp_path, artifact_id="", first="failure") == "0|"
    assert "nothing is bound" in capsys.readouterr().out


@pytest.mark.parametrize(
    "changes",
    [
        {"artifact_id": "12; echo x"},
        {"artifact_id": "4242", "slot": "64"},
        {"artifact_id": "4242", "slot": "32", "name": "collect-stateful-of-4"},
        {"artifact_id": "4242", "name": "junit-stateful-2-of-4"},  # never bound
    ],
)
def test_bind_refuses_a_malformed_id_or_slot(tmp_path, changes):
    assert _bind(tmp_path, **changes) == "2|"


# ---- each collect document is bound to its partition job (bh-f0r49c) ----------------------------


def test_bind_publishes_a_collect_documents_id_under_the_partition_slot(tmp_path, capsys):
    bound = _bind(tmp_path, artifact_id="5151", slot="3", name="collect-stateful-of-4")
    assert bound == "0|collect_id_03=5151\n"
    assert "::warning" not in capsys.readouterr().out


def test_bind_warns_when_the_collect_upload_was_retried_over_a_squat(tmp_path, capsys):
    name = "collect-stateful-of-4"
    bound = _bind(tmp_path, artifact_id="5151", first="failure", slot="0", name=name)
    assert bound == "0|collect_id_00=5151\n"
    out = capsys.readouterr().out
    assert out.startswith(f"::warning title=collect upload retried::{name}")
    assert "squatted" in out and "5151" in out


COLLECT_MATRIX = {
    "include": [{"label": "stateful-of-2", "slot": 0}, {"label": "integration-of-4", "slot": 1}]
}


@pytest.mark.parametrize(
    "outputs,ids",
    [
        ({"collect_id_00": "21", "collect_id_01": "22"}, [21, 22]),
        ({"collect_id_01": "22"}, [22]),  # the stateful partition upload failed: unbound
        ({"collect_id_00": "21", "collect_id_01": "21"}, []),  # shared
        ({"verdict_id_00": "21", "collect_id_02": "23"}, []),  # another kind, an unplanned slot
    ],
)
def test_collect_bound_ids_take_one_id_per_planned_partition_slot(outputs, ids):
    assert writer.bound_ids(COLLECT_MATRIX, outputs, "collect") == ids


def test_the_bound_ids_cli_adds_the_partition_jobs_collect_ids(capsys):
    verdicts = json.dumps({"verdict_id_00": "11", "verdict_id_01": "12", "verdict_id_02": "13"})
    collects = json.dumps({"collect_id_00": "21", "collect_id_01": "13"})
    argv = ["bound-ids", "--matrix", json.dumps(FENCED_MATRIX), "--outputs", verdicts]
    argv += ["--collect-matrix", json.dumps(COLLECT_MATRIX), "--collect-outputs", collects]
    assert writer.main(argv) == 0
    captured = capsys.readouterr()
    # An id a verdict slot and a collect slot both claim binds neither.
    assert captured.out == "ids=11,12,21\n"
    assert "1 of 3 fenced verdicts are not bound" in captured.err
    assert "1 of 2 collect documents are not bound" in captured.err
    assert writer.main([*argv[:-1], "[]"]) == 2


def test_a_collect_document_is_read_only_as_its_partition_job_bound_it(tmp_path):
    """A squat under the ``collect-*`` name that no partition job bound is never read."""
    name = contract.ArtifactName("collect", "stateful", 0, 2)
    artifacts, bound = tmp_path / "artifacts", tmp_path / "bound"
    (artifacts / name.name).mkdir(parents=True)
    forged = _collect(REQUEST, "stateful", 2, 6)
    (artifacts / name.name / name.collect_file).write_text(json.dumps(forged))
    assert writer.bound_collect(bound, name) is None
    (bound / name.name).mkdir(parents=True)
    real = _collect(REQUEST, "stateful", 2, None)
    (bound / name.name / name.collect_file).write_text(json.dumps(real))
    assert writer.bound_collect(bound, name) == real
    with pytest.raises(ValueError, match="not a collect artifact"):
        writer.bound_collect(bound, contract.ArtifactName("verdict", "stateful", 1, 2))


def test_an_unbound_collect_document_is_refused_never_a_pass(tmp_path):
    shards = {i: _shard(tmp_path, REQUEST, "stateful", i, 2) for i in (1, 2)}
    attestation = _attest(tmp_path, REQUEST, STATEFUL, shards, None)
    assert attestation["outcome"] == "error"
    assert attestation["shards"]["reconciled"] is False
    assert any(
        "no collect document bound to its partition job" in problem and "refused" in problem
        for problem in attestation["problems"]
    )


# ---- a failing shard whose JUnit upload is lost stays a failure (bh-n9iils) --------------------


def test_a_failing_shard_whose_junit_is_lost_stays_fail_with_its_exit_code(tmp_path):
    data, _ = _shard(tmp_path, REQUEST, "unit", 1, 1, report=FAILING, exit_code=3)
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: (data, {})})
    assert attestation["outcome"] == "fail" and attestation["exit_code"] == 3
    assert any("pytest-1.xml is missing" in item for item in attestation["problems"])


def test_infra_loss_on_a_passing_shard_is_error_never_pass(tmp_path):
    data, _ = _shard(tmp_path, REQUEST, "unit", 1, 1)
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: (data, {})})
    assert attestation["outcome"] == "error" and attestation["exit_code"] is None


def test_a_failing_shard_with_a_mismatched_report_is_not_trusted_as_fail(tmp_path):
    data, reports = _shard(tmp_path, REQUEST, "unit", 1, 1, report=FAILING, exit_code=1)
    reports["pytest-1.xml"].write_text(FAILING + "<!-- tampered -->")
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: (data, reports)})
    assert attestation["outcome"] == "error"


def test_a_squatted_or_unbound_failing_verdict_never_becomes_fail(tmp_path):
    """The m0ze1f binding still applies: a refused fenced verdict is read as no verdict at all,
    so a failing one an unfenced job squatted, with its JUnit lost too, is infra, not fail."""
    name = contract.ArtifactName("verdict", "unit", 1, 1)
    forged, _ = _shard(tmp_path, REQUEST, "unit", 1, 1, report=FAILING, exit_code=1)
    artifacts, bound = tmp_path / "artifacts", tmp_path / "bound"
    _verdict_dir(artifacts, name, forged)  # squatted: nothing bound to it
    data, problem = writer.bound_verdict(bound, artifacts, name)
    assert data is None and problem is not None
    attestation = _attest(tmp_path, REQUEST, UNIT, {1: (data, {})}, refused={1: problem})
    assert attestation["outcome"] == "error" and attestation["exit_code"] is None
    # even when the squatted bytes reach the writer, a refused slot is never read
    again = _attest(tmp_path, REQUEST, UNIT, {1: (forged, {})}, refused={1: problem})
    assert again["outcome"] == "error" and again["exit_code"] is None
