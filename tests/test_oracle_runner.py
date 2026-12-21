"""Parallel replay runner and release drift check (bh-0clmey).

Parallelism is tested by what it must preserve, never by speed: -j1 and -jN give the same verdict,
and no fixture shares anything with another. Unit cases use an in-process fake ``bh`` whose state
lives in the fixture's own ``bh_home``. One real-``bh`` case runs only in the hermetic fence.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from scripts import isolation

from harness import oracle_cases as oc
from harness import oracle_effects as fx
from harness import oracle_runner as rn
from harness.oracle_errors import OracleError

pytestmark = pytest.mark.reads_repo(paths=["docs/schemas/wire/**", "tests/oracle/**"])

FENCED = pytest.mark.skipif(not isolation.inside_fence(), reason="drives real bh: fenced runs only")

KEYS = ("alpha", "beta", "gamma", "delta")


class FakeBh:
    """A fake ``bh`` factory. State lives under the fixture's own ``bh_home`` and nowhere else."""

    def __init__(self, *, path_text="/x/config.yaml\n", get_suffix=""):
        self.path_text = path_text
        self.get_suffix = get_suffix
        self.events: list[tuple[str, str]] = []
        self.dirs: list[Path] = []
        self.lock = threading.Lock()

    def __call__(self, case_dir, operation, name):
        home = case_dir / "bh-home"
        (home / "state").mkdir(parents=True)
        with self.lock:
            self.dirs.append(case_dir)
        label = f"{operation}/{name}"

        def run(args):
            with self.lock:
                self.events.append((label, "run"))
            state = home / "state"
            if args[:2] == ["config", "path"]:
                return oc.CommandResult(0, self.path_text, "")
            if args[:2] == ["config", "get"]:
                f = state / args[2]
                text = f.read_text() if f.exists() else "unset"
                return oc.CommandResult(0, text + self.get_suffix + "\n", "")
            if args[:2] == ["config", "set"]:
                (state / args[2]).write_text(args[3])
                return oc.CommandResult(0, "set\n", "")
            return oc.CommandResult(2, "", "✗ ValueError: unknown\n")

        def dump():
            return "".join(f"{p.name}={p.read_text()}\n" for p in sorted(state_dir(home).iterdir()))

        def before():
            with self.lock:
                self.events.append((label, "before_run"))

        dumper = fx.Dumper(dump, {}, before_run=before)
        return rn.CaseFixture(run, {"bh_home": home}, dumper=dumper)


def state_dir(home):
    return home / "state"


def record(root, bh, operation, name, args, tmp_path, **kw):
    fixture = bh(tmp_path / "rec" / name, operation, name)
    state = state_dir(fixture.roots["bh_home"])

    def reset():
        for p in state.iterdir():
            p.unlink()

    return oc.record_case(
        root,
        name=name,
        operation=operation,
        args=args,
        runner=fixture.runner,
        effects_dumper=fixture.dumper,
        reset=reset,
        **kw,
    )


@pytest.fixture
def corpus(tmp_path):
    root = tmp_path / "corpus"
    bh = FakeBh()
    for key in KEYS:
        record(root, bh, "config.get", f"get-{key}", ["config", "get", key], tmp_path)
        record(root, bh, "config.set", f"set-{key}", ["config", "set", key, "on"], tmp_path)
    record(root, bh, "config.path", "path", ["config", "path"], tmp_path)
    return root


def owners(tmp_path, native, audit=None):
    path = tmp_path / "owners.json"
    path.write_text(json.dumps({"native": native, "python_audit": audit or {}}))
    return path


# --- parallel == serial ------------------------------------------------------------------------


def test_parallel_replay_matches_serial_exactly(corpus):
    serial = rn.replay_parallel(corpus, FakeBh(), jobs=1)
    parallel = rn.replay_parallel(corpus, FakeBh(), jobs=4)
    assert serial.report.ok and serial.report.checked == 9
    assert parallel.report.summary() == serial.report.summary()
    assert [(o, n, r.summary()) for o, n, r in parallel.cases] == [
        (o, n, r.summary()) for o, n, r in serial.cases
    ]
    assert [(o, n) for o, n, _ in serial.cases] == sorted((o, n) for o, n, _ in serial.cases)


def test_a_failing_corpus_gives_the_same_verdict_at_every_job_count(corpus):
    drifted = FakeBh(get_suffix="!")
    verdicts = {j: rn.replay_parallel(corpus, drifted, jobs=j).report.summary() for j in (1, 2, 4)}
    assert len(set(verdicts.values())) == 1
    assert verdicts[1].startswith("FAILED (4 problems)")


# --- per-case fixture copies are independent ---------------------------------------------------


def test_every_case_gets_its_own_directory_and_state(corpus):
    bh = FakeBh()
    result = rn.replay_parallel(corpus, bh, jobs=4)
    assert result.report.ok
    assert len(bh.dirs) == len(set(bh.dirs)) == 9
    for a in bh.dirs:  # pairwise disjoint: none inside another
        assert not any(a != b and a in b.parents for b in bh.dirs)


def test_a_mutating_case_never_sees_another_cases_write(corpus, tmp_path):
    # The fake keeps its state under the claimed bh_home. set-alpha and get-alpha both name the key
    # "alpha": were that state shared, one write would turn the other's recorded "unset" into "on".
    # This shows isolation for what a factory claims, not for anything it leaves unclaimed.
    result = rn.replay_parallel(corpus, FakeBh(), jobs=4)
    assert result.report.ok, result.report.summary()


def test_a_shared_bh_home_is_refused_and_fails_the_case(corpus):
    shared = {}

    def factory(case_dir, operation, name):
        fixture = FakeBh()(case_dir, operation, name)
        shared.setdefault("home", fixture.roots["bh_home"])
        return rn.CaseFixture(fixture.runner, {"bh_home": shared["home"]}, fixture.dumper)

    report = rn.replay_parallel(corpus, factory, jobs=1).report
    assert not report.ok
    assert any("outside the case directory" in p for p in report.problems)


def test_a_root_symlinked_out_of_the_case_is_refused(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    elsewhere = tmp_path / "shared-store"
    elsewhere.mkdir()
    (case / "store").symlink_to(elsewhere)
    with pytest.raises(rn.IsolationError, match="store"):
        rn.check_isolation(case, {"bh_home": case, "store": case / "store"})


def test_a_fixture_without_bh_home_is_refused(tmp_path):
    with pytest.raises(rn.IsolationError, match="bh_home"):
        rn.check_isolation(tmp_path, {"repo": tmp_path})


def test_copy_template_is_independent_and_refuses_hidden_sharing(tmp_path):
    template = tmp_path / "template"
    (template / "store").mkdir(parents=True)
    (template / "store" / "db").write_text("one")
    copy = rn.copy_template(template, tmp_path / "copy")
    (copy / "store" / "db").write_text("two")
    assert (template / "store" / "db").read_text() == "one"

    linked = tmp_path / "linked"
    (linked).mkdir()
    (linked / "out").symlink_to(tmp_path / "template")
    with pytest.raises(rn.IsolationError, match="links outside"):
        rn.copy_template(linked, tmp_path / "linked-copy")

    alt = tmp_path / "alt"
    (alt / ".git" / "objects" / "info").mkdir(parents=True)
    (alt / ".git" / "objects" / "info" / "alternates").write_text("/elsewhere")
    with pytest.raises(rn.IsolationError, match="object store"):
        rn.copy_template(alt, tmp_path / "alt-copy")


# --- the dumper contract and the loosenings ----------------------------------------------------


def test_before_run_fires_after_the_fixture_is_built_and_before_the_run(corpus):
    bh = FakeBh()
    rn.replay_parallel(corpus, bh, jobs=1, operations=["config.set"])
    per_case = {}
    for label, event in bh.events:
        per_case.setdefault(label, []).append(event)
    assert len(per_case) == len(KEYS)
    assert all(events == ["before_run", "run"] for events in per_case.values())


def test_loosenings_and_error_kinds_stay_on_the_first_line(tmp_path):
    root = tmp_path / "corpus"
    bh = FakeBh()
    case = record(root, bh, "config.set", "bad", ["config", "set", "k", "v"], tmp_path)
    assert case.status == 0
    # an error case recorded by kind: ValueError, replayed with a different message
    failing = oc.record_case(
        root,
        name="boom",
        operation="config.get",
        args=["config", "get", "k"],
        runner=lambda a: oc.CommandResult(1, "", "✗ ValueError: first\n"),
    )
    assert failing.error_kind == "exception:ValueError"

    def factory(case_dir, operation, name):
        fixture = bh(case_dir, operation, name)
        if name == "boom":
            fixture.runner = lambda a: oc.CommandResult(1, "", "✗ ValueError: other words\n")
        return fixture

    report = rn.replay_parallel(root, factory, jobs=2).report
    assert report.ok, report.summary()
    assert report.summary().startswith("FLAGGED[")
    assert "errors-by-kind" in report.flag_names


# --- nothing vacuous ---------------------------------------------------------------------------


def test_missing_empty_and_unrecorded_corpora_fail(tmp_path, corpus):
    assert not rn.replay_parallel(tmp_path / "nope", FakeBh()).report.ok
    empty = tmp_path / "empty"
    empty.mkdir()
    assert any(
        "no operation folders" in p for p in rn.replay_parallel(empty, FakeBh()).report.problems
    )
    missing = rn.replay_parallel(corpus, FakeBh(), operations=["config.show"]).report
    assert any("config.show: no recorded cases" in p for p in missing.problems)


def test_a_failed_digest_stops_before_any_fixture_is_built(corpus):
    (corpus / "config.get" / "get-alpha.stdout").write_text("edited\n")
    built = []

    def factory(*a):
        built.append(a)
        raise AssertionError("must not run")

    report = rn.replay_parallel(corpus, factory).report
    assert not report.ok and not built


def test_a_fixture_that_cannot_start_fails_that_case_and_cleans_up_the_rest(corpus):
    cleaned = []
    bh = FakeBh()

    def factory(case_dir, operation, name):
        if name == "path":
            raise RuntimeError("sandbox would not start")
        fixture = bh(case_dir, operation, name)
        fixture.cleanup = lambda: cleaned.append(name)
        return fixture

    report = rn.replay_parallel(corpus, factory, jobs=3).report
    assert [p for p in report.problems if "sandbox would not start" in p] == [
        "config.path/path: could not run: RuntimeError: sandbox would not start"
    ]
    assert len(cleaned) == 8


@pytest.mark.parametrize("jobs", [0, -1, True, 1.5])
def test_jobs_must_be_a_positive_integer(corpus, jobs):
    with pytest.raises(OracleError, match="jobs"):
        rn.replay_parallel(corpus, FakeBh(), jobs=jobs)


def test_default_jobs_is_modest():
    assert 1 <= rn.default_jobs() <= rn.DEFAULT_JOBS_CAP


# --- the release drift check -------------------------------------------------------------------


def test_drift_check_passes_when_python_matches_the_recording(corpus, tmp_path):
    own = rn.load_ownership(owners(tmp_path, ["config.get", "config.set"]))
    report = rn.drift_check(corpus, own, FakeBh(), jobs=2)
    assert report.ok and report.checked == 8


def test_a_planted_python_change_refuses_and_names_the_operation(corpus, tmp_path):
    own = rn.load_ownership(owners(tmp_path, ["config.get", "config.set"]))
    report = rn.drift_check(corpus, own, FakeBh(get_suffix=" (changed)"), jobs=2)
    assert not report.ok
    drift = [p for p in report.problems if p.startswith("DRIFT ")]
    assert [p.split(":")[0] for p in drift] == ["DRIFT config.get"]  # config.set did not drift
    assert "port has not followed" in drift[0] and "audit entry" in drift[0]
    assert report.summary().count("DRIFT") == 1


def test_a_change_to_a_python_owned_operation_does_not_block(corpus, tmp_path):
    own = rn.load_ownership(owners(tmp_path, ["config.set"]))
    assert rn.drift_check(corpus, own, FakeBh(get_suffix=" (changed)")).ok


def test_the_audited_switch_back_unblocks_and_is_named_on_the_first_line(corpus, tmp_path):
    audit = {"config.get": {"reason": "bh-123 reworked", "by": "dev/x"}}
    own = rn.load_ownership(owners(tmp_path, ["config.set"], audit))
    report = rn.drift_check(corpus, own, FakeBh(get_suffix=" (changed)"))
    assert report.ok
    first = report.summary().splitlines()[0]
    assert first.startswith("FLAGGED[switched-to-python:config.get]") and "bh-123 reworked" in first


def test_a_native_operation_with_no_recording_fails(corpus, tmp_path):
    own = rn.load_ownership(owners(tmp_path, ["config.show"]))
    report = rn.drift_check(corpus, own, FakeBh())
    assert not report.ok and any("config.show" in p for p in report.problems)


def test_nothing_native_yet_passes_but_is_flagged_on_the_first_line(tmp_path):
    own = rn.load_ownership(owners(tmp_path, []))
    report = rn.drift_check(tmp_path / "no-corpus", own, FakeBh())
    assert report.ok and report.checked == 0
    assert report.summary().startswith("FLAGGED[drift:no-native-operations]")


def test_a_case_that_could_not_run_is_not_reported_as_drift(corpus, tmp_path):
    own = rn.load_ownership(owners(tmp_path, ["config.get", "config.set"]))

    def broken(case_dir, operation, name):
        raise FileNotFoundError("bh binary is missing")

    report = rn.drift_check(corpus, own, broken)
    assert not report.ok
    assert not any(p.startswith("DRIFT") for p in report.problems)
    assert all("could not run" in p for p in report.problems) and len(report.problems) == 8
    assert "switch" not in report.summary()


def test_a_failed_cleanup_is_its_own_failure_not_drift(corpus, tmp_path):
    own = rn.load_ownership(owners(tmp_path, ["config.set"]))
    bh = FakeBh()

    def factory(case_dir, operation, name):
        fixture = bh(case_dir, operation, name)

        def boom():
            raise OSError("busy")

        fixture.cleanup = boom
        return fixture

    report = rn.drift_check(corpus, own, factory)
    assert not report.ok
    assert all("fixture cleanup failed" in p for p in report.problems)


def test_a_real_difference_next_to_an_unrun_case_is_still_drift(corpus, tmp_path):
    own = rn.load_ownership(owners(tmp_path, ["config.get"]))
    bh = FakeBh(get_suffix="!")

    def factory(case_dir, operation, name):
        if name == "get-beta":
            raise RuntimeError("no sandbox")
        return bh(case_dir, operation, name)

    problems = rn.drift_check(corpus, own, factory).problems
    assert problems[0].startswith("DRIFT config.get") and "3 of 4" in problems[0]
    assert any("get-beta: could not run" in p for p in problems)


def test_main_with_nothing_native_passes_unfenced(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(isolation.FENCE_MARKER[0], raising=False)
    path = owners(tmp_path, [])
    code = rn.main(["drift", "--corpus", str(tmp_path / "c"), "--owners", str(path)])
    assert code == 0
    assert capsys.readouterr().out.startswith("FLAGGED[drift:no-native-operations]")


def test_unfenced_with_a_native_operation_fails_as_could_not_run(
    corpus, tmp_path, monkeypatch, capsys
):
    monkeypatch.delenv(isolation.FENCE_MARKER[0], raising=False)
    path = owners(tmp_path, ["config.path"])
    code = rn.main(["drift", "--corpus", str(corpus), "--owners", str(path)])
    out = capsys.readouterr().out
    assert code == 1 and "could not run: FenceError" in out and "DRIFT" not in out


# --- the CLI's own fixtures --------------------------------------------------------------------


def test_cli_fixture_has_its_own_tmpdir_claimed_as_a_root(tmp_path, monkeypatch):
    monkeypatch.setenv(*isolation.FENCE_MARKER)  # lets the spawn guard pass outside the fence
    fixture = rn.config_fixture_factory(["/usr/bin/env"])(tmp_path / "c", "config.get", "x")
    rn.check_isolation(tmp_path / "c", fixture.roots)
    tmp = fixture.roots["tmp"]
    assert tmp == tmp_path / "c" / "tmp" and tmp.is_dir()
    assert f"TMPDIR={tmp}\n" in fixture.runner([]).stdout


def test_a_spawned_command_gets_no_stdin(monkeypatch):
    monkeypatch.setenv(*isolation.FENCE_MARKER)
    result = oc.subprocess_runner(["/usr/bin/cat"], timeout=20)([])
    assert result == oc.CommandResult(0, "", "")


def test_copy_template_refuses_a_gitdir_file_and_commondir(tmp_path):
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n")
    with pytest.raises(rn.IsolationError, match="gitdir file"):
        rn.copy_template(linked, tmp_path / "linked-copy")
    common = tmp_path / "common"
    (common / ".git").mkdir(parents=True)
    (common / ".git" / "commondir").write_text("../..\n")
    with pytest.raises(rn.IsolationError, match="common directory"):
        rn.copy_template(common, tmp_path / "common-copy")


def test_default_jobs_honours_the_granted_cpus(monkeypatch):
    monkeypatch.setenv("BH_GRANT_CPUS", "2")
    assert rn.default_jobs() == 1
    monkeypatch.setenv("BH_GRANT_CPUS", "16")
    assert rn.default_jobs() == rn.DEFAULT_JOBS_CAP
    monkeypatch.setenv("BH_GRANT_CPUS", "bogus")
    assert 1 <= rn.default_jobs() <= rn.DEFAULT_JOBS_CAP


def test_a_case_directory_that_cannot_be_made_fails_that_case(corpus, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "00000").write_text("in the way")
    report = rn.replay_parallel(corpus, FakeBh(), jobs=1, work_dir=work).report
    assert [p.split(":")[0] for p in report.problems] == ["config.get/get-alpha"]
    assert "could not run: FileExistsError" in report.problems[0]


# --- real bh, fenced ---------------------------------------------------------------------------


def _template(root, enabled):
    root.mkdir()
    (root / "config.yaml").write_text(f"otel:\n  enabled: {enabled}\n")
    return root


@FENCED
def test_real_bh_planted_drift_is_refused_end_to_end_through_main(tmp_path, capsys):
    green = _template(tmp_path / "green", "true")
    planted = _template(tmp_path / "planted", "false")  # stands in for a Python-side change
    factory = rn.config_fixture_factory(rn._default_argv0(), green)
    root = tmp_path / "corpus"
    for name in ("get-a", "get-b"):
        fixture = factory(tmp_path / "rec" / name, "config.get", name)
        oc.record_case(
            root,
            name=name,
            operation="config.get",
            args=["config", "get", "otel.enabled"],
            runner=fixture.runner,
            normalizers=["timestamp"],
        )
    path = owners(tmp_path, ["config.get"])
    base = ["drift", "--corpus", str(root), "--owners", str(path), "-j", "2"]
    assert rn.main([*base, "--template", str(green)]) == 0
    capsys.readouterr()
    assert rn.main([*base, "--template", str(planted)]) == 1
    out = capsys.readouterr().out
    assert "DRIFT config.get" in out and "2 of 2 cases differ" in out
    serial = rn.replay_parallel(
        root, rn.config_fixture_factory(rn._default_argv0(), planted), jobs=1
    )
    parallel = rn.replay_parallel(
        root, rn.config_fixture_factory(rn._default_argv0(), planted), jobs=2
    )
    assert parallel.report.summary() == serial.report.summary()


@pytest.mark.parametrize(
    "payload, message",
    [
        ({"native": ["nope.never"]}, "not in the wire catalog"),
        (
            {"native": ["config.get"], "python_audit": {"config.get": {"reason": "r", "by": "b"}}},
            "both",
        ),
        ({"native": [], "python_audit": {"config.get": {"reason": " ", "by": "b"}}}, "non-empty"),
        ({"native": ["config.get", "config.get"]}, "twice"),
        ({"native": "config.get"}, "list"),
        ({"surprise": 1, "native": []}, "expected an object"),
    ],
)
def test_ownership_file_errors_fail(tmp_path, payload, message):
    path = tmp_path / "o.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(rn.OwnershipError, match=message):
        rn.load_ownership(path)


def test_a_missing_ownership_file_fails(tmp_path):
    with pytest.raises(rn.OwnershipError, match="cannot read"):
        rn.load_ownership(tmp_path / "missing.json")


def test_the_checked_in_ownership_file_loads():
    path = Path(__file__).resolve().parent / "oracle" / "native-owned.json"
    assert rn.load_ownership(path).native == tuple(sorted(json.loads(path.read_text())["native"]))
