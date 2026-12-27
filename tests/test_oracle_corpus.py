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
from harness.isolation_port import isolation
from harness.oracle_errors import OracleError

pytestmark = pytest.mark.reads_repo(paths=["tests/oracle/**", "docs/schemas/wire/**", "git:*"])

FENCED = pytest.mark.skipif(
    not isolation.inside_fence(), reason="drives real bh/bd: fenced runs only"
)

#: One recording per bd release (bh-evydg6): the installed bd picks the corpus, so every test below
#: runs against the recording that matches the toolchain it runs under (stable 1.3.4, latest
#: 1.4.2; a 1.4.0 host keeps its own).
CORPUS = oco.corpus_for_installed_bd(oco.CORPUS_ROOT)
TEMPLATES = oco.TEMPLATES_ROOT
ALL_CORPORA = (
    oco.CORPUS_ROOT,
    oco.CORPUS_ROOT.with_name("corpus-bd-1.4.0"),
    oco.CORPUS_ROOT.with_name("corpus-bd-1.4.2"),
)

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

#: No error path of the M3 operations is unrecordable any more: every free-text refusal and the
#: click usage error is a declared ``refusal`` (bh-3pt7x8.3). ``bh --version`` has no catalog
#: operation; bh-ormz3p checks it directly.
#: The recorded refusals: (operation, case) -> (exit status, stderr PREFIX the command prints).
REFUSALS = {
    ("config.get", "missing-key"): (1, "✗ nope.key is not set\n"),
    ("config.set", "schema-violation"): (1, "✗ host document invalid at work.max_commits"),
    ("config.unset", "missing-key"): (1, "✗ nope.key is not set\n"),
    ("work.brief", "missing-bead"): (1, "✗ no such bead: fx-nope\n"),
    ("worktree.path", "no-managed-worktree"): (1, "✗ no managed worktree: "),
    ("work.issue", "usage-error-no-id"): (2, "Usage: bh work issue"),
    ("bd", "passthrough-disabled"): (1, "✗ `bh bd` passthrough is disabled"),
    # hive routing (bh-huzz9g): the registry's miss, an option after `bd`, another verb
    ("bd", "routed-unknown-hive"): (1, "✗ no hive matching 'nope' (hive_match=flexible)\n"),
    ("bd", "routed-unknown-triplet"): (1, "✗ no hive matching 'github/o/nope'"),
    ("bd", "routing-flag-after-bd"): (1, "✗ routing flags go before the subcommand"),
    ("work.list", "routing-refused"): (1, "✗ -a/--all and --hive only apply to `bh bd`"),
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
        cases = {n: _case(operation, n) for n in _entries(operation)}
        failing = [c for n, c in cases.items() if c.status != 0 and (operation, n) not in REFUSALS]
        assert failing, f"{operation} has no recorded error case"
        assert all(c.error_kind == kinds.BD_PASSTHROUGH for c in failing), operation
        assert all(c.stderr.strip() for c in failing), operation  # bd's own text, compared exactly


def test_a_missing_branch_is_recorded_as_work_show_prints_it():
    case = _case("work.show", "branch-not-found")
    assert case.status == 0 and "cannot compare wt/bead/issue/fx-nope" in case.stderr
    assert case.error_kind == kinds.NONE


def test_every_free_text_error_path_is_recorded_as_a_declared_refusal():
    for (operation, name), (status, prefix) in REFUSALS.items():
        case = _case(operation, name)
        assert case.error_kind == kinds.REFUSAL, (operation, name)
        assert (case.status, case.stderr.startswith(prefix)) == (status, True), (operation, name)
        entry = _entries(operation)[name]
        assert entry["stderr_compare"] == "exact"  # exact stderr: the message is the contract
    refusals = {(op, n) for op, n in _all_cases() if _case(op, n).error_kind == kinds.REFUSAL}
    assert refusals == set(REFUSALS)


def test_a_refusal_case_is_never_a_typed_token_or_a_bd_passthrough():
    for operation, name in REFUSALS:
        case = _case(operation, name)
        assert kinds.exception_kind(case.stderr) is None
        assert kinds.classify(case.status, case.stderr, refusal=True) == kinds.REFUSAL
        with pytest.raises(kinds.UnclassifiedError):  # not auto-detected: it must be declared
            kinds.classify(case.status, case.stderr)


def test_the_click_usage_error_is_recorded_as_printed():
    case = _case("work.issue", "usage-error-no-id")
    assert case.status == 2 and "Error" in case.stderr and "╭" in case.stderr


def test_the_bd_disabled_refusal_is_bh_text_not_a_bd_passthrough():
    case = _case("bd", "passthrough-disabled")
    assert case.error_kind == kinds.REFUSAL != kinds.BD_PASSTHROUGH


def test_no_typed_exception_loosening_is_needed_by_this_corpus():
    # every failure is a bd passthrough or a refusal (exact stderr); none relies on by-kind
    assert {c.error_kind for op, n in _all_cases() for c in [_case(op, n)]} <= {
        kinds.NONE,
        kinds.BD_PASSTHROUGH,
        kinds.REFUSAL,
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
    names = [n for n in _entries(operation) if (operation, n) not in REFUSALS]
    assert names
    for name in names:
        case = _case(operation, name)
        assert case.status == 0, f"{operation}/{name}: {case.stderr}"
        body = case.effects.split("\n", 1)[1]
        assert YAML(typ="safe").load(body) != seed, f"{operation}/{name}: effect is the seed"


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
        str(p.relative_to(root))
        for r in (*ALL_CORPORA, TEMPLATES)
        for p in r.rglob("*")
        if p.is_file()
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
        "BH_SKIP_SETUP_CHECK", "TZ", "LANG", isolation.FENCE_MARKER[0],
    }  # fmt: skip


_SECRET_SHAPES = re.compile(
    r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9]{20,}"
    r"|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[abp]-[A-Za-z0-9-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}"
)


class _Secret:
    """A host value whose repr, str and pickle-free display are redacted, so no frame, traceback
    or ``pytest -l`` listing can show it. Only ``found_in`` looks at the value."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def __repr__(self) -> str:
        return "<redacted>"

    __str__ = __repr__

    def found_in(self, text: str) -> bool:
        return self._value in text


def _host_pairs() -> list[tuple[str, _Secret]]:
    """(label, redacted value) pairs of host values a recording must not hold."""
    raw = [
        ("home directory", str(Path.home())),
        ("/home/bees", "/home/bees"),
        ("/data/bees", "/data/bees"),
        ("repository root", str(Path(__file__).resolve().parents[1])),
    ]
    raw += [
        (f"env {k}", v)
        for k, v in os.environ.items()
        if len(v) >= 8
        and re.search(r"TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE|CREDENTIAL|AUTH", k, re.I)
    ]
    return [(label, _Secret(value)) for label, value in raw]


def leak_report(files: list[Path], base: Path) -> list[str]:
    """``<file>: <label>`` for every host value (or credential-shaped text) found; never a value.

    Nothing in here may raise: an exception raised in this frame is shown with its locals by
    ``pytest -l``. A file that cannot be read or named is reported as a label instead, and the
    values are ``_Secret`` objects that print as ``<redacted>`` whatever shows them."""
    pairs = _host_pairs()
    found: list[str] = []
    for path in files:
        try:
            name = str(path.relative_to(base))
        except ValueError:
            name = path.name
        try:
            text = path.read_bytes().decode("utf-8", "replace")
        except OSError as exc:
            found.append(f"{name}: unreadable ({type(exc).__name__})")
            continue
        if _SECRET_SHAPES.search(text):
            found.append(f"{name}: credential-shaped text")
        found += [f"{name}: {label}" for label, value in pairs if value.found_in(text)]
    return found


def test_the_corpus_and_templates_hold_no_host_secret_path_or_token():
    files = [p for root in (*ALL_CORPORA, TEMPLATES) for p in root.rglob("*") if p.is_file()]
    assert len(files) > 100
    leaks = leak_report(files, CORPUS.parent)  # labels only: no value is in this frame
    assert not leaks, f"host values found (names only): {leaks}"


_PLANTED = "planted-secret-value-0123456789"


def test_the_real_leak_check_names_a_secret_without_printing_it(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANTED_TOKEN", _PLANTED)
    leaky = tmp_path / "leaky.txt"
    leaky.write_text(f"x {_PLANTED} y")
    report = leak_report([leaky], tmp_path)
    assert report == ["leaky.txt: env PLANTED_TOKEN"]
    assert _PLANTED not in str(report)


def test_a_failing_leak_check_prints_no_value_even_with_showlocals(tmp_path):
    """Runs pytest -l on a small failing case that uses the REAL helper, with a planted dummy."""
    import subprocess
    import sys

    case = tmp_path / "test_planted.py"
    case.write_text(
        "import os\n"
        "from pathlib import Path\n"
        "import test_oracle_corpus as t\n\n"
        "def test_leaks(tmp_path):\n"
        "    (tmp_path / 'f.txt').write_text('a ' + os.environ['PLANTED_TOKEN'] + ' b')\n"
        "    leaks = t.leak_report([tmp_path / 'f.txt'], tmp_path)\n"
        "    assert not leaks, f'host values found (names only): {leaks}'\n"
    )
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(Path(__file__).resolve().parent),
        "PLANTED_TOKEN": _PLANTED,
        "HOME": str(tmp_path),
        isolation.FENCE_MARKER[0]: os.environ.get(isolation.FENCE_MARKER[0], ""),
    }
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-l", "-p", "no:cacheprovider", "-p", "no:xdist",
         "-o", "addopts=", "--rootdir", str(tmp_path), str(case)],
        capture_output=True, text=True, env=env, cwd=tmp_path, check=False,
    )  # fmt: skip
    output = done.stdout + done.stderr
    assert done.returncode == 1 and "env PLANTED_TOKEN" in output  # it failed, showing the label
    assert _PLANTED not in output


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


@FENCED
def test_one_replay_of_many_operations_prints_each_operations_count_after_the_verdict(
    tmp_path, capsys
):
    """bh-pxwg1m: native_replay.rs replays every owned operation in ONE run and holds each to its
    own recorded count, from the ``replayed <operation>: N`` lines after the verdict."""
    corpus = tmp_path / "corpus"
    only = tuple(
        c
        for c in oco.CASES
        if (c.operation, c.name) in {("config.get", "int"), ("config.get", "string")}
        or (c.operation, c.name) == ("config.unset", "missing-key")
    )
    oco.record(["config.get", "config.unset"], corpus=corpus, cases=only, work_dir=tmp_path / "r")
    args = ["replay", "--corpus", str(corpus), "--templates", str(TEMPLATES), "-j", "2"]
    assert rn.main([*args, "--only", "config.get", "--only", "config.unset"]) == 0
    lines = capsys.readouterr().out.splitlines()
    verdict = next(i for i, line in enumerate(lines) if line == "ok: 3 cases checked")
    assert lines[verdict + 1 :] == ["replayed config.get: 2", "replayed config.unset: 1"]


@FENCED
def test_prewarmed_templates_are_the_ones_get_returns_and_a_failed_build_is_left_to_get(tmp_path):
    cache = oco.TemplateCache(TEMPLATES, scratch=tmp_path / "scratch")
    cache.prewarm(["config-host", "no-such-template"], jobs=2)
    built = cache.get("config-host")
    assert built == tmp_path / "scratch" / "config-host"
    assert (built / "config.yaml").is_file()
    assert not (tmp_path / "scratch" / "no-such-template").exists()
    with pytest.raises(oco.TemplateError):  # the failure surfaces through get, by name
        cache.get("no-such-template")
    assert oco.recorded_templates(CORPUS, ["config.get"]) == {
        oc.load_case(CORPUS / "config.get", n).fixture["template"] for n in _entries("config.get")
    }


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


# --- config bytes, tool versions, unrecorded paths (round 1 of the review) ---------------------


def test_config_set_and_unset_record_the_raw_file_bytes_not_parsed_yaml():
    for operation in MUTATING:
        for name in _entries(operation):
            case = _case(operation, name)
            assert case.fixture["effects"] == "config-bytes", f"{operation}/{name}"
            assert "effects:yaml-parsed" not in case.effects_loosenings
            assert set(case.effects_loosenings) == {"effects:scrub:<WORLD>"}
            assert case.effects.startswith("== host config.yaml ==\n")
    kept = _case("config.set", "int").effects
    assert (
        "# Fixture host config for the M3 oracle corpus" in kept
    )  # comments are part of the bytes
    assert "  review_gate: human   # planted" in kept  # and so is the inline one


def test_a_rejected_config_write_leaves_the_host_file_byte_identical():
    seed = (TEMPLATES / "config-host" / "config.yaml").read_text()
    for operation, name in (("config.set", "schema-violation"), ("config.unset", "missing-key")):
        case = _case(operation, name)
        assert case.fixture["effects"] == "config-bytes"
        assert case.effects == "== host config.yaml ==\n" + seed, f"{operation}/{name}"


def test_a_comment_dropping_or_key_reordering_config_write_fails_the_bytes_dump(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    config = world / "config.yaml"
    original = "# keep me\na: 1\nb:\n  c: 2  # inline\n"
    config.write_text(original)
    scrub = oco._scrub(world)
    raw = oco.config_bytes_dump(world, scrub)
    parsed = oco.effects_dumper("config", world, None)
    recorded_raw, recorded_parsed = raw(), parsed()
    for rewrite in (
        "a: 1\nb:\n  c: 2  # inline\n",
        "b:\n  c: 2  # inline\na: 1\n# keep me\n",
    ):
        config.write_text(rewrite)
        assert raw() != recorded_raw  # the bytes dump catches the port
    config.write_text("a: 1\nb:\n  c: 2\n")  # a port that drops every comment
    assert raw() != recorded_raw
    assert parsed() == recorded_parsed  # the parsed dump (config get) is blind to that
    config.write_text(original)
    assert raw() == recorded_raw


def test_the_bytes_dump_scrubs_the_world_path_and_declares_only_that(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    (world / "config.yaml").write_text(f"path: {world}/x\n")
    dumper = oco.config_bytes_dump(world, oco._scrub(world))
    assert "<WORLD>/x" in dumper() and str(world) not in dumper()
    assert set(dumper.loosenings) == {"effects:scrub:<WORLD>"}


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("bd: bd version 1.3.4 (7ef2fd05e)", "corpus"),
        ("bd: bd version 1.4.0 (98652e20e)", "corpus-bd-1.4.0"),
        ("bd: bd version 1.4.1 (abcdef)", "corpus"),  # no recording: the tools check names it
        ("bd: bd version 1.4.2 (581c4b783)", "corpus-bd-1.4.2"),
        ("bd: bd version 1.4.0-rc.1", "corpus"),
        ("bd: bd version 1.4.0 (dev)", "corpus-bd-1.4.0"),  # the tag is what selects it
        ("bd: garbage", "corpus"),
    ],
)
def test_the_installed_bd_selects_its_recording(line, expected):
    assert oco.corpus_for_installed_bd(oco.CORPUS_ROOT, line).name == expected


@pytest.mark.parametrize(
    ("name", "bd"),
    [
        ("corpus", "1.3.4"),
        ("corpus-bd-1.4.0", "1.4.0"),
        ("corpus-bd-1.4.2", "1.4.2"),
    ],
)
def test_each_toolchains_bd_has_a_complete_recording_that_verifies(name, bd):
    """The oracle drift check must be green with the stable bd and with the latest bd, so each
    has its own digest-checked recording of the same cases, tagged with its own bd."""
    folder = oco.CORPUS_ROOT.with_name(name)
    report = oc.verify_corpus(folder)
    assert report.ok, report.summary()
    assert report.checked == len(oco.CASES)
    for operation in sorted(os.listdir(folder)):
        for case in json.loads((folder / operation / oc.CASES_FILE).read_text())["cases"].values():
            assert f"bd: bd version {bd} (" in case["fixture"]["tools"], (operation, name)


def test_every_case_records_the_tool_versions_it_was_recorded_with():
    installed = oco.tool_versions()
    assert installed.startswith("bd: ") and "; git: " in installed
    for operation, name in _all_cases():
        assert _case(operation, name).fixture["tools"] == installed, (
            f"{operation}/{name}: bd/git changed since the recording; re-record"
        )


def test_a_tool_version_change_fails_the_case_by_name_not_as_drift(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(oco, "tool_versions", lambda: "bd: bd version 9.9.9; git: git version 9")
    factory = _factory(CORPUS)
    with pytest.raises(oco.TemplateError, match="tool versions changed since the recording"):
        factory(tmp_path / "case", "config.get", "int")
    # and through the drift CLI: a failed check that names the tools, with no DRIFT verdict
    owners = tmp_path / "owners.json"
    owners.write_text(json.dumps({"native": ["config.get"], "python_audit": {}}))
    code = rn.main(["drift", "--corpus", str(CORPUS), "--owners", str(owners), "-j", "1"])
    out = capsys.readouterr().out
    assert code == 1 and "tool versions changed since the recording" in out
    assert "DRIFT" not in out


@pytest.mark.parametrize(
    "target",
    [
        "FIXED_DATE",
        "_BEAD_BRANCH",
        "hive_main",
        "load_spec",
        "build_case_fixture",
        "copy_template",
        "TemplateCache.get",
    ],
)
def test_the_builder_digest_follows_everything_the_world_is_built_from(monkeypatch, target):
    before = oco.builder_digest()
    assert before == oco.builder_digest()
    if target in ("FIXED_DATE", "_BEAD_BRANCH"):
        monkeypatch.setattr(oco, target, "changed")
    elif target == "copy_template":
        monkeypatch.setattr(oco.rn, "copy_template", lambda *a, **k: None)
    elif target == "TemplateCache.get":
        monkeypatch.setattr(oco.TemplateCache, "get", lambda self, name: None)
    else:
        monkeypatch.setattr(oco, target, lambda *a, **k: None)  # a different function body
    assert oco.builder_digest() != before, target


@FENCED
def test_recorded_refusals_print_what_this_table_says(tmp_path):
    """The table cannot go stale: each refusal is run for real in its recorded fixture."""
    cache = oco.TemplateCache(TEMPLATES)
    specs = {(c.operation, c.name): c for c in oco.CASES}
    for index, ((operation, name), (status, prefix)) in enumerate(REFUSALS.items()):
        spec = specs[(operation, name)]
        built = oco.build_case_fixture(
            tmp_path / f"{index:02d}",
            cache.get(spec.template),
            oco.load_spec(TEMPLATES, spec.template),
            cwd=spec.cwd,
            effects="none",
            argv0=rn._default_argv0(),
        )
        result = built.fixture.runner(list(spec.args))
        assert (result.status, result.stderr.startswith(prefix)) == (status, True), name
        assert spec.refusal
        assert kinds.classify(result.status, result.stderr, refusal=True) == kinds.REFUSAL


def test_unreadable_and_odd_files_in_the_scan_never_print_a_value(tmp_path, monkeypatch):
    """pytest -l, under a minimal explicit environment (no inherited variable), on a scan that holds
    a non-UTF-8 file, a mode-000 file, a directory, a missing file and one outside the base, next to
    a planted dummy: each is a label, and no value is shown."""
    monkeypatch.setenv("PLANTED_TOKEN", _PLANTED)
    assert _PLANTED not in repr(_host_pairs()) + str(_host_pairs())  # the holder is redacted
    import subprocess
    import sys

    case = tmp_path / "test_planted_bytes.py"
    case.write_text(
        "import os\n"
        "from pathlib import Path\n"
        "import test_oracle_corpus as t\n\n"
        "def test_leaks(tmp_path):\n"
        "    (tmp_path / 'bad.bin').write_bytes(b'\\xff\\xfe\\x00 not utf-8 \\x80')\n"
        "    locked = tmp_path / 'locked.txt'\n"
        "    locked.write_text('x')\n"
        "    locked.chmod(0)\n"
        "    (tmp_path / 'adir').mkdir()\n"
        "    (tmp_path / 'f.txt').write_text('a ' + os.environ['PLANTED_TOKEN'] + ' b')\n"
        "    files = [tmp_path / 'bad.bin', tmp_path / 'f.txt', locked, tmp_path / 'adir',\n"
        "             tmp_path / 'missing.txt', Path('/etc/hostname')]\n"
        "    leaks = t.leak_report(files, tmp_path)\n"
        "    assert not leaks, f'host values found (names only): {leaks}'\n"
    )
    env = {
        "PATH": "/usr/bin:/bin:" + str(Path(sys.executable).parent),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(Path(__file__).resolve().parent),
        "PLANTED_TOKEN": _PLANTED,
    }
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-l", "-p", "no:cacheprovider", "-p", "no:xdist",
         "-o", "addopts=", "--rootdir", str(tmp_path), str(case)],
        capture_output=True, text=True, env=env, cwd=tmp_path, check=False,
    )  # fmt: skip
    output = done.stdout + done.stderr
    assert done.returncode == 1 and "f.txt: env PLANTED_TOKEN" in output
    assert "bad.bin" not in output.split("host values found")[1]  # the odd file is just not a leak
    for label in ("adir: unreadable (IsADirectoryError)", "missing.txt: unreadable (FileNotFound"):
        assert label in output
    if os.geteuid() != 0:  # root reads a mode-000 file
        assert "locked.txt: unreadable (PermissionError)" in output
    assert "<redacted>" in output or _PLANTED not in output
    assert _PLANTED not in output
