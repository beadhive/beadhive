"""The M3 oracle corpus (bh-m53a0u): what is recorded, that it replays, and that it is safe.

Offline cases read the checked-in corpus (digests, inventory, secrets). The FENCED cases run the
real ``bh`` and replay the whole corpus, so they only run inside ``scripts/hermetic.sh``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from harness import oracle_cases as oc
from harness import oracle_corpus as oco
from harness import oracle_kinds as kinds
from harness import oracle_runner as rn
from harness.oracle_errors import OracleError

FENCED = pytest.mark.skipif(
    os.environ.get("BH_HERMETIC_FENCE") != "1", reason="drives real bh/bd: fenced runs only"
)

CORPUS = oco.CORPUS_ROOT
TEMPLATES = oco.TEMPLATES_ROOT

#: The M3 commands (epic bh-3p67sy) that have a catalog operation, by operation. ``--version`` is
#: not one: the catalog excludes the root callback (see UNRECORDED below).
M3_OPERATIONS = (
    "bd",
    "config.get",
    "config.set",
    "config.unset",
    "hive.context",
    "work.brief",
    "work.issue",
    "work.list",
    "work.ready",
    "work.show",
    "worktree.path",
)
#: Operations whose failures print bd's own text (declared bd-passthrough, stderr compared exactly).
PASSTHROUGH = ("bd", "work.issue", "work.list", "work.ready")
MUTATING = ("config.set", "config.unset")

#: Error paths that CANNOT be recorded today, each with the stderr the command really prints and
#: the exit status. ``test_unrecorded_error_paths_really_have_no_error_kind`` proves every one is
#: refused by ``oracle_kinds.classify`` (no ``✗ <Type>:`` token, not a bd passthrough), so the list
#: cannot go stale without a failing test. They need a declared ``refusal`` kind (their own bead).
UNRECORDED_ERRORS = {
    "config.get: missing key": (1, "✗ nope.key is not set\n"),
    "config.set: schema violation": (
        1,
        "✗ host document invalid at work.max_commits: schema_type\n",
    ),
    "config.unset: missing key": (1, "✗ nope.key is not set\n"),
    "work.brief: missing bead": (1, "✗ no such bead: fx-nope\n"),
    "worktree.path: no managed worktree": (1, "✗ no managed worktree: /x/worktrees/a/b/c/fx-aaa\n"),
    "click usage error (any verb)": (2, "Usage: bh work issue [OPTIONS] <id>\nError: Missing\n"),
    "bd passthrough disabled": (1, "✗ `bh bd` passthrough is disabled (default off)\n"),
}


def _entries(operation: str) -> dict[str, dict]:
    return json.loads((CORPUS / operation / oc.CASES_FILE).read_text())["cases"]


def _case(operation: str, name: str) -> oc.Case:
    return oc.load_case(CORPUS / operation, name)


def _all_cases() -> list[tuple[str, str]]:
    return [(op, name) for op in sorted(os.listdir(CORPUS)) for name in sorted(_entries(op))]


# --- the corpus as checked in (offline) --------------------------------------------------------


def test_the_checked_in_corpus_verifies_by_digest():
    report = oc.verify_corpus(CORPUS)
    assert report.ok, report.summary()
    assert report.checked == len(oco.CASES)


def test_the_corpus_is_exactly_what_the_record_command_declares():
    declared = {(c.operation, c.name) for c in oco.CASES}
    assert len(declared) == len(oco.CASES), "duplicate (operation, case) in CASES"
    assert set(_all_cases()) == declared


def test_every_m3_operation_has_cases_and_a_success():
    for operation in M3_OPERATIONS:
        cases = [_case(operation, n) for n in _entries(operation)]
        assert cases, operation
        assert any(c.status == 0 for c in cases), f"{operation} has no recorded success"


def test_a_recordable_error_path_is_recorded_for_every_passthrough_operation():
    for operation in PASSTHROUGH:
        failures = [_case(operation, n) for n in _entries(operation)]
        failing = [c for c in failures if c.status != 0]
        assert failing, f"{operation} has no recorded error case"
        assert all(c.error_kind == kinds.BD_PASSTHROUGH for c in failing), operation
        assert all(c.stderr.strip() for c in failing), operation  # bd's own text, compared exactly


def test_a_missing_branch_is_recorded_as_work_show_prints_it():
    case = _case("work.show", "branch-not-found")
    assert case.status == 0 and "cannot compare wt/bead/issue/fx-nope" in case.stderr
    assert case.error_kind == kinds.NONE


def test_unrecorded_error_paths_really_have_no_error_kind():
    for path, (status, stderr) in UNRECORDED_ERRORS.items():
        with pytest.raises(kinds.UnclassifiedError):
            kinds.classify(status, stderr)
        assert path  # the label is the documentation


def test_no_typed_exception_loosening_is_needed_by_this_corpus():
    # every failure is a bd passthrough (exact stderr); nothing relies on errors-by-kind
    assert {c.error_kind for op, n in _all_cases() for c in [_case(op, n)]} <= {
        kinds.NONE,
        kinds.BD_PASSTHROUGH,
    }


def test_the_session_start_hook_output_is_non_empty_json_and_empty_outside_a_hive():
    hook = _case("hive.context", "hook-json-in-hive")
    assert hook.status == 0
    payload = json.loads(hook.stdout)
    assert payload["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "AGF" in payload["hookSpecificOutput"]["additionalContext"]
    assert "fx" in payload["hookSpecificOutput"]["additionalContext"]
    outside = _case("hive.context", "hook-json-outside-a-hive")
    assert (outside.status, outside.stdout, outside.stderr) == (0, "", "")


@pytest.mark.parametrize("operation", MUTATING)
def test_a_mutating_operation_records_its_effect_on_the_host_config(operation):
    from ruamel.yaml import YAML

    seed = YAML(typ="safe").load((TEMPLATES / "config-host" / "config.yaml").read_text())
    names = _entries(operation)
    assert names
    for name in names:
        case = _case(operation, name)
        assert case.status == 0, f"{operation}/{name}: {case.stderr}"
        assert "effects:yaml-parsed" in case.effects_loosenings
        host = json.loads(case.effects)["host"]
        assert "!absent" not in host
        assert host != seed, f"{operation}/{name}: the recorded effect is the unchanged seed"


def test_every_case_records_its_fixture_and_the_template_has_not_changed():
    for operation, name in _all_cases():
        recorded = _case(operation, name).fixture
        assert set(recorded) == set(oco.FIXTURE_KEYS), f"{operation}/{name}"
        assert recorded["digest"] == oco.template_digest(TEMPLATES, recorded["template"]), (
            f"{operation}/{name}: template {recorded['template']} changed; re-record"
        )
        assert recorded["cwd"] in oco.CWDS and recorded["effects"] in oco.EFFECTS


def test_the_template_is_covered_by_the_case_digest(tmp_path):
    folder = tmp_path / "corpus" / "config.get"
    shutil.copytree(CORPUS / "config.get", folder)
    name = "int"  # recorded under config-host
    assert _case("config.get", name).fixture["template"] == "config-host"
    assert oc.verify_folder(folder).ok
    index = json.loads((folder / oc.CASES_FILE).read_text())
    index["cases"][name]["fixture"]["template"] = "hive-fx"
    (folder / oc.CASES_FILE).write_text(json.dumps(index, indent=2, sort_keys=True))
    report = oc.verify_folder(folder)
    assert not report.ok and any("digest mismatch" in p for p in report.problems)


def test_a_malformed_fixture_entry_fails_verification(tmp_path):
    folder = tmp_path / "config.get"
    shutil.copytree(CORPUS / "config.get", folder)
    name = sorted(_entries("config.get"))[0]
    index = json.loads((folder / oc.CASES_FILE).read_text())
    index["cases"][name]["fixture"] = {"template": "config-host"}
    (folder / oc.CASES_FILE).write_text(json.dumps(index))
    assert any("fixture" in p for p in oc.verify_folder(folder).problems)


def test_template_digest_changes_with_a_seed_and_refuses_an_unknown_template(tmp_path):
    copy = tmp_path / "templates"
    shutil.copytree(TEMPLATES, copy)
    before = oco.template_digest(copy, "config-host")
    assert before == oco.template_digest(TEMPLATES, "config-host")
    with (copy / "config-host" / "config.yaml").open("a") as stream:
        stream.write("extra: 1\n")
    assert oco.template_digest(copy, "config-host") != before
    with pytest.raises(OracleError, match="not a folder"):
        oco.template_digest(copy, "no-such-template")


def test_no_corpus_or_template_file_is_git_ignored():
    """A git-ignored seed (``*.jsonl`` is) would pass here and be missing from a clean checkout."""
    import subprocess

    root = Path(__file__).resolve().parents[1]
    if subprocess.run(["git", "-C", str(root), "rev-parse"], capture_output=True).returncode:
        pytest.skip("not a git checkout")
    files = [
        str(p.relative_to(root)) for r in (CORPUS, TEMPLATES) for p in r.rglob("*") if p.is_file()
    ]
    done = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "--stdin"],
        input="\n".join(files),
        capture_output=True,
        text=True,
    )
    assert done.stdout.strip() == "", f"git-ignored: {done.stdout.split()}"


def test_the_world_environment_is_built_from_scratch(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "x" * 30)
    monkeypatch.setenv("BEADS_DIR", "/real/beads")
    monkeypatch.setenv("BH_HQ", "https://hq.example.invalid")
    env = oco.world_env(tmp_path / "world")
    assert "GITHUB_TOKEN" not in env and "BEADS_DIR" not in env and "BH_HQ" not in env
    paths = {k: v for k, v in env.items() if k in ("HOME", "TMPDIR", "BH_HOME", "BH_CONFIG")}
    assert all(v.startswith(str(tmp_path / "world")) for v in paths.values())
    assert set(env) <= {
        "PATH", "HOME", "XDG_CONFIG_HOME", "TMPDIR", "BH_HOME", "BH_CONFIG", "BH_WORKTREES",
        "GIT_WORKSPACE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "PAGER", "GIT_PAGER",
        "GIT_TERMINAL_PROMPT", "BD_NON_INTERACTIVE", "BD_DISABLE_METRICS", "NO_COLOR",
        "BH_SKIP_SETUP_CHECK", "TZ", "LANG", "BH_HERMETIC_FENCE",
    }  # fmt: skip


_SECRET_SHAPES = re.compile(
    r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9]{20,}"
    r"|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[abp]-[A-Za-z0-9-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}"
)


def test_the_corpus_and_templates_hold_no_host_secret_path_or_token():
    needles = [
        str(Path.home()),
        "/home/bees",
        "/data/bees",
        str(Path(__file__).resolve().parents[1]),
    ]
    needles += [
        v
        for k, v in os.environ.items()
        if len(v) >= 8
        and re.search(r"TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE|CREDENTIAL|AUTH", k, re.I)
    ]
    files = [p for root in (CORPUS, TEMPLATES) for p in root.rglob("*") if p.is_file()]
    assert len(files) > 100
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not _SECRET_SHAPES.search(text), f"{path}: looks like a credential"
        for needle in needles:
            assert needle not in text, f"{path} contains a host value"


def test_every_planted_value_is_a_fixture_value():
    for root in (TEMPLATES,):
        text = "".join(p.read_text() for p in sorted(root.rglob("*")) if p.is_file())
        assert "example.invalid" in text and "00000000-0000-4000-8000-00000000f1c5" in text


# --- the factory and the CLI (fenced: real bh) -------------------------------------------------


def _factory(corpus: Path, templates: Path = TEMPLATES):
    return oco.corpus_fixture_factory(corpus, templates, rn._default_argv0())


@FENCED
@pytest.mark.integration
def test_the_whole_corpus_replays_at_100_percent_against_the_python_payload(tmp_path):
    result = rn.replay_parallel(CORPUS, _factory(CORPUS), jobs=2, work_dir=tmp_path / "run")
    assert result.report.ok, result.report.summary()
    assert result.report.checked == len(oco.CASES)
    assert result.report.flag_names, "a replay with loosenings must name them on the first line"
    assert result.report.summary().startswith("FLAGGED[")


@FENCED
def test_every_case_runs_in_its_own_world_with_every_root_claimed(tmp_path):
    seen = []
    base = _factory(CORPUS)

    def factory(case_dir, operation, name):
        fixture = base(case_dir, operation, name)
        seen.append((case_dir, dict(fixture.roots)))
        return fixture

    rn.replay_parallel(CORPUS, factory, jobs=2, operations=["config.get"], work_dir=tmp_path / "w")
    assert len(seen) == len(_entries("config.get"))
    for case_dir, roots in seen:
        assert {"bh_home", "home", "tmp", "worktrees", "workspace", "config"} <= set(roots)
        assert all(Path(p).resolve().is_relative_to(case_dir.resolve()) for p in roots.values())
    assert len({d for d, _ in seen}) == len(seen)


@FENCED
def test_a_case_in_a_non_default_template_is_not_drift_when_the_cli_picks_it_per_operation(
    tmp_path, capsys
):
    """The S5 defect: a case recorded under a non-empty config reported DRIFT with one global
    template. Here the case is recorded under ``config-host`` (work.max_commits = 4) and replayed
    through ``main`` with no ``--template`` at all."""
    corpus = tmp_path / "corpus"
    only = tuple(c for c in oco.CASES if c.operation == "config.get" and c.name == "int")
    oco.record(["config.get"], corpus=corpus, cases=only, work_dir=tmp_path / "rec")
    assert _case_stdout(corpus, "config.get", "int") == "4\n"
    owners = tmp_path / "owners.json"
    owners.write_text(json.dumps({"native": ["config.get"], "python_audit": {}}))
    base = ["drift", "--corpus", str(corpus), "--owners", str(owners), "-j", "1"]
    assert rn.main([*base, "--templates", str(TEMPLATES)]) == 0
    assert "ok: 1 cases checked" in capsys.readouterr().out
    # the old behaviour, for contrast: the same case in a case-less default world is real drift
    plain = rn.replay_parallel(corpus, rn.config_fixture_factory(rn._default_argv0()), jobs=1)
    assert not plain.report.ok


def _case_stdout(corpus: Path, operation: str, name: str) -> str:
    return oc.load_case(corpus / operation, name).stdout


@FENCED
def test_a_template_edited_after_the_recording_fails_the_case_by_name(tmp_path, capsys):
    corpus = tmp_path / "corpus"
    only = tuple(c for c in oco.CASES if c.operation == "config.get" and c.name == "int")
    oco.record(["config.get"], corpus=corpus, cases=only, work_dir=tmp_path / "rec")
    edited = tmp_path / "templates"
    shutil.copytree(TEMPLATES, edited)
    (edited / "config-host" / "config.yaml").write_text(
        "schema_version: 1\nwork:\n  max_commits: 5\n"
    )
    owners = tmp_path / "owners.json"
    owners.write_text(json.dumps({"native": ["config.get"], "python_audit": {}}))
    code = rn.main(
        ["drift", "--corpus", str(corpus), "--owners", str(owners), "--templates", str(edited)]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "fixture template 'config-host' changed since the recording" in out
    assert "DRIFT" not in out  # a changed template is a failed check, not drift
