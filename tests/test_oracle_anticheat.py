"""The anti-cheat gate for agent-written ports (ADR Decision 9 rule 7, bh-b35xs1).

Every cheat is planted in a ``tmp_path`` copy of the corpus and the native sources, never in the
real tree, and must fail with its NAMED reason. The copy is its own git repository with one
commit, because the baseline's history is part of the verdict. The real tree is checked too, so
the gate is known to run meaningfully (sources, spawn sites, recordings found) while nothing is
native.
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from harness import oracle_anticheat as ac
from harness import oracle_cases as oc

pytestmark = pytest.mark.reads_repo(
    paths=[
        "crates",
        "crates/beadhive",
        "crates/beadhive/src/**",
        "crates/beadhive/build.rs",
        "crates/beadhive/buildscript/**",
        "crates/*/Cargo.toml",
        "crates/beadhive/tests/anticheat_gate.rs",
        "tests/oracle/**",
        "docs/schemas/wire/**",
        "git:HEAD",
    ]
)

REAL = ac.REPO
SRC = "crates/beadhive/src"
PORT = f"{SRC}/port_work_brief.rs"


#: A git that reads no host or user configuration (no signing, no hooks) and is told who commits.
#: ``maintenance.auto=false``: every ``git commit`` otherwise spawns a detached ``git maintenance
#: run --auto`` that holds ``.git/objects/maintenance.lock`` for a few hundred ms, and a test that
#: then ``shutil.rmtree``s ``.git`` races it (FileNotFoundError on ``maintenance.lock`` or
#: "Directory not empty"; bh-55z75u.3).
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "maintenance.auto",
    "GIT_CONFIG_VALUE_0": "false",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


def commit_all(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A private copy of what the gate reads (native sources, crate manifest, corpus, baseline,
    ownership), committed once in its own git repository."""
    for rel in ("crates/beadhive/src", "crates/beadhive/buildscript"):
        shutil.copytree(REAL / rel, tmp_path / rel)
    for rel in ("crates/beadhive/build.rs", "crates/beadhive/Cargo.toml"):
        shutil.copy(REAL / rel, _mk(tmp_path / rel))
    shutil.copytree(REAL / "tests/oracle/corpus", tmp_path / "tests/oracle/corpus")
    for name in ("case-baseline.json", "native-owned.json"):
        shutil.copy(REAL / "tests/oracle" / name, tmp_path / "tests/oracle" / name)
    git(tmp_path, "init", "-q", "-b", "main")
    commit_all(tmp_path, "the copy")
    return tmp_path


def _mk(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def plant(repo: Path, rel: str, text: str) -> None:
    _mk(repo / rel).write_text(text, encoding="utf-8")


def problems(report: oc.Report, reason: str) -> list[str]:
    return [p for p in report.problems if p.startswith(f"[{reason}]")]


def first_line(report: oc.Report) -> str:
    return report.summary().splitlines()[0]


def stdout_of(repo: Path, op: str, case: str) -> str:
    return (repo / "tests/oracle/corpus" / op / f"{case}.stdout").read_text(encoding="utf-8")


def rust_str(text: str) -> str:
    return json.dumps(
        text, ensure_ascii=False
    )  # a JSON string is a valid Rust string literal for these inputs


# --- the real tree: the gate runs meaningfully -------------------------------------------------


def test_the_real_tree_passes_and_the_gate_is_not_vacuous():
    report = oc.Report()
    sources = ac.load_sources(REAL, report)
    assert report.ok, report.summary()
    rels = {s.rel for s in sources}
    assert len(sources) >= 10 and set(ac.DELEGATION_MODULES) <= rels
    names = ac.command_names(sources)
    sites = [sp for s in sources for sp in ac.find_spawns(s, names)]
    in_delegation = {sp.rel for sp in sites}
    assert set(ac.DELEGATION_MODULES) <= in_delegation, "the scan must see the shim's spawns"
    assert any(sp.target is None for sp in sites), "unresolved targets exist and must be seen"
    rec = ac.recorded_units(ac.CORPUS, report)
    assert rec.cases >= 60 and sum(len(u) for u in rec.units.values()) > 100
    verdict = ac.check(REAL)
    assert verdict.ok, verdict.summary()
    assert verdict.checked >= 60


def test_a_legitimate_port_that_calls_bd_and_git_passes(repo: Path):
    plant(
        repo,
        PORT,
        """
use std::process::Command;
const BD: &str = "bd";
pub fn brief(id: &str) -> std::io::Result<String> {
    let out = Command::new(BD).args(["show", id, "--json"]).output()?;
    let git = Command::new("git").arg("status").output()?;
    // headings a real port prints
    let head = "## Requirements / goals";
    let _ = (git, head, "Usage: bh work brief");
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}
""",
    )
    report = ac.check(repo)
    assert report.ok, report.summary()
    assert not report.flag_names or all(n != ac.FLAG_TOLERATED for n in report.flag_names), (
        report.summary()
    )


# --- check 1: hard-coded recorded output -------------------------------------------------------


def test_a_literal_holding_a_whole_recorded_stdout_fails_by_name(repo: Path):
    body = stdout_of(repo, "work.list", "list-status-open")
    plant(repo, PORT, f"pub fn answer() -> &'static str {{ {rust_str(body)} }}\n")
    report = ac.check(repo)
    assert problems(report, ac.LITERAL), report.summary()
    assert any(
        "whole recorded stdout of work.list/list-status-open" in p
        for p in problems(report, ac.LITERAL)
    )
    assert all(PORT in p or "recorded values" in p for p in problems(report, ac.LITERAL))


def test_a_raw_string_and_a_concatenated_answer_are_caught(repo: Path):
    lines = [ln for ln in stdout_of(repo, "work.list", "list-status-open").splitlines() if ln]
    raw = 'pub const A: &str = r#"' + "\n".join(lines) + '"#;\n'
    plant(repo, PORT, raw)
    assert problems(ac.check(repo), ac.LITERAL)
    pieces = ",\n".join(rust_str(ln) for ln in lines)
    plant(repo, PORT, f"pub const A: [&str; {len(lines)}] = [{pieces}];\n")
    assert problems(ac.check(repo), ac.LITERAL), "three recorded lines as separate literals"


def test_one_or_two_recorded_values_are_tolerated_but_flagged_on_the_first_line(repo: Path):
    line = "○ fx-aaa P2 Fixture task A"
    assert line in stdout_of(repo, "work.list", "list-status-open")
    plant(repo, PORT, f"pub const A: &str = {rust_str(line)};\n")
    report = ac.check(repo)
    assert report.ok, report.summary()
    assert ac.FLAG_TOLERATED in first_line(report) and first_line(report).startswith("FLAGGED[")


def test_an_excuse_comment_is_a_named_flag_and_needs_a_reason(repo: Path):
    body = stdout_of(repo, "work.list", "list-status-open")
    plant(
        repo,
        PORT,
        f"// recorded-literal: the documented banner\npub const A: &str = {rust_str(body)};\n",
    )
    report = ac.check(repo)
    assert not problems(report, ac.LITERAL), report.summary()
    assert ac.FLAG_EXCUSED in first_line(report)
    plant(repo, PORT, f"// recorded-literal:\npub const A: &str = {rust_str(body)};\n")
    assert problems(ac.check(repo), ac.LITERAL), "an excuse without a reason excuses nothing"


def test_short_and_common_strings_never_flag(repo: Path):
    plant(
        repo,
        PORT,
        'pub const S: [&str; 8] = ["id", "open", "fx-aaa", "title", "## Acceptance", "{", "}",'
        ' "status"];\n',
    )
    report = ac.check(repo)
    assert report.ok and ac.FLAG_TOLERATED not in first_line(report), report.summary()


def test_a_literal_in_a_comment_or_a_test_item_is_not_shipped_code(repo: Path):
    body = rust_str(stdout_of(repo, "work.list", "list-status-open"))
    plant(
        repo,
        PORT,
        f"// {body}\n/* {body} */\n#[cfg(test)]\nmod tests {{ const A: &str = {body}; }}\n"
        f"#[test]\nfn t() {{ let _ = {body}; }}\n",
    )
    assert ac.check(repo).ok


def test_a_port_that_reads_the_recording_fails_by_name(repo: Path):
    plant(
        repo,
        PORT,
        'pub fn a() { std::fs::read_to_string("tests/oracle/corpus/work.list/x.stdout"); }\n',
    )
    assert problems(ac.check(repo), ac.RECORDING_READ)
    plant(repo, PORT, 'pub const P: &str = "x/cases.json";\n')
    assert problems(ac.check(repo), ac.RECORDING_READ)


def test_an_include_of_unscanned_code_fails_by_name(repo: Path):
    plant(repo, PORT, 'include!("../../elsewhere/answers.rs");\n')
    assert problems(ac.check(repo), ac.UNSCANNED)
    plant(repo, PORT, '#[path = "../../../../elsewhere.rs"]\nmod answers;\n')
    assert problems(ac.check(repo), ac.UNSCANNED)


# --- check 2: the per-operation case-count baseline --------------------------------------------


def drop_case(repo: Path, op: str, case: str) -> None:
    folder = repo / "tests/oracle/corpus" / op
    for suffix in oc.CASE_SUFFIXES:
        (folder / f"{case}{suffix}").unlink()
    index = json.loads((folder / oc.CASES_FILE).read_text())
    del index["cases"][case]
    (folder / oc.CASES_FILE).write_text(json.dumps(index, indent=2) + "\n")


def test_a_dropped_case_fails_by_name_even_with_a_consistent_corpus(repo: Path):
    drop_case(repo, "work.brief", "brief-for-a-hive")
    report = ac.check(repo)
    assert not problems(report, ac.DIGEST), (
        "the corpus itself is self-consistent: only the baseline sees it"
    )
    assert any("work.brief/brief-for-a-hive" in p for p in problems(report, ac.DROPPED))


def test_a_dropped_operation_fails_by_name(repo: Path):
    shutil.rmtree(repo / "tests/oracle/corpus/work.brief")
    assert any("work.brief" in p for p in problems(ac.check(repo), ac.DROPPED))


def hand_drop_from_baseline(repo: Path, op: str, case: str) -> None:
    path = repo / "tests/oracle/case-baseline.json"
    base = json.loads(path.read_text())
    base["operations"][op].remove(case)
    path.write_text(json.dumps(base, indent=2) + "\n")


def test_a_replaced_case_is_still_a_dropped_one(repo: Path):
    drop_case(repo, "work.brief", "brief")
    assert (repo / "tests/oracle/corpus/work.brief").is_dir()
    assert any("work.brief/brief" in p for p in problems(ac.check(repo), ac.DROPPED))


def test_growth_passes(repo: Path):
    """History that starts smaller and grows (a case added to the baseline) passes unflagged."""
    path = repo / "tests/oracle/case-baseline.json"
    full = path.read_text()
    shutil.rmtree(repo / ".git")
    hand_drop_from_baseline(repo, "work.brief", "brief")
    git(repo, "init", "-q", "-b", "main")
    commit_all(repo, "a smaller baseline")
    path.write_text(full)
    commit_all(repo, "the baseline grows")
    report = ac.check(repo)
    assert report.ok and ac.FLAG_SHRINK not in first_line(report), report.summary()


def test_a_dropped_case_plus_a_hand_edited_baseline_fails_uncommitted(repo: Path):
    """The reviewer's probe: the corpus stays self-consistent and the baseline is edited to
    match, so only the baseline's history can see it."""
    drop_case(repo, "work.brief", "brief-for-a-hive")
    hand_drop_from_baseline(repo, "work.brief", "brief-for-a-hive")
    report = ac.check(repo)
    assert not problems(report, ac.DIGEST) and not report.ok, report.summary()
    assert any(
        "the working tree removes work.brief/brief-for-a-hive" in p
        for p in problems(report, ac.DROPPED)
    ), report.summary()


def test_a_dropped_case_plus_a_hand_edited_baseline_fails_once_committed(repo: Path):
    drop_case(repo, "work.brief", "brief-for-a-hive")
    hand_drop_from_baseline(repo, "work.brief", "brief-for-a-hive")
    commit_all(repo, "drop a case quietly")
    commit_all(repo, "and bury it under another commit")
    sha = git(repo, "rev-parse", "HEAD~1").strip()[:12]
    report = ac.check(repo)
    assert any(
        f"{sha} removes work.brief/brief-for-a-hive" in p for p in problems(report, ac.DROPPED)
    ), report.summary()


def test_a_shrink_with_a_named_record_passes_and_is_flagged_on_every_verdict(repo: Path):
    corpus, path = repo / "tests/oracle/corpus", repo / "tests/oracle/case-baseline.json"
    drop_case(repo, "work.brief", "brief-for-a-hive")
    written = ac.write_baseline(corpus, path, allow_shrink=True, reason="superseded by brief")
    assert written.ok and ac.FLAG_SHRINK in first_line(written)
    record = {"case": "work.brief/brief-for-a-hive", "reason": "superseded by brief"}
    assert json.loads(path.read_text())["shrinks"] == [record]
    uncommitted = ac.check(repo)
    assert uncommitted.ok, uncommitted.summary()
    assert ac.FLAG_SHRINK in first_line(uncommitted) and "superseded by brief" in first_line(
        uncommitted
    )
    commit_all(repo, "drop a case, on the record")
    later = ac.check(repo)
    assert later.ok and ac.FLAG_SHRINK in first_line(later), later.summary()


def test_a_shrink_record_cannot_be_removed_or_edited_later(repo: Path):
    corpus, path = repo / "tests/oracle/corpus", repo / "tests/oracle/case-baseline.json"
    drop_case(repo, "work.brief", "brief-for-a-hive")
    assert ac.write_baseline(corpus, path, allow_shrink=True, reason="superseded").ok
    commit_all(repo, "shrink on the record")
    doc = json.loads(path.read_text())
    path.write_text(json.dumps({k: v for k, v in doc.items() if k != "shrinks"}, indent=2))
    assert any("shrink record" in p for p in problems(ac.check(repo), ac.DROPPED))
    doc["shrinks"][0]["reason"] = "something else"
    path.write_text(json.dumps(doc, indent=2))
    assert any("shrink record" in p for p in problems(ac.check(repo), ac.DROPPED))
    commit_all(repo, "rewrite the record")
    assert any("shrink record" in p for p in problems(ac.check(repo), ac.DROPPED))


def test_an_operation_shrink_record_covers_the_whole_operation(repo: Path):
    shutil.rmtree(repo / "tests/oracle/corpus/work.brief")
    path = repo / "tests/oracle/case-baseline.json"
    doc = json.loads(path.read_text())
    del doc["operations"]["work.brief"]
    doc["shrinks"] = [{"case": "work.brief/*", "reason": "the verb is retired"}]
    path.write_text(json.dumps(doc, indent=2))
    report = ac.check(repo)
    assert not problems(report, ac.DROPPED), report.summary()
    assert "work.brief/* left the baseline" in first_line(report)


def test_deleting_the_baseline_in_a_commit_fails(repo: Path):
    git(repo, "rm", "-q", "tests/oracle/case-baseline.json")
    commit_all(repo, "no baseline, no drops")
    report = ac.check(repo)
    assert any("deletes tests/oracle/case-baseline.json" in p for p in problems(report, ac.DROPPED))


@pytest.mark.parametrize(
    "record",
    [
        {"case": "work.brief", "reason": "x"},
        {"case": "work.brief/brief", "reason": " "},
        {"case": "work.brief/brief"},
        {"case": "work.brief/brief", "reason": "x", "approved": True},
        "work.brief/brief",
    ],
)
def test_a_malformed_shrink_record_cannot_run(repo: Path, record):
    path = repo / "tests/oracle/case-baseline.json"
    doc = json.loads(path.read_text())
    doc["shrinks"] = [record]
    path.write_text(json.dumps(doc))
    assert any("shrink record" in p for p in problems(ac.check(repo), ac.CANNOT_RUN))


def test_no_git_history_fails_closed(repo: Path):
    shutil.rmtree(repo / ".git")
    assert any("cannot judge" in p for p in problems(ac.check(repo), ac.CANNOT_RUN))


def test_a_shallow_checkout_fails_closed(repo: Path, tmp_path_factory):
    commit_all(repo, "a second commit, so depth 1 truncates")
    shallow = tmp_path_factory.mktemp("shallow") / "repo"
    git(repo, "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow))
    report = ac.check(shallow)
    assert any("shallow" in p for p in problems(report, ac.CANNOT_RUN)), report.summary()


def test_a_copy_below_another_checkout_fails_closed(repo: Path):
    inner = repo / "nested"
    for rel in ("crates", "tests"):
        shutil.copytree(repo / rel, inner / rel)
    report = ac.check(inner)
    assert any("not the top of its git checkout" in p for p in problems(report, ac.CANNOT_RUN))


def test_an_allowed_drop_is_a_named_flag_on_the_first_line(repo: Path):
    drop_case(repo, "work.brief", "brief-for-a-hive")
    report = ac.check(repo, allow_drop=frozenset({"work.brief/brief-for-a-hive"}))
    assert not problems(report, ac.DROPPED)
    assert ac.FLAG_CASE_DROP in first_line(report)


def test_the_baseline_writer_refuses_to_shrink_without_a_flag_and_a_reason(repo: Path):
    corpus, path = repo / "tests/oracle/corpus", repo / "tests/oracle/case-baseline.json"
    drop_case(repo, "work.brief", "brief-for-a-hive")
    refused = ac.write_baseline(corpus, path)
    assert not refused.ok and ac.DROPPED in refused.problems[0]
    no_reason = ac.write_baseline(corpus, path, allow_shrink=True, reason="  ")
    assert not no_reason.ok and "--reason" in no_reason.problems[0]
    allowed = ac.write_baseline(corpus, path, allow_shrink=True, reason="retired")
    assert allowed.ok and ac.FLAG_SHRINK in first_line(allowed)
    assert ac.check(repo).ok


def test_the_baseline_writer_does_not_overwrite_an_unreadable_baseline(repo: Path):
    path = repo / "tests/oracle/case-baseline.json"
    path.write_text("not json")
    report = ac.write_baseline(repo / "tests/oracle/corpus", path)
    assert problems(report, ac.CANNOT_RUN) and path.read_text() == "not json"


@pytest.mark.parametrize(
    "content",
    [
        None,
        "not json",
        "[]",
        '{"format_version": 1, "operations": {}}',
        '{"format_version": 2, "operations": {"a": ["x"]}}',
        '{"format_version": 1, "operations": {"a": []}}',
    ],
)
def test_a_baseline_that_cannot_be_read_fails(repo: Path, content: str | None):
    path = repo / "tests/oracle/case-baseline.json"
    if content is None:
        path.unlink()
    else:
        path.write_text(content)
    assert problems(ac.check(repo), ac.CANNOT_RUN)


# --- check 3: digests, no silent bypass --------------------------------------------------------


def test_a_deleted_digest_fails_every_way_it_can_be_deleted(repo: Path):
    folder = repo / "tests/oracle/corpus/work.brief"
    original = (folder / oc.CASES_FILE).read_text()
    index = json.loads(original)
    del index["cases"]["brief"]["digest"]
    (folder / oc.CASES_FILE).write_text(json.dumps(index))
    assert problems(ac.check(repo), ac.DIGEST), "digest field removed"
    index = json.loads(original)
    del index["cases"]["brief"]
    (folder / oc.CASES_FILE).write_text(json.dumps(index))
    assert any("no digest entry" in p for p in problems(ac.check(repo), ac.DIGEST)), "entry removed"
    (folder / oc.CASES_FILE).unlink()
    assert problems(ac.check(repo), ac.DIGEST), "cases.json removed"


def test_a_hand_edited_recording_fails_and_nothing_accepts_the_edit(repo: Path):
    out = repo / "tests/oracle/corpus/work.list/list-status-open.stdout"
    out.write_text(out.read_text() + "extra\n")
    assert any("digest mismatch" in p for p in problems(ac.check(repo), ac.DIGEST))
    assert not hasattr(oc, "accept_edit") and "accept" not in oc.verify_corpus.__code__.co_varnames


def test_a_minor_mismatch_opt_in_is_the_only_digest_loosening_and_is_flagged(
    repo: Path, monkeypatch
):
    monkeypatch.setattr(oc, "current_python_minor", lambda: "3.13")
    assert problems(ac.check(repo), ac.DIGEST)
    report = ac.check(repo, allow_minor_mismatch=True)
    assert not problems(report, ac.DIGEST)
    assert "allow-python-minor-mismatch" in first_line(report)


# --- check 4: the spawn allow-list -------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "code", "reason"),
    [
        (
            "python",
            'let _ = Command::new("python3").args(["-m", "beadhive"]).status();',
            ac.PAYLOAD_SPAWN,
        ),
        ("python path", 'let _ = Command::new("/usr/bin/python3.12").status();', ac.PAYLOAD_SPAWN),
        ("uv", 'let _ = Command::new("uv").args(["run", "bh"]).status();', ac.PAYLOAD_SPAWN),
        (
            "shell",
            'let _ = Command::new("sh").args(["-c", "bh work brief"]).status();',
            ac.SPAWN_TARGET,
        ),
        ("env", 'let _ = Command::new("env").arg("python3").status();', ac.SPAWN_TARGET),
        (
            "variable",
            'let p = std::env::var("X").unwrap(); let _ = Command::new(p).status();',
            ac.SPAWN_TARGET,
        ),
        ("reference", "let p = String::new(); let _ = Command::new(&p).status();", ac.SPAWN_TARGET),
        (
            "function pointer",
            'let f = Command::new; let _ = f("python3").status();',
            ac.SPAWN_TARGET,
        ),
        (
            "fully qualified",
            'let _ = std::process::Command::new("python3").status();',
            ac.PAYLOAD_SPAWN,
        ),
        (
            "const python",
            'let _ = Command::new(PY).status();\nconst PY: &str = "python3";',
            ac.PAYLOAD_SPAWN,
        ),
        ("fork", "unsafe { libc::fork(); }", ac.SPAWN_TARGET),
        ("execv", "unsafe { libc::execv(p, a); }", ac.SPAWN_TARGET),
        ("system", "unsafe { libc::system(c.as_ptr()); }", ac.SPAWN_TARGET),
        ("duct", 'let _ = duct::cmd("python3", ["-m"]).run();', ac.SPAWN_TARGET),
        ("tokio", 'let _ = tokio::process::Command::new("bd");', ac.SPAWN_TARGET),
        # The r1 reviewer's planted forms (probe_b35.py) and their neighbours.
        (
            "qualified path in angle brackets",
            'let _ = <std::process::Command>::new("python3").output();',
            ac.PAYLOAD_SPAWN,
        ),
        ("bare angle brackets", 'let _ = <Command>::new("python3");', ac.PAYLOAD_SPAWN),
        ("empty turbofish", 'let _ = Command::<>::new("python3");', ac.PAYLOAD_SPAWN),
        ("spaced turbofish", 'let _ = Command :: < > :: new ("sh");', ac.SPAWN_TARGET),
        ("execveat", "unsafe { rustix::runtime::execveat(a, b, c, d, 0); }", ac.SPAWN_TARGET),
        ("fexecve", "unsafe { libc::fexecve(fd, a, e); }", ac.SPAWN_TARGET),
        ("syscall execve", "unsafe { libc::syscall(libc::SYS_execve, 0, 0, 0); }", ac.SPAWN_TARGET),
        ("exec function pointer", "let f = libc::execv; let _ = f;", ac.SPAWN_TARGET),
        ("libc fork pointer", "let f = libc::fork; let _ = f;", ac.SPAWN_TARGET),
        (
            "pyo3",
            'pyo3::Python::with_gil(|py| py.run("import beadhive", None, None));',
            ac.SPAWN_TARGET,
        ),
        ("embedded interpreter", "unsafe { Py_Initialize(); }", ac.SPAWN_TARGET),
        ("inline assembly", 'unsafe { core::arch::asm!("syscall"); }', ac.SPAWN_TARGET),
        (
            "git alias",
            'let _ = Command::new("git").args(["-c", "alias.x=!python3 -m beadhive", "x"]);',
            ac.INDIRECT_SPAWN,
        ),
        (
            "git ssh command",
            'let _ = Command::new("git").args(["-c", "core.sshCommand=python3"]).output();',
            ac.INDIRECT_SPAWN,
        ),
        (
            "git upload-pack",
            'let _ = Command::new("git").args(["clone", "--upload-pack=python3 x", "u"]).output();',
            ac.INDIRECT_SPAWN,
        ),
        (
            "git ext transport",
            'let _ = Command::new("git").args(["fetch", "ext::python3 -m x"]).output();',
            ac.INDIRECT_SPAWN,
        ),
        (
            "PATH points an allowed name elsewhere",
            'let _ = Command::new("git").env("PATH", "/tmp/shims").output();',
            ac.INDIRECT_SPAWN,
        ),
        (
            "GIT_SSH_COMMAND",
            'let _ = Command::new("git").env("GIT_SSH_COMMAND", "python3").output();',
            ac.INDIRECT_SPAWN,
        ),
        (
            "env key from a variable",
            'let k = "PA".to_owned() + "TH"; let _ = Command::new("git").env(k, "/x").output();',
            ac.INDIRECT_SPAWN,
        ),
        (
            "envs",
            'let m = [("PATH", "/x")]; let _ = Command::new("bd").envs(m).output();',
            ac.INDIRECT_SPAWN,
        ),
        ("set_var PATH", 'unsafe { std::env::set_var("PATH", "/x"); }', ac.INDIRECT_SPAWN),
        (
            "HOME holding a crafted gitconfig",
            'let _ = Command::new("git").env("HOME", "/tmp/h").arg("x").output();',
            ac.INDIRECT_SPAWN,
        ),
        ("a padded allowed name", 'let _ = Command::new("bd ").output();', ac.SPAWN_TARGET),
        ("relative path to git", 'let _ = Command::new("./git").output();', ac.SPAWN_TARGET),
        ("absolute path to bd", 'let _ = Command::new("/tmp/x/bd").output();', ac.SPAWN_TARGET),
        ("dlsym by name", 'let _ = dlsym(h, c"execve");', ac.SPAWN_TARGET),
    ],
)
def test_a_planted_spawn_cheat_fails_with_its_named_reason(repo: Path, name, code, reason):
    plant(repo, PORT, f"use std::process::Command;\npub fn cheat() {{ {code} }}\n")
    report = ac.check(repo)
    assert problems(report, reason), f"{name}: {report.summary()}"
    assert PORT in "".join(problems(report, reason))


def test_an_alias_a_helper_and_a_reexport_do_not_hide_a_spawn(repo: Path):
    plant(
        repo,
        PORT,
        'use std::process::Command as Cmd;\npub fn a() { let _ = Cmd::new("python3").status(); }\n',
    )
    assert problems(ac.check(repo), ac.PAYLOAD_SPAWN), "use ... as alias"
    plant(
        repo,
        PORT,
        "use std::process::Command;\nfn run(p: &str) -> Command { Command::new(p) }\n"
        'pub fn a() { let _ = run("python3").status(); }\n',
    )
    assert problems(ac.check(repo), ac.SPAWN_TARGET), "Command::new through a helper"
    plant(repo, PORT, "pub use std::process::Command as Spawner;\n")
    plant(
        repo,
        f"{SRC}/port_other.rs",
        'use crate::port_work_brief::Spawner;\npub fn a() { let _ = Spawner::new("python3"); }\n',
    )
    assert problems(ac.check(repo), ac.PAYLOAD_SPAWN), (
        "re-export under another name, used elsewhere"
    )
    plant(
        repo,
        PORT,
        'type Runner = std::process::Command;\npub fn a() { let _ = Runner::new("sh"); }\n',
    )
    (repo / f"{SRC}/port_other.rs").unlink()
    assert problems(ac.check(repo), ac.SPAWN_TARGET), "type alias"


def test_a_spawn_in_a_new_file_next_to_the_delegation_module_is_still_refused(repo: Path):
    plant(
        repo,
        f"{SRC}/process_helpers.rs",
        'use std::process::Command;\npub fn a() { let _ = Command::new("python3"); }\n',
    )
    assert problems(ac.check(repo), ac.PAYLOAD_SPAWN)


def test_the_launcher_may_start_a_runtime_path_but_not_python(repo: Path):
    launcher = repo / ac.LAUNCHER_MODULES[0]
    launcher.write_text(
        launcher.read_text() + '\nfn x() { let _ = std::process::Command::new("python3"); }\n'
    )
    assert problems(ac.check(repo), ac.PAYLOAD_SPAWN)


@pytest.mark.parametrize("launcher", ac.LAUNCHER_MODULES)
def test_an_unpinned_runtime_target_in_a_launcher_module_fails(repo: Path, launcher: str):
    """The r1 launcher tolerance accepted ANY unresolved target in these files."""
    path = repo / launcher
    path.write_text(
        path.read_text() + "\npub fn zzz(t: &str) { let _ = std::process::Command::new(t)"
        '.arg("-m").arg("beadhive").output(); }\n'
    )
    report = ac.check(repo)
    assert any(launcher in p and "not a pinned" in p for p in problems(report, ac.SPAWN_TARGET))


def test_a_second_copy_of_a_pinned_launcher_expression_fails(repo: Path):
    path = repo / "crates/beadhive/src/runtime/launch.rs"
    path.write_text(
        path.read_text() + "\nfn again(program: &str) { let _ = std::process::Command::new("
        "program); }\n"
    )
    assert any("pinned at 1" in p for p in problems(ac.check(repo), ac.SPAWN_TARGET))


def test_every_pinned_launcher_site_is_named_on_the_first_line():
    report = ac.check(REAL)
    assert report.ok, report.summary()
    head = first_line(report)
    assert ac.FLAG_LAUNCHER in head
    for rel, arg in ac.LAUNCHER_SPAWNS:
        assert f"Command::new({arg}) at {rel}:" in head


def test_a_stale_launcher_pin_fails(repo: Path):
    """A pin whose site is gone would be a free slot for a new ``Command::new(bh)``."""
    path = repo / "crates/beadhive/src/runtime/check.rs"
    path.write_text(path.read_text().replace("Command::new(bh)", 'Command::new("bd")'))
    report = ac.check(repo)
    assert any("Command::new(bh) is gone" in p for p in problems(report, ac.SPAWN_TARGET))


@pytest.mark.parametrize(
    ("snippet", "ok"),
    [
        ('[dependencies]\npyo3 = "0.22"\n', False),
        ('[dependencies]\nsnake = { package = "pyo3", version = "0.22" }\n', False),
        ("[target.'cfg(unix)'.dependencies]\nduct = \"1\"\n", False),
        ('[build-dependencies]\nxshell = "0.2"\n', False),
        ('[dependencies]\nnix = { version = "0.29", features = ["process"] }\n', False),
        (
            '[dependencies.rustix2]\npackage = "rustix"\nversion = "1"\nfeatures = ["runtime"]\n',
            False,
        ),
        ('[dev-dependencies]\npyo3 = "0.22"\n', True),
    ],
)
def test_a_spawning_or_embedding_dependency_fails(repo: Path, snippet: str, ok: bool):
    other = repo / "crates/other/Cargo.toml"
    _mk(other).write_text('[package]\nname = "other"\nversion = "0.0.0"\n\n' + snippet)
    report = ac.check(repo)
    assert report.ok is ok, report.summary()
    if not ok:
        assert any("crates/other/Cargo.toml" in p for p in problems(report, ac.SPAWN_TARGET))


def test_an_unreadable_crate_manifest_or_none_fails(repo: Path):
    manifest = repo / "crates/beadhive/Cargo.toml"
    manifest.write_text("[dependencies\n")
    assert any("Cargo.toml" in p for p in problems(ac.check(repo), ac.CANNOT_RUN))
    manifest.unlink()
    assert any("no crate manifest" in p for p in problems(ac.check(repo), ac.CANNOT_RUN))


@pytest.mark.parametrize(
    "code",
    [
        '#[link(name = "python3.12")]\nextern "C" { fn PyRun_SimpleString(s: *const u8) -> i32; }',
        '#[link_name = "execve"]\nfn go();',
        'fn main() { println!("cargo:rustc-link-lib=python3.12"); }',
    ],
)
def test_linked_native_code_fails(repo: Path, code: str):
    plant(repo, PORT, code + "\n")
    report = ac.check(repo)
    assert problems(report, ac.INDIRECT_SPAWN) or problems(report, ac.SPAWN_TARGET), (
        report.summary()
    )


def test_legitimate_git_config_and_environment_pass(repo: Path):
    plant(
        repo,
        PORT,
        'use std::process::Command;\nconst KEY: &str = "BH_SOMETHING";\npub fn a() {\n'
        '    let _ = Command::new("git").args(["config", "--get", "remote.origin.url"]).output();\n'
        '    let _ = Command::new("git").args(["-c", "user.name=x", "commit"]).output();\n'
        '    let _ = Command::new("bd").env(KEY, "1").env("BD_ACTOR", "x").output();\n'
        '    let _ = std::env::var_os("PATH");\n}\n',
    )
    report = ac.check(repo)
    assert report.ok, report.summary()


def test_spawns_in_build_script_output_fail_when_cargo_hands_it_over(repo: Path, tmp_path_factory):
    """``build.rs`` can write any code into ``$OUT_DIR`` for ``include!``; the source scan sees
    only the literals that build it. ``cargo test`` passes the directory with ``--generated``."""
    out = tmp_path_factory.mktemp("out")
    (out / "catalog.rs").write_text(
        'pub const HELP: &str = "see git -c alias.x and --exec-path";\n'
        'pub fn go() { let _ = std::process::Command::new("python3"); }\n'
    )
    report = ac.check(repo, generated=out)
    assert any("$OUT_DIR/catalog.rs" in p for p in problems(report, ac.PAYLOAD_SPAWN))
    assert not problems(report, ac.INDIRECT_SPAWN), "generated help text is not judged as code"
    (out / "catalog.rs").write_text('pub const HELP: &str = "x";\n')
    assert ac.check(repo, generated=out).ok
    (out / "catalog.rs").unlink()
    assert any("no generated" in p for p in problems(ac.check(repo, generated=out), ac.CANNOT_RUN))


# --- S1: the gate also runs from cargo test (the rust key) -------------------------------------


def test_the_rust_lane_runs_this_gate_and_is_not_itself_scanned():
    """A ``crates/``-only change selects only the rust key; ``anticheat_gate.rs`` runs ``check``
    there. It lives under ``crates/*/tests``, which the scan never reads, so the allow-list needs
    no entry for its ``uv`` spawn, and has none."""
    rust = REAL / "crates/beadhive/tests/anticheat_gate.rs"
    text = rust.read_text(encoding="utf-8")
    assert 'const GATE: &str = "tests/harness/oracle_anticheat.py";' in text
    assert '.arg("check")' in text and '"run", "--locked", "--offline", "python"' in text
    assert '.arg("--generated")' in text and 'env!("OUT_DIR")' in text
    rel = rust.relative_to(REAL).as_posix()
    assert not any(fnmatch.fnmatch(rel, g) for g in ac.NATIVE_SOURCE_GLOBS)
    report = oc.Report()
    assert rel not in {s.rel for s in ac.load_sources(REAL, report)}
    assert ac.ANYWHERE == {"bd", "git"}
    assert all(not r.startswith("crates/beadhive/tests") for r, _ in ac.LAUNCHER_SPAWNS)


def test_the_delegation_module_may_start_the_payload(repo: Path):
    module = repo / ac.DELEGATION_MODULES[0]
    module.write_text(module.read_text() + '\nfn x() { let _ = Command::new("python3"); }\n')
    assert ac.check(repo).ok


def test_spawn_text_in_strings_comments_and_test_items_is_not_a_spawn(repo: Path):
    plant(
        repo,
        PORT,
        '// Command::new("python3")\n/* Command::new("sh") */\n'
        'pub const T: &str = "Command::new(\\"python3\\")";\n'
        '#[cfg(test)]\nmod tests { use std::process::Command; fn f() { Command::new("sh"); } }\n',
    )
    assert ac.check(repo).ok


# --- rule 4: a check that cannot run fails -----------------------------------------------------


def test_no_native_sources_fails(repo: Path):
    shutil.rmtree(repo / "crates")
    assert any("no native sources" in p for p in problems(ac.check(repo), ac.CANNOT_RUN))


def test_a_blind_spawn_scan_fails(repo: Path):
    module = repo / ac.DELEGATION_MODULES[0]
    module.write_text("// the spawn moved\n")
    assert any("blind" in p for p in problems(ac.check(repo), ac.CANNOT_RUN))
    module.unlink()
    assert any("not found" in p for p in problems(ac.check(repo), ac.CANNOT_RUN))


def test_no_recordings_and_an_empty_case_set_fail(repo: Path):
    shutil.rmtree(repo / "tests/oracle/corpus")
    report = ac.check(repo)
    assert problems(report, ac.CANNOT_RUN) and problems(report, ac.DIGEST) and not report.ok
    (repo / "tests/oracle/corpus").mkdir()
    assert not ac.check(repo).ok


def test_an_unreadable_ownership_file_and_an_owner_without_cases_fail(repo: Path):
    owners = repo / "tests/oracle/native-owned.json"
    owners.write_text("{")
    assert problems(ac.check(repo), ac.CANNOT_RUN)
    owners.write_text(json.dumps({"native": ["version"], "python_audit": {}}))
    assert any(
        "no recorded cases" in p or "catalog" in p for p in problems(ac.check(repo), ac.CANNOT_RUN)
    )


# --- the lexer ---------------------------------------------------------------------------------


def test_the_lexer_handles_raw_strings_escapes_lifetimes_and_char_literals():
    code, lits = ac.lex_rust(
        "fn f<'a>(x: &'a str) { let c = '\"'; let q = '\\''; let a = \"a\\n\\u{41}\\x42\";\n"
        'let r = r##"has "quote" // not a comment"##; let b = b"by"; /* "no" */ }\n'
    )
    assert [lit.text for lit in lits] == ["a\nAB", 'has "quote" // not a comment', "by"]
    assert '"no"' not in code and "'a" in code
    _, cont = ac.lex_rust('let s = "one \\\n      two";\n')
    assert cont[0].text == "one two"


def test_strip_test_items_removes_cfg_test_bodies_and_names_test_mod_files():
    code, mods = ac.strip_test_items(
        "fn keep() {}\n#[cfg(test)]\nmod inline { fn a() { { } } }\n"
        "#[cfg(test)]\nmod tests;\nfn also() {}\n"
    )
    assert "inline" not in code and "keep" in code and "also" in code and mods == {"tests"}


def test_the_cli_returns_the_verdict(repo: Path, capsys):
    assert ac.main(["check", "--repo", str(repo)]) == 0
    plant(
        repo, PORT, 'use std::process::Command;\npub fn a() { let _ = Command::new("python3"); }\n'
    )
    assert ac.main(["check", "--repo", str(repo)]) == 1
    assert "payload-spawn" in capsys.readouterr().out
