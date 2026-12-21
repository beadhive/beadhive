"""The validate workflow's runner helper, shard plugin and workflow shape (bh-d0q7vs).

No network and no GitHub: the workflow file is checked as data, the runner's pure functions are
exercised directly, and the shard plugin runs under a real pytest subprocess on a tiny tmp suite.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from scripts import isolation
from scripts import validate_runner as runner
from scripts import validate_shard_plugin as plugin

from beadhive.modules.work.application import validation_routing as routing
from harness import duration_order

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "validate.yml"
ACTION = ROOT / ".github" / "actions" / "validate-setup" / "action.yml"

reads_workflow = pytest.mark.reads_repo(
    paths=[".github/workflows/validate.yml", ".github/actions/validate-setup/action.yml"]
)


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


# ---- the workflow's shape ---------------------------------------------------------------------


@reads_workflow
def test_workflow_triggers_on_validate_ref_pushes_only() -> None:
    triggers = _workflow()[True]  # YAML 1.1 reads the key `on` as True
    # The work.validation_remote.ref_base default, refs/heads/bh/validate/ (bh-am7yv4).
    assert triggers == {"push": {"branches": ["bh/validate/**"]}}


@reads_workflow
def test_the_workflow_trigger_matches_the_default_ref_base_and_doctor_would_say_so() -> None:
    from beadhive.modules.config.application.validation_routing import validate_trigger_problems
    from beadhive.modules.config.contracts import REMOTE_VALIDATION_REF_BASE

    text = WORKFLOW.read_text(encoding="utf-8")
    assert validate_trigger_problems(text, REMOTE_VALIDATION_REF_BASE) == []
    assert validate_trigger_problems(text, "refs/heads/alice/ci/") != []


@reads_workflow
def test_workflow_is_read_only_secretless_and_hosted_only() -> None:
    text = WORKFLOW.read_text(encoding="utf-8") + ACTION.read_text(encoding="utf-8")
    document = _workflow()
    assert document["permissions"] == {"contents": "read"}
    assert not re.search(r"\$\{\{\s*secrets\b", text)
    assert "GITHUB_TOKEN" not in text
    assert "self-hosted" not in text
    for job in document["jobs"].values():
        assert job["runs-on"] == "ubuntu-24.04"
        assert "permissions" not in job  # nothing widens the workflow's read-only token
    assert document["concurrency"] == {
        "group": "bh-validate-${{ github.ref }}",
        "cancel-in-progress": True,
    }


@reads_workflow
def test_workflow_has_no_cache_step_and_never_persists_credentials() -> None:
    text = WORKFLOW.read_text(encoding="utf-8") + ACTION.read_text(encoding="utf-8")
    assert "actions/cache" not in text  # phase 1 is cold: no restore, no save
    checkouts = [
        step
        for job in _workflow()["jobs"].values()
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts
    assert all(step["with"]["persist-credentials"] is False for step in checkouts)
    assert all(re.search(r"@[0-9a-f]{40} #", f"{s['uses']} #") for s in checkouts)


@reads_workflow
def test_run_blocks_never_interpolate_contexts() -> None:
    """A `${{ }}` in a run script is script injection: values reach scripts through env."""
    blocks = [
        step["run"]
        for job in _workflow()["jobs"].values()
        for step in job["steps"]
        if "run" in step
    ]
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    blocks += [step["run"] for step in action["runs"]["steps"] if "run" in step]
    assert blocks
    assert not [block for block in blocks if "${{" in block]


@reads_workflow
def test_runners_never_reclaim_the_uv_cache() -> None:
    """bh-55z75u.3: the uv reclaim is off on a runner, set by the workflow AND its setup action
    (the runner script strips CI/GITHUB_ACTIONS from the key, so CI detection cannot see it)."""
    assert _workflow()["env"]["BH_VALIDATION_UV_RECLAIM"] == "0"
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    runs = "\n".join(step.get("run", "") for step in action["runs"]["steps"])
    assert 'echo "BH_VALIDATION_UV_RECLAIM=0" >>"$GITHUB_ENV"' in runs
    env = runner.key_environment({"BH_VALIDATION_UV_RECLAIM": "0", "CI": "true"}, "/tmp/t")
    assert env["BH_VALIDATION_UV_RECLAIM"] == "0"


@reads_workflow
def test_key_jobs_use_the_contract_matrix_and_plan_outputs() -> None:
    jobs = _workflow()["jobs"]
    shard = jobs["shard"]
    assert shard["strategy"]["fail-fast"] is False
    assert shard["strategy"]["max-parallel"] == "${{ fromJSON(needs.plan.outputs.max_parallel) }}"
    assert shard["strategy"]["matrix"] == "${{ fromJSON(needs.plan.outputs.shard_matrix) }}"
    assert jobs["collect"]["needs"] == ["plan", "shard"]
    text = WORKFLOW.read_text(encoding="utf-8")
    for name in ("verdict_artifact", "junit_artifact", "collect_artifact", "verdict_file"):
        assert f"matrix.{name}" in text  # artifact names come from the contract's plan, verbatim
    assert text.count("beadhive.bootstrap.remote_validation") >= 3  # plan, verdict, collect


# ---- recipe expansion and the shard line ------------------------------------------------------


def test_expand_recurses_into_bare_just_calls_and_skips_comments() -> None:
    recipes = {
        "attest-x": (
            "just prep\n# a comment\nuv run python scripts/pytest_with_report.py -q tests\n"
        ),
        "prep": "echo prep\njust deeper\n",
        "deeper": "echo deeper\n",
    }
    lines = runner.expand("attest-x", lambda name: recipes[name])
    assert lines == [
        "echo prep",
        "echo deeper",
        "uv run python scripts/pytest_with_report.py -q tests",
    ]


def test_shard_arguments_append_to_exactly_one_pytest_line() -> None:
    lines = [
        "echo a",
        "./scripts/isolate --profile gate -- "
        "uv run python scripts/pytest_with_report.py -n 4 tests",
    ]
    extra = runner.shard_arguments(4, 2, Path("/opt/d.json"))
    out = runner.command_lines(lines, extra, key="k")
    assert out[0] == "echo a"
    assert out[1].endswith(
        " -p validate_shard_plugin --bh-shard-count 4 --bh-shard-index 2"
        " --bh-shard-durations /opt/d.json"
    )
    assert lines[1] in out[1]


@pytest.mark.parametrize(
    "lines",
    [[], ["echo a"], ["x scripts/pytest_with_report.py", "y scripts/pytest_with_report.py"]],
)
def test_shard_selection_fails_closed_without_exactly_one_pytest_line(lines: list[str]) -> None:
    with pytest.raises(runner.RunnerError, match="exactly one"):
        runner.command_lines(lines, "--x", key="k")


def test_key_environment_is_the_local_one() -> None:
    env = runner.key_environment({"CI": "true", "GITHUB_ACTIONS": "true", "PATH": "/bin"}, "/tmp/t")
    assert "CI" not in env and "GITHUB_ACTIONS" not in env
    assert env["NO_COLOR"] == "1"
    assert env["OTEL_SDK_DISABLED"] == "true"
    assert env["TMPDIR"] == "/tmp/t"
    assert env["PATH"] == "/bin"


# ---- collection counts and ids ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("19996/20503 tests collected (507 deselected) in 52.1s", (19996, 507)),
        ("651 tests collected in 3.2s", (651, 0)),
        ("1 test collected in 0.1s", (1, 0)),
        ("no summary here", None),
    ],
)
def test_parse_collected(text: str, expected: tuple[int, int] | None) -> None:
    assert runner.parse_collected(text) == expected


def test_collected_ids_keep_node_ids_only() -> None:
    output = "\n".join(
        [
            "tests/a.py::test_one",
            "tests/b.py::TestC::test_two[x y]",
            "",
            "warnings summary",
            "3/4 tests collected",
        ]
    )
    assert runner.collected_ids(output) == [
        "tests/a.py::test_one",
        "tests/b.py::TestC::test_two[x y]",
    ]


@pytest.mark.parametrize(
    "nodeid",
    [
        "tests/test_a.py::test_one",
        "tests/sub/test_b.py::TestC::test_two",
        "tests/test_c.py::test_p[[::1]:80]",
        "tests/test_d.py::TestE::TestF::test_g[a-b]",
    ],
)
def test_junit_key_matches_the_test_harness_mapping(nodeid: str) -> None:
    assert runner.junit_key(nodeid) == duration_order.junit_key(nodeid)


def test_duration_keys_invert_to_node_ids_and_drop_missing_modules() -> None:
    exists = lambda path: str(path) == "tests/test_a.py"  # noqa: E731
    assert (
        runner.nodeid_of_duration_key("tests.test_a.TestB::test_c", exists)
        == "tests/test_a.py::TestB::test_c"
    )
    assert runner.nodeid_of_duration_key("tests.test_gone::test_c", exists) is None
    assert runner.nodeid_of_duration_key("no-separator", exists) is None


# ---- the disjointness proof -------------------------------------------------------------------


def test_disjointness_accepts_an_exact_partition() -> None:
    full = ["a::1", "a::2", "b::3", "b::3"]  # a repeated id is legitimate when selected twice
    shards = {1: ["a::1", "b::3"], 2: ["a::2", "b::3"]}
    result = runner.disjointness(full, shards, count=2)
    assert result["ok"] is True and result["problems"] == []


def test_disjointness_reports_overlap_loss_and_missing_shards() -> None:
    full = ["a::1", "a::2", "a::3"]
    overlap = runner.disjointness(full, {1: ["a::1", "a::2"], 2: ["a::2", "a::3"]}, count=2)
    assert overlap["ok"] is False
    assert overlap["overlap_examples"] == ["a::2"]
    lost = runner.disjointness(full, {1: ["a::1"], 2: ["a::3"]}, count=2)
    assert lost["ok"] is False and lost["lost_examples"] == ["a::2"]
    missing = runner.disjointness(full, {1: full, 2: None}, count=2)
    assert missing["ok"] is False and "missing" in missing["problems"][0]
    extra = runner.disjointness(full, {1: full, 2: [], 3: ["a::1"]}, count=2)
    assert extra["ok"] is False and "unexpected" in extra["problems"][0]


def test_cmd_disjoint_reads_the_shard_directories(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ids = tmp_path / "ids.txt.gz"
    runner.write_lines_gz(ids, ["m::1", "m::2", "m::3"])
    for index, keys in {1: ["m::1", "m::3"], 2: ["m::2"]}.items():
        directory = tmp_path / "shards" / f"junit-k-{index}-of-2"
        directory.mkdir(parents=True)
        runner.write_lines_gz(directory / runner.JUNIT_KEYS_FILE, keys)
    out = tmp_path / "gh-output"
    argv = [
        "disjoint",
        "--key",
        "k",
        "--count",
        "2",
        "--shards-dir",
        str(tmp_path / "shards"),
        "--ids",
        str(ids),
        "--github-output",
        str(out),
    ]
    assert runner.main(argv) == 0
    assert out.read_text(encoding="utf-8") == "disjoint=true\n"
    assert json.loads(capsys.readouterr().out.split("disjoint=")[0])["ok"] is True
    (tmp_path / "shards" / "junit-k-2-of-2" / runner.JUNIT_KEYS_FILE).unlink()
    assert runner.main(argv) == 0
    assert out.read_text(encoding="utf-8").endswith("disjoint=false\n")


# ---- the partition check (validate-dispatch.yml's partition job, bh-kw7p2o) --------------------

TREE, SHA = "a" * 40, "b" * 40
SELECTED = ["m::1", "m::2", "m::3", "m::3"]  # a repeat selected twice must run twice


def _selection(root: Path, listed: list[str], **changes: object) -> Path:
    """A ``selection-k-of-2`` artifact as the collect job uploads it."""
    folder = root / "selection" / "selection-k-of-2"
    folder.mkdir(parents=True, exist_ok=True)
    runner.write_lines_gz(folder / runner.COLLECT_IDS_FILE, listed)
    document = {
        "schema": 1,
        "key": "k",
        "count": 2,
        "rc": 0,
        "ok": True,
        "selected": len(listed),
        "deselected": 4,
        "ids": len(listed),
        "tree": TREE,
        "sha": SHA,
    } | changes
    (folder / runner.SELECTION_FILE).write_text(json.dumps(document), encoding="utf-8")
    return folder


def _shards(root: Path, lists: dict[int, list[str] | None]) -> Path:
    shards = root / "shards"
    for index, keys in lists.items():
        if keys is None:
            continue
        folder = shards / f"junit-k-{index}-of-2"
        folder.mkdir(parents=True, exist_ok=True)
        runner.write_lines_gz(folder / runner.JUNIT_KEYS_FILE, keys)
    shards.mkdir(exist_ok=True)
    return shards


def _partition(tmp_path: Path, shards: dict[int, list[str] | None], **changes: object) -> dict:
    selection = _selection(tmp_path, SELECTED, **changes)
    return runner.partition(
        selection, _shards(tmp_path, shards), key="k", count=2, tree=TREE, sha=SHA
    )


def test_partition_accepts_shards_that_partition_the_selection(tmp_path: Path) -> None:
    result = _partition(tmp_path, {1: ["m::1", "m::3"], 2: ["m::3", "m::2"]})
    assert result["ok"] is True, result["problems"]
    assert (result["selected"], result["deselected"], result["ran"]) == (4, 4, 4)


@pytest.mark.parametrize(
    ("case", "shards", "said"),
    [
        ("missing id", {1: ["m::1", "m::3"], 2: ["m::3"]}, "did not run"),
        ("duplicate id", {1: ["m::1", "m::3", "m::2"], 2: ["m::3", "m::2"]}, "more often"),
        ("extra id", {1: ["m::1", "m::3", "m::9"], 2: ["m::3", "m::2"]}, "more often"),
        ("a shard's missing list", {1: SELECTED, 2: None}, "missing for shards [2]"),
    ],
)
def test_partition_fails_closed_on_missing_duplicate_and_extra_ids(
    tmp_path: Path, case: str, shards: dict, said: str
) -> None:
    """Acceptance row 2: shards that do not partition the collected selection fail."""
    result = _partition(tmp_path, shards)
    assert result["ok"] is False, case
    assert any(said in problem for problem in result["problems"]), result["problems"]
    assert (result["selected"], result["deselected"]) == (0, 0)


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"ok": False, "rc": 2}, "the collection failed"),
        ({"selected": 3}, "counts 3 tests but lists 4"),
        ({"ids": 5}, "lists 4"),
        ({"key": "other"}, "another key or shard count"),
        ({"count": 3}, "another key or shard count"),
        ({"tree": "c" * 40}, "not collected from the request's candidate"),
        ({"sha": None}, "not collected from the request's candidate"),
        ({"schema": 2}, "not schema 1"),
        ({"selected": "4"}, "no valid selected"),
        ({"deselected": -1}, "no valid deselected"),
        ({"selected": True}, "no valid selected"),
    ],
)
def test_partition_refuses_a_selection_it_cannot_trust(
    tmp_path: Path, changes: dict, said: str
) -> None:
    result = _partition(tmp_path, {1: ["m::1", "m::3"], 2: ["m::3", "m::2"]}, **changes)
    assert result["ok"] is False
    assert any(said in problem for problem in result["problems"]), result["problems"]


@pytest.mark.parametrize("damage", ["no-selection", "no-ids", "not-json", "not-gzip", "array"])
def test_partition_fails_closed_on_a_missing_or_malformed_selection(
    tmp_path: Path, damage: str
) -> None:
    selection = _selection(tmp_path, SELECTED)
    if damage == "no-selection":
        (selection / runner.SELECTION_FILE).unlink()
    elif damage == "no-ids":
        (selection / runner.COLLECT_IDS_FILE).unlink()
    elif damage == "not-json":
        (selection / runner.SELECTION_FILE).write_text("{", encoding="utf-8")
    elif damage == "not-gzip":
        (selection / runner.COLLECT_IDS_FILE).write_bytes(b"m::1\n")
    else:
        (selection / runner.SELECTION_FILE).write_text("[]", encoding="utf-8")
    shards = _shards(tmp_path, {1: ["m::1", "m::3"], 2: ["m::3", "m::2"]})
    result = runner.partition(selection, shards, key="k", count=2, tree=TREE, sha=SHA)
    assert result["ok"] is False and result["problems"], damage


def test_partition_treats_an_unreadable_shard_list_as_missing(tmp_path: Path) -> None:
    shards = _shards(tmp_path, {1: ["m::1", "m::3"], 2: ["m::3", "m::2"]})
    (shards / "junit-k-2-of-2" / runner.JUNIT_KEYS_FILE).write_bytes(b"\x1f\x8b truncated")
    selection = _selection(tmp_path, SELECTED)
    result = runner.partition(selection, shards, key="k", count=2, tree=TREE, sha=SHA)
    assert result["ok"] is False
    assert any("missing for shards [2]" in problem for problem in result["problems"])


def test_cmd_partition_emits_only_validated_outputs_and_runs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check is data only: it starts no process, and what it appends to $GITHUB_OUTPUT is
    its own verdict and integers, never a string from the untrusted selection."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the partition check started a process")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    selection = _selection(tmp_path, SELECTED, deselected="1\npartitioned=true")
    shards = _shards(tmp_path, {1: ["m::1", "m::3"], 2: ["m::3", "m::2"]})
    out = tmp_path / "gh-output"
    argv = ["partition", "--key", "k", "--count", "2", "--shards-dir", str(shards)]
    argv += ["--selection", str(selection), "--tree", TREE, "--sha", SHA]
    assert runner.main([*argv, "--github-output", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == "partitioned=false\nselected=0\ndeselected=0\n"
    capsys.readouterr()
    _selection(tmp_path, SELECTED)
    assert runner.main([*argv, "--github-output", str(out)]) == 0
    tail = out.read_text(encoding="utf-8").splitlines()[-3:]
    assert tail == ["partitioned=true", "selected=4", "deselected=4"]
    report = capsys.readouterr().out.split("partitioned=")[0]  # the JSON report, then outputs
    assert json.loads(report)["ok"] is True
    assert runner.main([*argv[:4], "0", *argv[5:]]) == 2  # a positive --count


def test_junit_case_keys_read_every_report(tmp_path: Path) -> None:
    for number, cases in enumerate(
        [[("tests.test_a", "t1"), ("tests.test_a.TestB", "t2")], [("tests.test_c", "t3")]]
    ):
        body = "".join(f'<testcase classname="{c}" name="{n}"/>' for c, n in cases)
        (tmp_path / f"pytest-{number}.xml").write_text(
            f"<testsuites><testsuite>{body}</testsuite></testsuites>", encoding="utf-8"
        )
    keys = runner.junit_case_keys(sorted(tmp_path.glob("pytest-*.xml")))
    assert keys == ["tests.test_a::t1", "tests.test_a.TestB::t2", "tests.test_c::t3"]


# ---- the shard plugin -------------------------------------------------------------------------


def test_assign_is_a_deterministic_balanced_partition() -> None:
    ids = [f"t/{n:03d}.py::test" for n in range(40)]
    durations = {nodeid: float(40 - n) for n, nodeid in enumerate(ids)}
    first = plugin.assign(ids, durations, 4)
    assert first == plugin.assign(list(reversed(ids)), durations, 4)
    loads = [sum(durations[i] for i in ids if first[i] == shard) for shard in range(1, 5)]
    assert set(first.values()) == {1, 2, 3, 4}
    assert max(loads) - min(loads) <= max(durations.values())
    assert sorted(first) == sorted(ids)


def test_unknown_durations_cost_the_mean_and_still_partition() -> None:
    ids = [f"t/{n}.py::test" for n in range(7)]
    owner = plugin.assign(ids, {ids[0]: 10.0}, 3)
    assert sorted(owner) == sorted(ids)
    assert {owner[i] for i in ids} == {1, 2, 3}


def _suite(tmp_path: Path) -> Path:
    suite = tmp_path / "suite"
    suite.mkdir()
    for module in range(3):
        body = "".join(f"def test_{n}():\n    pass\n\n" for n in range(5))
        (suite / f"test_m{module}.py").write_text(body, encoding="utf-8")
    return suite


def _collect_ids(
    suite: Path, extra: list[str], env_dir: Path, *, empty_ok: bool = False
) -> list[str]:
    """The node ids pytest collects; ``empty_ok`` accepts a shard left with nothing (exit 5)."""
    env = {**os.environ, "PYTHONPATH": str(env_dir)}
    env.pop("PYTEST_ADDOPTS", None)
    done = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            *extra,
            str(suite),
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=suite,
        check=False,
    )
    if empty_ok and done.returncode == 5:  # pytest's "no tests collected"
        return []
    assert done.returncode == 0, done.stdout + done.stderr
    return runner.collected_ids(done.stdout)


@pytest.mark.reads_repo(paths=["scripts/validate_shard_plugin.py"])
def test_shards_selected_by_the_plugin_partition_a_real_collection(tmp_path: Path) -> None:
    suite = _suite(tmp_path)
    shard_dir = tmp_path / "pyextra"
    shard_dir.mkdir()
    (shard_dir / "validate_shard_plugin.py").write_text(
        (ROOT / "scripts" / "validate_shard_plugin.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    full = _collect_ids(suite, [], shard_dir)
    assert len(full) == 15
    shards = [
        _collect_ids(
            suite,
            ["-p", "validate_shard_plugin", "--bh-shard-count", "4", "--bh-shard-index", str(i)],
            shard_dir,
        )
        for i in range(1, 5)
    ]
    assert sorted(sum(shards, [])) == sorted(full)  # nothing lost, nothing doubled
    assert all(shards)


# ---- the router's shardability is the runner's (bh-ep351k) ------------------------------------


def _scratch_justfile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A copy of this repo's justfile in a scratch cwd: a dry run only expands recipes, so
    `just` never starts in the checkout."""
    text = (ROOT / "justfile").read_text(encoding="utf-8")
    scratch = tmp_path / "just"
    scratch.mkdir()
    (scratch / "justfile").write_text(text, encoding="utf-8")
    monkeypatch.chdir(scratch)
    return text


@pytest.mark.reads_repo(paths=["justfile"])
def test_routing_expands_every_real_key_exactly_as_the_runner_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The routing check and the shard runner agree on every attest key of the real justfile:
    the same expanded lines, the same marker, so the same shardable answer."""
    text = _scratch_justfile(tmp_path, monkeypatch)
    assert routing.PYTEST_LINE_MARKER == runner.PYTEST_LINE_MARKER
    assert routing._JUST_CALL.pattern == runner._JUST_CALL.pattern
    keys = re.findall(r"^attest-([a-z-]+):", text, re.M)
    shardable = routing.shardable_keys(keys, runner.just_dry_run)
    for key in keys:
        lines = runner.expand(f"attest-{key}", runner.just_dry_run)
        assert routing.expand_recipe(f"attest-{key}", runner.just_dry_run) == lines, key
        assert (key in shardable) is (len(runner.pytest_lines(lines)) == 1), key
    assert {"stateful", "integration"} <= shardable


def _marked_suite(tmp_path: Path) -> Path:
    """Tests under every marker the stateful and integration selections name, unmarked ones
    and a parametrized one."""
    suite = tmp_path / "marked"
    suite.mkdir()
    (suite / "conftest.py").write_text(
        "def pytest_configure(config):\n"
        "    for name in ('integration', 'pants_profile'):\n"
        "        config.addinivalue_line('markers', name + ': planted')\n",
        encoding="utf-8",
    )
    for module in range(4):
        body = "import pytest\n\n"
        for n in range(4):
            body += f"def test_plain_{n}():\n    pass\n\n"
            body += f"@pytest.mark.integration\ndef test_int_{n}():\n    pass\n\n"
            body += f"@pytest.mark.pants_profile\ndef test_pants_{n}():\n    pass\n\n"
        body += "@pytest.mark.parametrize('x', [1, 2, 3])\ndef test_param(x):\n    pass\n"
        (suite / f"test_m{module}.py").write_text(body, encoding="utf-8")
    return suite


@pytest.mark.reads_repo(paths=["justfile", "scripts/validate_shard_plugin.py"])
@pytest.mark.parametrize(("key", "count"), [("stateful", 4), ("integration", 8)])
def test_a_sharded_real_key_runs_exactly_its_unsharded_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, count: int
) -> None:
    """Acceptance row 3: the union of a key's shards is its unsharded selection.

    Against the real justfile: sharding changes only the key's ONE pytest line, by appending
    the shard plugin's arguments, so every other step runs exactly as unsharded.  The plugin,
    under the key's own marker expression from that line, then splits the collection into
    ``count`` parts whose multiset union is the unsharded collection (nothing lost, nothing
    run twice)."""
    _scratch_justfile(tmp_path, monkeypatch)
    lines = runner.expand(f"attest-{key}", runner.just_dry_run)
    (hit,) = runner.pytest_lines(lines)
    suite = _marked_suite(tmp_path)
    # Inside the suite: pytest takes an existing path argument into its rootdir choice.
    durations = suite / "durations.json"
    durations.write_text("{}", encoding="utf-8")
    for index in range(1, count + 1):
        extra = runner.shard_arguments(count, index, durations)
        sharded = runner.command_lines(lines, extra, key=key)
        assert sharded[:hit] + sharded[hit + 1 :] == lines[:hit] + lines[hit + 1 :]
        assert sharded[hit] == f"{lines[hit]} {extra}"

    tokens = shlex.split(lines[hit])
    after = tokens[tokens.index(next(t for t in tokens if t.endswith(runner.PYTEST_LINE_MARKER))) :]
    marker = ["-m", after[after.index("-m") + 1]]
    shard_dir = tmp_path / "pyextra"
    shard_dir.mkdir()
    (shard_dir / "validate_shard_plugin.py").write_text(
        (ROOT / "scripts" / "validate_shard_plugin.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    full = _collect_ids(suite, marker, shard_dir)
    assert full  # a selection that is not vacuous
    shards = [
        _collect_ids(
            suite,
            [
                *marker,
                *shlex.split(runner.shard_arguments(count, index, durations)),
            ],
            shard_dir,
            empty_ok=True,
        )
        for index in range(1, count + 1)
    ]
    # The plugin assigns the collection before ``-m`` deselects, so on this small suite a shard
    # may keep no selected test; on the real suite none does.  Either way: a real split, and
    # the multiset union is exactly the unsharded selection.
    assert sum(1 for shard in shards if shard) > 1
    assert sorted(sum(shards, [])) == sorted(full)


# ---- run through a fake `just` ----------------------------------------------------------------

#: What the fake `just` (the candidate's code) reports, names and counts only: whether it was
#: told of a proof, and how many of its environment's values hold the proof path.
_OBSERVE = (
    'echo "$1 proofenv=${BH_FENCE_PROOF:-unset}'
    ' proofhits=$(env | grep -c -F "$PLANTED_PROOF_PATH")" >>"$PLANTED_OBSERVATIONS"\n'
)


def _fake_just(bin_dir: Path, dry_run_line: str, proof: Path, observations: Path) -> None:
    fake = bin_dir / "just"
    fake.write_text(
        "#!/bin/sh\n"
        f"PLANTED_PROOF_PATH='{proof}'\n"
        f"PLANTED_OBSERVATIONS='{observations}'\n"
        f"{_OBSERVE.replace('$1', '${1}')}"
        'if [ "$1" = "--dry-run" ]; then\n'
        f'  echo "{dry_run_line}" >&2; exit 0\n'
        "fi\n"
        "printf '<testsuites><testsuite>"
        '<testcase classname="tests.test_x" name="t1"/></testsuite></testsuites>'
        "' "
        '>"$BH_TEST_REPORT_DIR/pytest-1.xml"\n'
        'echo "ran $1 ci=${CI:-unset} gha=${GITHUB_ACTIONS:-unset} nc=$NO_COLOR"\n'
        "exit 3\n",
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)


def _run_demo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dry_run_line: str,
    *extra: str,
) -> tuple[Path, dict[str, str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    out, github_output = tmp_path / "out", tmp_path / "gh-output"
    out.mkdir()
    proof = out.resolve() / runner.FENCE_PROOF_FILE
    _fake_just(bin_dir, dry_run_line, proof, tmp_path / "observations")
    reports = tmp_path / "reports"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("BH_TEST_REPORT_DIR", str(reports))
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    # A proof variable the runner inherits never reaches the candidate (bh-08gx1e).
    monkeypatch.setenv(runner.FENCE_PROOF_ENV, str(tmp_path / "inherited-proof.json"))
    proof.write_text('{"state": "fenced"}', encoding="utf-8")  # a leftover must not speak
    checkout = tmp_path / "checkout"  # the candidate; the runner's out dir is outside it
    checkout.mkdir()
    monkeypatch.chdir(checkout)  # the fake `just` runs with cwd here, not the repo
    argv = [
        "run",
        "--key",
        "demo",
        "--index",
        "1",
        "--count",
        "1",
        "--out",
        str(out),
        "--github-output",
        str(github_output),
        "--tmpdir",
        str(tmp_path / "tmp"),
        *extra,
    ]
    assert runner.main(argv) == 0  # a failing key is a verdict, not a runner error
    outputs = dict(
        line.split("=", 1) for line in github_output.read_text(encoding="utf-8").splitlines()
    )
    return out, outputs


def test_run_writes_the_log_test_list_and_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, outputs = _run_demo(
        tmp_path,
        monkeypatch,
        "uv run python scripts/pytest_with_report.py -q",
        "--not-applicable-keys",
        "docs,demo",
    )
    assert outputs["rc"] == "3"
    assert outputs["junit_expected"] == "true"
    assert float(outputs["wall_seconds"]) >= 0
    log = (out / "key.log").read_text(encoding="utf-8")
    assert "ran attest-demo ci=unset gha=unset nc=1" in log
    with gzip.open(out / runner.JUNIT_KEYS_FILE, "rt", encoding="utf-8") as handle:
        assert handle.read().split() == ["tests.test_x::t1"]


def test_a_key_the_validator_does_not_fence_is_not_applicable_and_never_names_the_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """bh-08gx1e acceptance row 4: in a not-applicable leg the candidate's environment holds
    neither BH_FENCE_PROOF nor the proof path, in its dry run and in its run.  The recipe has a
    fenced leg: the validator's list decides, never the candidate's recipe."""
    out, _ = _run_demo(
        tmp_path,
        monkeypatch,
        "./scripts/isolate --profile gate -- uv run python scripts/pytest_with_report.py -q",
        "--not-applicable-keys",
        "demo",
    )
    seen = (tmp_path / "observations").read_text(encoding="utf-8").splitlines()
    assert seen == [
        "--dry-run proofenv=unset proofhits=0",
        "attest-demo proofenv=unset proofhits=0",
    ]
    proof = json.loads((out / runner.FENCE_PROOF_FILE).read_text(encoding="utf-8"))
    assert proof["state"] == "not-applicable" and proof["mechanism"] is None
    assert set(proof["checks"].values()) == {None}  # the stale "fenced" leftover is gone


def _fake_fence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stand in for the validator's fence: record each call's argv, then run the command."""
    calls = tmp_path / "fence-calls"
    script = tmp_path / "fake-fence"
    script.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >>'{calls}'\n"
        'while [ "$1" != "--" ]; do shift; done; shift\n'
        'exec "$@"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    real = runner.fence_prefix

    def fake(checkout: str, proof: Path | None, tmpdir: str = runner.FENCE_TMPDIR) -> list[str]:
        return [str(script), *real(checkout, proof, tmpdir)[3:]]  # drop "python -I runner"

    monkeypatch.setattr(runner, "fence_prefix", fake)
    return calls


def test_every_command_of_a_fenced_key_runs_in_the_validators_fence_with_its_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dry run (a justfile's backticks are candidate code) and the run both go through the
    validator's fence, which alone is handed the proof path; the candidate is not."""
    calls = _fake_fence(tmp_path, monkeypatch)
    out, _ = _run_demo(
        tmp_path,
        monkeypatch,
        "uv run python scripts/pytest_with_report.py -q",  # no front door: still fenced
        "--not-applicable-keys",
        "docs unit",
    )
    proof = out.resolve() / runner.FENCE_PROOF_FILE
    lines = calls.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    checkout = (tmp_path / "checkout").resolve()
    for line in lines:
        assert line.startswith(f"fence --checkout {checkout} --proof {proof} --tmpdir ")
    assert lines[0].endswith('-- sh -c exec just --dry-run "$1" 2>&1 >/dev/null sh attest-demo')
    assert lines[1].endswith("-- just attest-demo")
    seen = (tmp_path / "observations").read_text(encoding="utf-8").splitlines()
    assert seen == [
        "--dry-run proofenv=unset proofhits=0",
        "attest-demo proofenv=unset proofhits=0",
    ]
    assert not proof.exists()  # the stale leftover is gone; only the (real) fence writes one


@pytest.mark.reads_repo(paths=["scripts/validate_shard_plugin.py"])  # installed for the lane
def test_a_sharded_fenced_key_runs_each_line_in_the_validators_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_fence(tmp_path, monkeypatch)
    monkeypatch.setattr(runner, "SHARD_DIR", tmp_path / "pyextra")
    monkeypatch.setattr(runner, "SHARD_DURATIONS", tmp_path / "durations.json")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    out = tmp_path / "out"
    _fake_just(
        bin_dir, "echo lane && python3 scripts/pytest_with_report.py -q", out, tmp_path / "o"
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("BH_TEST_REPORT_DIR", str(tmp_path / "reports"))
    (tmp_path / "checkout").mkdir()
    monkeypatch.chdir(tmp_path / "checkout")
    argv = ["run", "--key", "demo", "--index", "1", "--count", "2", "--out", str(out)]
    assert runner.main([*argv, "--tmpdir", str(tmp_path / "tmp")]) == 0
    lines = calls.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2  # the dry run, then the one expanded line
    assert " -- sh -cu echo lane && python3 scripts/pytest_with_report.py -q -p " in lines[1]


@pytest.mark.parametrize("value", ["docs,, unit", " docs unit ", "docs\tunit"])
def test_the_not_applicable_list_takes_commas_or_spaces(value: str) -> None:
    assert runner.parse_keys(value) == {"docs", "unit"}


def test_a_bad_not_applicable_key_or_a_proof_in_the_checkout_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BH_TEST_REPORT_DIR", str(tmp_path / "reports"))
    (tmp_path / "checkout").mkdir()
    monkeypatch.chdir(tmp_path / "checkout")
    argv = ["run", "--key", "k", "--index", "1", "--count", "1", "--out", str(tmp_path / "o")]
    assert runner.main([*argv, "--not-applicable-keys", "docs;rm"]) == 2
    assert "not a key name" in capsys.readouterr().err
    # The checkout is writable to the candidate: a proof there could be the candidate's.
    assert runner.main([*argv, "--proof", str(tmp_path / "checkout" / "p.json")]) == 2
    assert "inside the checkout under test" in capsys.readouterr().err


@pytest.mark.reads_repo(paths=["scripts/isolation.py"])
def test_the_validator_loads_its_own_isolation_port_never_the_checkouts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A candidate's ``scripts/isolation.py`` (importable from its tree) is never the port."""
    planted = tmp_path / "scripts"
    planted.mkdir()
    sentinel = tmp_path / "imported"
    (planted / "isolation.py").write_text(f"open({str(sentinel)!r}, 'w').close()\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(planted))
    port = runner.load_isolation_port()
    assert Path(port.__file__).resolve() == Path(runner.__file__).resolve().with_name(
        runner.ISOLATION_PORT
    )
    assert hasattr(port, "BwrapRunner") and not sentinel.exists()


@pytest.mark.reads_repo(paths=["scripts/isolation.py", "scripts/isolation-profiles.toml"])
@pytest.mark.parametrize("share_network", [False, True])
def test_the_validator_fence_hides_run_masks_the_runtime_sockets_and_detaches(
    share_network: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The validator's fence spec, non-live (bh-jye5h0 review): the live escape tests find no
    host socket to hide inside the gate, whose own fence already hides ``/run``, so this pins
    what ``fence`` asks of its port. A private ``/run``, a new session, every runtime socket
    masked, no cache-locality helper (it would run checkout code unfenced), and the host network
    only on request."""
    port = runner.load_isolation_port()
    calls: list[tuple[dict[str, str], str]] = []
    specs: list = []

    class Recorder:
        name = "recorder"

        def capabilities(self) -> frozenset[str]:
            return frozenset()

        def run(self, spec) -> int:
            specs.append(spec)
            return 0

    def select(env, checkout: str) -> Recorder:
        calls.append((dict(env), checkout))
        return Recorder()

    monkeypatch.setattr(port, "select_runner", select)
    monkeypatch.setattr(runner, "load_isolation_port", lambda: port)
    argv = ["fence", "--checkout", str(tmp_path), "--tmpdir", str(tmp_path)]
    argv += [*(["--share-network"] if share_network else []), "--", "true"]

    assert runner.main(argv) == 0

    assert len(calls) == 1 and len(specs) == 1
    selection, checkout = calls[0]
    assert selection[port.ISOLATION_ENV] == "bwrap"  # an explicit bwrap: never a degraded run
    assert checkout == str(tmp_path)
    spec = specs[0]
    assert tuple(spec.command) == ("true",)
    assert spec.private_run is True
    assert spec.new_session is True
    assert spec.masked == runner.host_escape_sockets()
    assert f"/run/user/{os.getuid()}/docker.sock" in spec.masked
    assert spec.cache_locality is False
    assert spec.share_network is share_network


def test_the_validator_masks_no_socket_the_front_door_leaves_unmasked() -> None:
    """Drift between the two copies (bh-jye5h0): the validator keeps its own socket list (it
    never imports the candidate's port), the front door's list holds every entry of it, and both
    add the same rootless runtimes' sockets for a uid."""
    assert set(runner.HOST_ESCAPE_SOCKETS) <= set(isolation.CONTAINER_RUNTIME_SOCKETS)
    for uid in (None, 4242):
        validator = runner.host_escape_sockets(uid)
        front_door = isolation.container_runtime_sockets(uid)
        assert validator[: len(runner.HOST_ESCAPE_SOCKETS)] == runner.HOST_ESCAPE_SOCKETS
        rootless = front_door[len(isolation.CONTAINER_RUNTIME_SOCKETS) :]
        assert validator[len(runner.HOST_ESCAPE_SOCKETS) :] == rootless
        assert len(rootless) == 2


@pytest.mark.reads_repo(
    paths=["justfile", ".github/workflows/validate.yml", ".github/workflows/validate-dispatch.yml"]
)
def test_not_applicable_keys_are_the_documented_unfenced_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only docs, unit, architecture-contracts and rust have no fenced leg (trust ADR 7), and the
    validator's list in both workflows (bh-08gx1e) is exactly that set: a recipe that gains or
    loses a fenced leg fails here until the validator's list follows."""
    workflows = [
        yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        for name in ("validate.yml", "validate-dispatch.yml")
    ]
    listed = [
        runner.parse_keys(document["env"]["FENCE_NOT_APPLICABLE_KEYS"]) for document in workflows
    ]
    # A dry run only expands recipes, so a copy of the justfile in a scratch cwd is enough;
    # `just` then never starts in the checkout.
    text = (ROOT / "justfile").read_text(encoding="utf-8")
    (tmp_path / "justfile").write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    keys = re.findall(r"^attest-([a-z-]+):", text, re.M)
    unfenced = {
        key
        for key in keys
        if not any(
            runner._FENCE_FRONT_DOORS.search(line)
            for line in runner.expand(f"attest-{key}", runner.just_dry_run)
        )
    }
    assert unfenced == {"docs", "unit", "architecture-contracts", "rust"}
    assert listed == [unfenced, unfenced]


def test_usage_errors_exit_two(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        runner.main(["run", "--key", "k", "--index", "5", "--count", "2", "--out", "/tmp/x"]) == 2
    )
    assert runner.main(["collect", "--key", "k", "--count", "0", "--out", "/tmp/x"]) == 2
    assert "validate_runner" in capsys.readouterr().err
