"""Advisory remote-run records (bh-euyxw3): ingest, fail-closed parsing, and gate isolation.

A remote backend reports one JUnit report plus a verdict JSON per key and shard. The records are
evidence for humans only: every gate consumer -- ``attested_green``, ``selective_validation.run``
(including its exact-tree verdict reuse), the release proof and the push-main hook -- must still
require a key whose only evidence is a GREEN advisory record. Each consumer has its own test
below, with a positive control proving the advisory record was the only thing missing.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from beadhive import (
    config_store,
    host,
    prepush,
    registry,
    release,
    selective_validation,
    validation_ledger,
    validation_records,
    work_show,
)
from beadhive.modules.work.domain.impact import AttestKey

RUN_URL = "https://github.com/example/example/actions/runs/1"
JOB_URL = "https://github.com/example/example/actions/runs/1/job/2"
TREE = "a" * 40
COMMIT = "b" * 40  # a planted dummy commit id
GATE_CMD = "just check-all"
FIXED_NOW = "2026-12-13T00:00:00+00:00"

PASSING = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="3">
  <testcase classname="t" name="a"/>
  <testcase classname="t" name="b"/>
  <testcase classname="t" name="c"><skipped message="planted skip"/></testcase>
</testsuite></testsuites>
"""
FAILING = """<testsuite name="pytest" tests="3">
  <testcase classname="t" name="a"/>
  <testcase classname="t" name="b"><failure message="boom"/></testcase>
  <testcase classname="t" name="c"><error message="setup"/></testcase>
</testsuite>
"""
ALL_SKIPPED = """<testsuite name="pytest" tests="2">
  <testcase classname="t" name="a"><skipped/></testcase>
  <testcase classname="t" name="b"><skipped/></testcase>
</testsuite>
"""
EMPTY = '<testsuites><testsuite name="pytest" tests="0"/></testsuites>\n'
# The shape real pytest writes when a skipped test's fixture teardown fails: <skipped> first,
# then <error>, and the suite header counts errors="1" skipped="1".
SKIP_THEN_TEARDOWN_ERROR = """<?xml version="1.0" encoding="utf-8"?>\
<testsuites name="pytest tests">\
<testsuite name="pytest" errors="1" failures="0" skipped="1" tests="2" time="0.1">\
<testcase classname="test_sk" name="test_skip_then_teardown_error" time="0.001">\
<skipped type="pytest.skip" message="planted skip">test_sk.py:7: planted skip</skipped>\
<error message="failed on teardown with &quot;RuntimeError: teardown boom&quot;">\
E       RuntimeError: teardown boom

test_sk.py:5: RuntimeError</error></testcase>\
<testcase classname="test_sk" name="test_ok" time="0.001" /></testsuite></testsuites>"""
# Internal-entity DOCTYPEs whose declaration only a parser sees: UTF-16 hides the raw bytes.
UTF16_ENTITY = (
    '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY a "<testcase name=\'z\'/>'
    "<testcase name='y'/>\">]><testsuite>&a;&a;</testsuite>"
).encode("utf-16")
UTF16_EXTERNAL_ENTITY = (
    '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY e SYSTEM "planted.txt">]>'
    '<testsuite><testcase name="&e;"/></testsuite>'
).encode("utf-16")


@pytest.fixture(autouse=True)
def _host():
    host.mint_if_needed()


def _verdict(**changes) -> dict:
    value = {
        "schema": 1,
        "tree": TREE,
        "sha": COMMIT,
        "key": "stateful",
        "shard": {"index": 1, "count": 1},
        "backend": "gh-actions",
        "run_url": RUN_URL,
        "job_url": JOB_URL,
        "wall_seconds": 12.5,
        "outcome": "pass",
        "exit_code": 0,
    }
    value.update(changes)
    return {k: v for k, v in value.items() if v is not ...}


def _junit(tmp_path: Path, name: str, text: str | bytes) -> Path:
    path = tmp_path / "reports" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)
    return path


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A real one-commit git clone registered as hive ``mr``; config comes from a real file."""
    path = tmp_path / "ws" / "github" / "org" / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    (path / "f.txt").write_text("hi\n")
    subprocess.run(["git", "-C", str(path), "add", "f.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "chore: seed",
        ],
        check=True,
    )
    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
    return path


# ---- ingest -----------------------------------------------------------------------------------


def test_ingest_stores_one_record_per_key_and_shard_with_counts_and_run_url(repo, tmp_path):
    shard1 = _junit(tmp_path, "s1.xml", PASSING)
    shard2 = _junit(tmp_path, "s2.xml", FAILING)
    verdict_file = tmp_path / "docs.verdict.json"
    verdict_file.write_text(
        json.dumps(_verdict(key="docs", shard=..., job_url=None, junit_expected=False))
    )

    first = validation_records.ingest_advisory(
        repo, _verdict(shard={"index": 1, "count": 2}), [shard1], now=lambda: FIXED_NOW
    )
    second = validation_records.ingest_advisory(
        repo,
        _verdict(shard={"index": 2, "count": 2}, outcome="fail", exit_code=1),
        [shard2],
        now=lambda: FIXED_NOW,
    )
    docs = validation_records.ingest_advisory(repo, verdict_file, [], now=lambda: FIXED_NOW)

    assert first["kind"] == "advisory" and first["outcome"] == "pass"
    assert first["junit"] == {
        "reports": 1,
        "tests": 3,
        "passed": 2,
        "failed": 0,
        "errors": 0,
        "skipped": 1,
    }
    assert first["run_url"] == RUN_URL and first["job_url"] == JOB_URL
    assert first["recorded_at"] == FIXED_NOW and first["wall_seconds"] == 12.5
    assert second["outcome"] == "fail"
    assert (second["junit"]["failed"], second["junit"]["errors"]) == (1, 1)
    assert docs["outcome"] == "pass" and docs["junit"]["tests"] == 0  # no pytest leg expected

    stored = validation_records.advisory_records(repo, tree=TREE)
    assert [(r["key"], r["shard"]["index"], r["outcome"]) for r in stored] == [
        ("docs", 1, "pass"),
        ("stateful", 1, "pass"),
        ("stateful", 2, "fail"),
    ]
    assert all(r["run_url"] == RUN_URL for r in stored)
    # Re-ingesting the same tree/key/shard replaces its record instead of adding a second one.
    validation_records.ingest_advisory(
        repo, _verdict(shard={"index": 1, "count": 2}), [shard1], now=lambda: FIXED_NOW
    )
    assert len(validation_records.advisory_records(repo, tree=TREE)) == 3


def test_ingest_records_the_backend_name_and_old_records_still_read(repo, tmp_path):
    report = _junit(tmp_path, "a.xml", PASSING)
    old = validation_records.ingest_advisory(
        repo, _verdict(shard={"index": 1, "count": 2}), [report], now=lambda: FIXED_NOW
    )
    assert "backend_name" not in old and old["backend"] == "gh-actions"
    named = validation_records.ingest_advisory(
        repo,
        _verdict(shard={"index": 2, "count": 2}),
        [report],
        now=lambda: FIXED_NOW,
        backend_name="gh-fast",
    )
    assert (named["backend"], named["backend_name"]) == ("gh-actions", "gh-fast")
    stored = validation_records.advisory_records(repo, tree=TREE)
    assert [r.get("backend_name") for r in stored] == [None, "gh-fast"]
    assert all(validation_records.is_advisory_record(r) for r in stored)
    with pytest.raises(validation_records.AdvisoryInputError, match="backend_name"):
        validation_records.ingest_advisory(repo, _verdict(), [report], backend_name="bad name")


def test_records_are_readable_by_bead_and_isolated_from_the_gate_directories(repo, tmp_path):
    validation_records.ingest_advisory(
        repo, _verdict(bead="bh-x1"), [_junit(tmp_path, "a.xml", PASSING)]
    )
    validation_records.ingest_advisory(
        repo, _verdict(tree="b" * 40), [_junit(tmp_path, "b.xml", PASSING)]
    )

    assert [r["tree"] for r in validation_records.advisory_records(repo, bead="bh-x1")] == [TREE]
    assert len(validation_records.advisory_records(repo)) == 2
    assert validation_records.advisory_records(repo, tree="not-a-tree") == []
    root = validation_records._validation_root(repo)
    assert root is not None
    assert sorted(p.name for p in root.iterdir() if p.is_dir()) == ["advisory"]


@pytest.mark.parametrize(
    ("text", "outcome"),
    [(EMPTY, "vacuous"), (ALL_SKIPPED, "vacuous"), (PASSING, "pass"), (FAILING, "fail")],
)
def test_vacuous_runs_are_recorded_as_vacuous_never_green(repo, tmp_path, text, outcome):
    record = validation_records.ingest_advisory(repo, _verdict(), [_junit(tmp_path, "r.xml", text)])
    assert record["outcome"] == outcome


def test_a_skipped_case_whose_teardown_errors_counts_as_an_error(repo, tmp_path):
    report = _junit(tmp_path, "r.xml", SKIP_THEN_TEARDOWN_ERROR)
    record = validation_records.ingest_advisory(repo, _verdict(exit_code=0), [report])
    assert record["junit"] == {
        "reports": 1,
        "tests": 2,
        "passed": 1,
        "failed": 0,
        "errors": 1,
        "skipped": 0,
    }
    assert record["outcome"] == "fail"


@pytest.mark.parametrize(
    ("children", "field"),
    [
        ("<skipped/><failure/>", "failed"),
        ("<failure/><error/>", "errors"),
        ("<error/><failure/><skipped/>", "errors"),
        ("<system-out>x</system-out><skipped/>", "skipped"),
        ("<system-out>x</system-out>", "passed"),
    ],
)
def test_each_case_counts_once_by_its_most_severe_child(tmp_path, children, field):
    report = _junit(
        tmp_path, "r.xml", f'<testsuite><testcase name="a">{children}</testcase></testsuite>'
    )
    counts = validation_records.summarize_junit([report])
    assert counts["tests"] == 1
    assert counts[field] == 1
    assert sum(counts[k] for k in ("passed", "failed", "errors", "skipped")) == 1


def test_no_report_for_a_pytest_key_is_vacuous(repo):
    assert validation_records.ingest_advisory(repo, _verdict(), [])["outcome"] == "vacuous"


@pytest.mark.parametrize(
    ("changes", "outcome"),
    [
        ({"outcome": "fail", "exit_code": 0}, "fail"),
        ({"outcome": "fail", "exit_code": 2}, "fail"),
        ({"outcome": "error", "exit_code": None}, "error"),
        ({"outcome": "error", "exit_code": 0}, "error"),
    ],
)
def test_reported_outcome_and_exit_code_fold_fail_closed(repo, tmp_path, changes, outcome):
    record = validation_records.ingest_advisory(
        repo, _verdict(**changes), [_junit(tmp_path, "r.xml", PASSING)]
    )
    assert record["outcome"] == outcome


@pytest.mark.parametrize(
    "verdict",
    [
        [],
        _verdict(schema=2),
        _verdict(schema=True),
        _verdict(tree="HEAD"),
        _verdict(tree="../" + "a" * 37),
        _verdict(key="../escape"),
        _verdict(key=""),
        _verdict(run_url="http://github.com/example/example/actions/runs/1"),
        _verdict(run_url=...),
        _verdict(job_url="ftp://example.invalid/1"),
        _verdict(wall_seconds=-1),
        _verdict(wall_seconds=True),
        _verdict(wall_seconds=float("nan")),
        _verdict(outcome="green"),
        _verdict(outcome="pass", exit_code=1),
        _verdict(outcome="pass", exit_code=None),
        _verdict(outcome="fail", exit_code=None),
        _verdict(exit_code=False),
        _verdict(shard={"index": 0, "count": 1}),
        _verdict(shard={"index": 3, "count": 2}),
        _verdict(shard={"index": 1}),
        _verdict(junit_expected="yes"),
        _verdict(bead="bh x"),
        _verdict(sha="deadbeef"),
        _verdict(surprise=1),
    ],
)
def test_malformed_verdicts_are_rejected_and_nothing_is_recorded(repo, tmp_path, verdict):
    report = _junit(tmp_path, "r.xml", PASSING)
    with pytest.raises(validation_records.AdvisoryInputError):
        validation_records.ingest_advisory(repo, verdict, [report])
    assert validation_records.advisory_records(repo) == []


@pytest.mark.parametrize(
    "text",
    [
        "not xml at all",
        "<html><body/></html>",
        '<!DOCTYPE x [<!ENTITY a "aaaa">]><testsuite><testcase name="a"/></testsuite>',
        '<!DOCTYPE testsuite><testsuite><testcase name="a"/></testsuite>',
        UTF16_ENTITY,
        UTF16_EXTERNAL_ENTITY,
        '<testsuite><testcase name="a"/>'.encode("utf-16"),
        # expat cannot decode a multi-byte declared encoding (ValueError) and Python does not
        # know an invented one (LookupError): both must be refusals, not crashes.
        '<?xml version="1.0" encoding="UTF-7"?><testsuite><testcase name="a"/></testsuite>'.encode(
            "utf-7"
        ),
        b'<?xml version="1.0" encoding="x-planted-unknown"?><testsuite/>',
    ],
)
def test_malformed_junit_is_rejected_and_nothing_is_recorded(repo, tmp_path, text):
    with pytest.raises(validation_records.AdvisoryInputError):
        validation_records.ingest_advisory(repo, _verdict(), [_junit(tmp_path, "r.xml", text)])
    assert validation_records.advisory_records(repo) == []


def test_a_new_shard_count_retires_the_old_split_of_the_same_tree_and_key(repo, tmp_path):
    passing = _junit(tmp_path, "p.xml", PASSING)
    failing = _junit(tmp_path, "f.xml", FAILING)
    for index in (1, 2):  # an earlier run split stateful in two; shard 2 failed
        validation_records.ingest_advisory(
            repo,
            _verdict(
                shard={"index": index, "count": 2},
                outcome="pass" if index == 1 else "fail",
                exit_code=0 if index == 1 else 1,
            ),
            [passing if index == 1 else failing],
        )
    validation_records.ingest_advisory(repo, _verdict(key="docs", junit_expected=False), [])
    validation_records.ingest_advisory(
        repo, _verdict(tree="b" * 40, shard={"index": 1, "count": 2}), [passing]
    )
    assert validation_records.advisory_warning_lines(
        validation_records.advisory_records(repo, tree=TREE)
    )

    for index in (1, 2, 3, 4):  # re-run with four shards, all green
        validation_records.ingest_advisory(
            repo, _verdict(shard={"index": index, "count": 4}), [passing]
        )

    stored = validation_records.advisory_records(repo, tree=TREE)
    assert [(r["key"], r["shard"]["count"]) for r in stored] == [("docs", 1)] + [
        ("stateful", 4)
    ] * 4
    assert validation_records.advisory_warning_lines(stored) == []
    # Another tree, and another key of this tree, keep their records.
    assert len(validation_records.advisory_records(repo, tree="b" * 40)) == 1


def test_missing_report_and_unreadable_verdict_file_are_rejected(repo, tmp_path):
    with pytest.raises(validation_records.AdvisoryInputError):
        validation_records.ingest_advisory(repo, _verdict(), [tmp_path / "absent.xml"])
    bad = tmp_path / "verdict.json"
    bad.write_text("{not json")
    with pytest.raises(validation_records.AdvisoryInputError):
        validation_records.ingest_advisory(repo, bad, [])
    assert validation_records.advisory_records(repo) == []


def test_malformed_stored_files_are_skipped_on_read(repo, tmp_path):
    validation_records.ingest_advisory(repo, _verdict(), [_junit(tmp_path, "r.xml", PASSING)])
    folder = validation_records._validation_root(repo) / "advisory" / TREE
    (folder / "junk.json").write_text("{")
    (folder / "forged.json").write_text(json.dumps({"kind": "advisory", "schema": 1}))
    assert len(validation_records.advisory_records(repo, tree=TREE)) == 1


# ---- warning formatter ------------------------------------------------------------------------


def test_warning_lines_name_the_key_and_run_url_for_non_green_records_only(repo, tmp_path):
    validation_records.ingest_advisory(
        repo,
        _verdict(shard={"index": 2, "count": 3}, outcome="fail", exit_code=1),
        [_junit(tmp_path, "f.xml", FAILING)],
    )
    validation_records.ingest_advisory(
        repo, _verdict(key="docs"), [_junit(tmp_path, "p.xml", PASSING)]
    )

    lines = validation_records.advisory_warning_lines(
        validation_records.advisory_records(repo, tree=TREE)
    )

    assert lines == [
        "⚠ advisory stateful shard 2/3: FAIL (1 failed, 1 errors, 0 skipped of 3) — "
        f"{RUN_URL} (advisory only; gates ignore remote runs)"
    ]


def test_show_and_finish_warnings_cover_only_the_exact_tree(repo, tmp_path):
    entry = {"provider": "github", "org": "org", "repo": "repo", "prefix": "mr"}
    head_tree = validation_ledger.tree_of(entry, "HEAD")
    failing = _junit(tmp_path, "f.xml", FAILING)
    red = {"outcome": "fail", "exit_code": 1}
    validation_records.ingest_advisory(repo, _verdict(**red), [failing])  # another tree

    assert work_show.advisory_warnings(entry, "HEAD") == []
    validation_records.ingest_advisory(repo, _verdict(tree=head_tree, **red), [failing])
    [line] = work_show.advisory_warnings(entry, "HEAD")
    assert "advisory stateful: FAIL" in line and RUN_URL in line
    assert work_show.advisory_warnings(entry, "no-such-branch") == []
    assert work_show.advisory_warnings(entry, "") == []


# ---- gate isolation: one test per consumer ----------------------------------------------------


def _keys_cfg(entry: dict, *, accept_attested_green: bool = True) -> dict:
    return {
        "managed_repos": [entry],
        "work": {
            "validate": {"push-main": GATE_CMD},
            "gate": {
                "model": "keys",
                "push": {"accept_attested_green": accept_attested_green},
            },
            "attest": {
                "drift_check": "true",
                "keys": [
                    {"name": "docs", "cmd": "just docs"},
                    {"name": "unit", "cmd": "just unit"},
                ],
            },
        },
    }


def _use_config(path: Path, cfg: dict) -> None:
    """Point the config loader at ``cfg`` written as a real file (no loader patching)."""
    path.write_text(yaml.safe_dump(cfg))
    config_store.clear_load_cache()


@pytest.fixture
def keys_hive(repo, tmp_path, monkeypatch):
    """Hive ``mr`` on the keys model: ``docs`` is really green; ``unit`` has ONLY a green
    advisory record for the same exact tree."""
    entry = {"provider": "github", "org": "org", "repo": "repo", "prefix": "mr"}
    cfg = _keys_cfg(entry)
    monkeypatch.setenv("BH_CONFIG", str(tmp_path / "config.yaml"))
    _use_config(tmp_path / "config.yaml", cfg)
    sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    tree = validation_ledger.tree_of(entry, sha)
    validation_ledger.record(entry, sha, "just docs", 0, cfg=cfg)
    report = repo.parent / "unit.xml"
    report.write_text(PASSING)
    record = validation_records.ingest_advisory(
        registry.hive_dir(entry), _verdict(tree=tree, key="unit", sha=sha), [report]
    )
    assert record["outcome"] == "pass"
    return entry, cfg, sha, tree


def _really_green(keys_hive, cmd: str = "just unit") -> None:
    entry, cfg, sha, _tree = keys_hive
    validation_ledger.record(entry, sha, cmd, 0, cfg=cfg)


def test_ledger_reads_never_see_an_advisory_record(keys_hive):
    entry, cfg, _sha, tree = keys_hive
    unit = AttestKey("unit", "just unit")
    assert validation_ledger.key_verdict(entry, tree, unit, cfg=cfg).state == "absent"
    [record] = validation_records.advisory_records(registry.hive_dir(entry), tree=tree)
    assert not validation_records.is_completed_verdict(record)
    assert not validation_records.is_qualifying_green(record)


@pytest.mark.parametrize("phase", ["merge-main", "postland", "release", "push-main"])
def test_attested_green_still_requires_a_key_with_only_advisory_evidence(keys_hive, phase):
    entry, cfg, sha, _tree = keys_hive
    assert not selective_validation.attested_green(entry, cfg, sha, phase)
    _really_green(keys_hive)
    assert selective_validation.attested_green(entry, cfg, sha, phase)


def test_selective_validation_runs_the_advisory_key_and_reuses_only_the_real_verdict(keys_hive):
    """Covers both the selective gate and its exact-tree verdict reuse."""
    entry, cfg, sha, _tree = keys_hive
    ran = []

    def runner(cmd):
        ran.append(cmd)
        validation_ledger.record(entry, sha, cmd, 0, cfg=cfg)
        return 0

    rc = selective_validation.run(
        entry,
        cfg,
        base_rev=sha,
        head_rev=sha,
        repo_path=str(registry.hive_dir(entry)),
        runner=runner,
        full=True,
        phase="merge-main",
    )

    assert rc == 0
    assert ran == ["just unit"]  # docs: exact-tree reuse of the real verdict; unit: must run


def test_release_proof_still_requires_a_key_with_only_advisory_evidence(keys_hive):
    _entry, _cfg, sha, _tree = keys_hive
    ok, detail = release._check_release(sha, "mr", GATE_CMD, "refused")
    assert not ok, detail
    _really_green(keys_hive)
    ok, detail = release._check_release(sha, "mr", GATE_CMD, "refused")
    assert ok, detail


def test_push_hook_still_requires_a_key_with_only_advisory_evidence(keys_hive):
    _entry, _cfg, sha, _tree = keys_hive
    ok, detail = prepush.check_push_main(sha, hive_id="mr", gate_cmd=GATE_CMD)
    assert not ok, detail
    _really_green(keys_hive)
    ok, detail = prepush.check_push_main(sha, hive_id="mr", gate_cmd=GATE_CMD)
    assert ok, detail


def test_legacy_push_hook_ignores_advisory_records_for_the_gate_command(keys_hive, tmp_path):
    entry, _cfg, sha, _tree = keys_hive
    legacy = {"managed_repos": [entry], "work": {"validate": {"push-main": GATE_CMD}}}
    _use_config(tmp_path / "config.yaml", legacy)
    ok, detail = prepush.check_push_main(sha, hive_id="mr", gate_cmd=GATE_CMD)
    assert not ok, detail
    _really_green(keys_hive, GATE_CMD)
    ok, detail = prepush.check_push_main(sha, hive_id="mr", gate_cmd=GATE_CMD)
    assert ok, detail
