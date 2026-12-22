"""First-party oracle effect dumpers (bh-4bq1ed).

Unit cases use temp dirs and the in-process fake services. The real-``bh`` cases (``config set``,
``work claim``) spawn the installed ``bh`` against a World-built fixture and run only inside
``scripts/hermetic.sh``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from scripts import isolation

from harness import beads
from harness import oracle_cases as oc
from harness import oracle_effects as fx
from harness.beads_service_fake import FakeBeadsService
from harness.fake_hq_service import FakeHqService
from harness.hive import make_hive
from harness.oracle_errors import OracleError

pytestmark = pytest.mark.reads_repo(paths=["docs/schemas/wire/**"])

FENCED = pytest.mark.skipif(
    not isolation.inside_fence(), reason="drives real bh/bd: fenced runs only"
)


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


# --- config layers -----------------------------------------------------------------------------


def test_config_layers_are_parsed_sorted_and_absent_is_marked(tmp_path):
    host = tmp_path / "config.yaml"
    host.write_text("b: 2\na: [x, y]\n")
    dump = fx.config_layers_dump({"host": host, "fleet": tmp_path / "fleet.yaml"})
    first = dump()
    assert json.loads(first) == {"fleet": fx.ABSENT, "host": {"a": ["x", "y"], "b": 2}}
    host.write_text("# comment\na: [x, y]\nb: 2\n")  # re-ordered and commented: not an effect
    assert dump() == first
    host.write_text("a: [x, y]\nb: 3\n")
    assert dump() != first


def _layer(tmp_path, text):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(text)
    return fx.config_layers_dump({"host": cfg}, normalize=())()


@pytest.mark.parametrize(
    ("one", "two"),
    [
        ("a: yes\n", "a: true\n"),  # YAML 1.2 (bh's ruamel): ``yes`` is a string
        ("a: 017\n", "a: 15\n"),  # YAML 1.2: 017 is 17, not octal 15
        ("due: 2026-12-02\n", "due: '2026-12-02'\n"),  # a date is not the string of a date
        ("1: a\n", "'1': a\n"),  # an int key is not a string key
        ("a: 1\na: 2\n", "a: 2\n"),  # bh refuses a duplicate key; it is not "the last one"
        ("a: {'!timestamp': '2026-12-02'}\n", "a: 2026-12-02\n"),  # a real '!' key is escaped
        ("a: 1\n", "a: 1.0\n"),
    ],
)
def test_config_layers_keep_the_types_bh_parses(tmp_path, one, two):
    assert _layer(tmp_path, one) != _layer(tmp_path, two)


def test_config_layers_dump_mixed_key_types_and_tag_non_json_values(tmp_path):
    out = json.loads(_layer(tmp_path, "1: a\nb: !!binary aGk=\nc: !!set {x}\n"))
    assert out["host"] == {"!int 1": "a", "b": {"!binary": "aGk="}, "c": {"!set": ["x"]}}


def test_canonical_refuses_a_value_with_no_json_form():
    with pytest.raises(OracleError):
        fx.canonical({"when": __import__("datetime").date(2026, 12, 2)})


def test_scrub_and_normalizers_are_applied_by_name(tmp_path):
    host = tmp_path / "config.yaml"
    host.write_text(f"root: {tmp_path}/x\nat: 2026-01-02T03:04:05Z\n")
    out = fx.config_layers_dump({"host": host}, scrub={str(tmp_path): "<TMP>"})()
    assert "<TMP>/x" in out and "<TIMESTAMP>" in out and str(tmp_path) not in out


# --- git ---------------------------------------------------------------------------------------


def _repo(tmp_path, name="r"):
    repo = tmp_path / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "T")
    _git(repo, "config", "user.email", "t@x")
    (repo / "f").write_text("1")
    _git(repo, "add", "f")
    _git(repo, "commit", "-qm", "chore: init")
    return repo


def test_git_dump_sees_refs_worktrees_and_per_worktree_identity(tmp_path):
    repo = _repo(tmp_path)
    scrub = {str(tmp_path): "<TMP>"}
    dump = fx.git_dump(repo, scrub=scrub)
    before = dump()
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "wt/bead/x", str(wt))
    _git(repo, "config", "extensions.worktreeConfig", "true")
    _git(wt, "config", "--worktree", "user.name", "Dev One")
    _git(wt, "config", "--worktree", "user.signingkey", str(tmp_path / "key"))
    after = dump()
    assert before != after
    report = json.loads(after)
    assert [r["ref"] for r in report["refs"]] == ["refs/heads/main", "refs/heads/wt/bead/x"]
    assert report["refs"][0]["oid"] == report["refs"][1]["oid"] == "commit-1"  # same commit
    assert report["refs"][1]["merge_base"] == "commit-1"
    paths = {w["path"]: w for w in report["worktrees"]}
    assert set(paths) == {"<TMP>/r", "<TMP>/wt"}
    assert paths["<TMP>/wt"]["head"] == "refs/heads/wt/bead/x"
    assert ["worktree", "user.name", "Dev One"] in paths["<TMP>/wt"]["identity"]
    assert ["worktree", "user.signingkey", "<TMP>/key"] in paths["<TMP>/wt"]["identity"]
    assert paths["<TMP>/wt"]["locked"] is None and paths["<TMP>/wt"]["prunable"] is None


def test_git_dump_reads_git_config_only_through_the_env_it_is_given(tmp_path, monkeypatch):
    """A dump that read the PROCESS's global git config would put a host identity into a recording
    and differ between a test runner and a plain run (bh-m53a0u)."""
    repo = _repo(tmp_path)
    leaked = tmp_path / "global-gitconfig"
    leaked.write_text("[user]\n\tsigningkey = host-secret-key\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(leaked))
    own = tmp_path / "own-gitconfig"
    own.write_text("[init]\n\tdefaultBranch = main\n")
    scoped = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_GLOBAL": str(own),
        "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    process = fx.git_dump(repo)()
    isolated = fx.git_dump(repo, env=scoped)()
    assert "host-secret-key" in process  # the default is the process's environment
    assert "host-secret-key" not in isolated and "init.defaultbranch" in isolated


def test_git_dump_aliases_hashes_so_two_repos_with_the_same_history_match(tmp_path):
    a, b = _repo(tmp_path, "a"), _repo(tmp_path, "b")
    one = fx.git_dump(a, scrub={str(a): "<R>"})()
    two = fx.git_dump(b, scrub={str(b): "<R>"})()
    assert one == two


def test_git_dump_shows_a_branch_forked_from_the_wrong_base(tmp_path):
    right, wrong = _repo(tmp_path, "a"), _repo(tmp_path, "b")
    for repo in (right, wrong):
        (repo / "f").write_text("2")
        _git(repo, "commit", "-qam", "chore: init")  # same subject, different commit
    _git(right, "branch", "wt/bead/x", "main")
    _git(wrong, "branch", "wt/bead/x", "main~1")
    one = fx.git_dump(right, scrub={str(right): "<R>"})()
    two = fx.git_dump(wrong, scrub={str(wrong): "<R>"})()
    assert one != two


def test_git_dump_shows_a_wrong_fork_base_after_the_branch_has_its_own_commit(tmp_path):
    def build(name, base):
        repo = _repo(tmp_path, name)
        (repo / "f").write_text("2")
        _git(repo, "commit", "-qam", "chore: second")
        _git(repo, "checkout", "-q", "-b", "wt/bead/x", base)
        (repo / "g").write_text("x")
        _git(repo, "add", "g")
        _git(repo, "commit", "-qm", "feat: work")
        _git(repo, "checkout", "-q", "main")
        return fx.git_dump(repo, scrub={str(repo): "<R>"})()

    right, wrong = build("a", "main"), build("b", "main~1")
    assert right != wrong  # the tips are both new commits; only the merge base differs
    assert build("c", "main") == right


def test_git_dump_shows_a_bead_forked_off_main_instead_of_its_container(tmp_path):
    def build(name, base):
        repo = _repo(tmp_path, name)
        _git(repo, "checkout", "-q", "-b", "wt/bead/epic/bh-e")
        (repo / "c").write_text("container")
        _git(repo, "add", "c")
        _git(repo, "commit", "-qm", "feat: container")
        _git(repo, "checkout", "-q", "-b", "wt/bead/issue/bh-x", base)
        (repo / "g").write_text("x")
        _git(repo, "add", "g")
        _git(repo, "commit", "-qm", "feat: work")
        _git(repo, "checkout", "-q", "main")
        return fx.git_dump(repo, scrub={str(repo): "<R>"})()  # integration stays main

    right, wrong = build("a", "wt/bead/epic/bh-e"), build("b", "main")
    assert right != wrong
    bead = next(r for r in json.loads(right)["refs"] if r["ref"] == "refs/heads/wt/bead/issue/bh-x")
    assert bead["contains"] == ["refs/heads/main", "refs/heads/wt/bead/epic/bh-e"]


def test_git_dump_records_and_declares_its_integration_ref(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "branch", "wt/bead/epic/bh-e")
    on_main = fx.git_dump(repo)
    on_container = fx.git_dump(repo, integration="refs/heads/wt/bead/epic/bh-e")
    assert json.loads(on_main())["integration"] == "refs/heads/main"
    assert "effects:git-integration:refs/heads/main" in on_main.loosenings
    run = lambda args: oc.CommandResult(0, "ok\n", "")  # noqa: E731
    oc.record_case(
        tmp_path / "c",
        name="x",
        operation="config.path",
        args=["config", "path"],
        runner=run,
        effects_dumper=on_main,
    )
    report = oc.replay_case(tmp_path / "c" / "config.path", "x", run, effects_dumper=on_container)
    assert not report.ok and "git-integration" in " ".join(report.problems)


def test_git_dump_shows_an_annotated_tag_on_the_wrong_commit(tmp_path):
    def tagged(name, target):
        repo = _repo(tmp_path, name)
        (repo / "f").write_text("2")
        _git(repo, "commit", "-qam", "chore: second")
        _git(repo, "tag", "-a", "v1", "-m", "release v1", target)
        return fx.git_dump(repo, scrub={str(repo): "<R>"})()

    right = tagged("a", "main")
    assert right != tagged("b", "main~1")
    tag = next(r for r in json.loads(right)["refs"] if r["ref"] == "refs/tags/v1")
    assert tag["type"] == "tag" and tag["peeled"] == "commit-1"


def test_git_dump_reads_a_prunable_worktree_from_porcelain(tmp_path):
    import shutil

    repo = _repo(tmp_path)
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "wt/bead/x", str(wt))
    shutil.rmtree(wt)  # the directory is gone; git still lists the worktree as prunable
    out = json.loads(fx.git_dump(repo, scrub={str(tmp_path): "<TMP>"})())
    gone = next(w for w in out["worktrees"] if w["path"] == "<TMP>/wt")
    assert gone["prunable"] is not None and gone["identity"] is None
    assert gone["head"] == "refs/heads/wt/bead/x" and gone["head_oid"] == "commit-1"


def test_git_dump_raises_when_the_integration_ref_is_missing(tmp_path):
    with pytest.raises(OracleError, match="integration ref"):
        fx.git_dump(_repo(tmp_path), integration="refs/heads/trunk")()


def test_git_dump_shows_wrong_worktree_dir_lock_and_non_identity_config(tmp_path):
    def layout(name, wt_name, lock=False, cfg=None):
        repo = _repo(tmp_path / name)
        wt = tmp_path / name / wt_name
        _git(repo, "worktree", "add", "-q", "-b", "wt/bead/x", str(wt))
        if lock:
            _git(repo, "worktree", "lock", str(wt))
        if cfg:
            _git(repo, "config", *cfg)
        return fx.git_dump(repo, scrub={str(tmp_path / name): "<R>"})()

    base = layout("a", "bh-abc")
    assert layout("b", "bh-zzz") != base
    assert layout("c", "bh-abc", lock=True) != base
    assert layout("d", "bh-abc", cfg=["branch.wt/bead/x.remote", "origin"]) != base
    locked = json.loads(layout("e", "bh-abc", lock=True))["worktrees"]
    assert [w["locked"] for w in locked if w["path"].endswith("bh-abc")] == [""]


def test_git_dump_raises_on_an_unreadable_fixture(tmp_path):
    with pytest.raises(OracleError):
        fx.git_dump(tmp_path / "missing")()


# --- request logs ------------------------------------------------------------------------------


def _hq_with_traffic():
    service = FakeHqService(lambda: 1000.0)
    client = httpx.Client(transport=service.transport(), base_url="http://hq.test")
    client.get("/v0/hive/config?x=1")
    client.post("/v0/hive/incarnations", json={"principal": "p", "epoch": 3})
    return service


def test_hq_request_log_is_ordered_signed_and_verifiable():
    dump = fx.signed_request_log(_hq_with_traffic())
    text = dump()
    assert text == dump()
    rows = json.loads(text.rpartition("signature: ")[0])
    assert [r["method"] for r in rows] == ["GET", "POST"]
    assert rows[1]["body"] == {"principal": "p", "epoch": 3}
    assert fx.verify_request_log(text)
    assert not fx.verify_request_log(text.replace('"epoch": 3', '"epoch": 4'))
    assert not fx.verify_request_log(text.rpartition("signature: ")[0])


def test_request_log_signature_is_deterministic_across_services():
    assert (
        fx.signed_request_log(_hq_with_traffic())() == fx.signed_request_log(_hq_with_traffic())()
    )


def test_beads_service_log_skips_negotiation_and_drops_only_named_keys():
    class Bd:
        issues: dict = {}

    service = FakeBeadsService(Bd())
    client = httpx.Client(transport=httpx.MockTransport(service.handle), base_url="http://bd.test")
    client.get("/healthz")
    client.get("/v0/beads/context")
    client.post("/v0/beads/dependencies:add", json={"edges": [], "updated_at": "now", "nonce": "n"})
    text = fx.signed_request_log(
        service, skip_paths=["/healthz", "/v0/beads/context"], drop_keys=["nonce"]
    )()
    rows = json.loads(text.rpartition("signature: ")[0])
    assert [r["path"] for r in rows] == ["/v0/beads/dependencies:add"]
    assert rows[0]["body"] == {"edges": [], "updated_at": "now"}  # only the named key went


def test_request_log_keeps_cas_revisions_and_dates_by_default_and_declares_drops():
    def run(revision, **options):
        service = FakeHqService(lambda: 1000.0)
        client = httpx.Client(transport=service.transport(), base_url="http://hq.test")
        client.post("/v0/hive/incarnations", json={"principal": "p", "revision": revision})
        return fx.signed_request_log(service, **options)

    assert run(1)() != run(7)()  # a CAS revision is behaviour: nothing is dropped by default
    assert run(1, drop_keys=["revision"])() == run(7, drop_keys=["revision"])()
    assert "effects:drop_keys=revision" in run(1, drop_keys=["revision"]).loosenings
    assert not any(k.startswith("effects:drop_keys") for k in run(1).loosenings)


def test_compose_headers_every_section_in_name_order_and_merges_loosenings(tmp_path):
    host = tmp_path / "c.yaml"
    dumper = fx.compose(b=lambda: "2\n", a=fx.config_layers_dump({"h": host}))
    assert dumper().endswith("== b ==\n2\n") and dumper().startswith("== a ==\n")
    assert "effects:undeclared:b" in dumper.loosenings
    assert "effects:yaml-parsed" in dumper.loosenings
    assert "effects:normalizer:timestamp" in dumper.loosenings


# --- declared loosenings (ADR Decision 9 rule 3) -----------------------------------------------


def _record_cfg(tmp_path, cfg, **options):
    run = lambda args: oc.CommandResult(0, "ok\n", "")  # noqa: E731
    dumper = fx.config_layers_dump({"host": cfg}, **options)
    oc.record_case(
        tmp_path / "c",
        name="x",
        operation="config.path",
        args=["config", "path"],
        runner=run,
        effects_dumper=dumper,
    )
    return tmp_path / "c" / "config.path", run


def test_loosenings_are_recorded_in_the_digest_and_printed_on_the_first_line(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text("due: 2026-12-02T00:00:00Z\n")
    folder, run = _record_cfg(tmp_path, cfg, scrub={str(tmp_path): "<T>"})
    entry = json.loads((folder / "cases.json").read_text())["cases"]["x"]
    assert {"effects:yaml-parsed", "effects:scrub:<T>", "effects:normalizer:timestamp"} <= set(
        entry["effects_loosenings"]
    )
    report = oc.replay_case(
        folder,
        "x",
        run,
        effects_dumper=fx.config_layers_dump({"host": cfg}, scrub={str(tmp_path): "<T>"}),
    )
    assert report.ok, report.summary()
    assert report.summary().startswith("FLAGGED[")
    assert "effects:scrub:<T>" in report.summary().splitlines()[0]
    entry["effects_loosenings"]["effects:extra"] = "x"  # editing the record fails the digest
    (folder / "cases.json").write_text(json.dumps({"format_version": 1, "cases": {"x": entry}}))
    assert not oc.verify_folder(folder).ok


def test_a_dumper_declaring_other_loosenings_than_recorded_is_refused(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text("a: 1\n")
    folder, run = _record_cfg(tmp_path, cfg)
    for other in (
        fx.compose(),  # an empty dumper (nothing declared)
        fx.config_layers_dump({"host": cfg}, normalize=()),  # fewer normalizers
        fx.config_layers_dump({"host": cfg}, scrub={str(tmp_path): "<T>"}),  # extra scrub
        lambda: oc.Case,  # a plain callable declares nothing
    ):
        report = oc.replay_case(folder, "x", run, effects_dumper=other)
        assert not report.ok and "declares loosenings" in report.summary()


def test_a_bare_callable_dumper_is_recorded_and_flagged_as_undeclared(tmp_path):
    state = {"due": "2026-12-02T00:00:00Z"}

    def bare():  # rewrites a timestamp and declares nothing
        return fx._finish(fx.canonical(state), fx.BEAD_NORMALIZERS, None)

    run = lambda args: oc.CommandResult(0, "ok\n", "")  # noqa: E731
    case = oc.record_case(
        tmp_path / "c",
        name="x",
        operation="config.path",
        args=["config", "path"],
        runner=run,
        effects_dumper=bare,
    )
    assert set(case.effects_loosenings) == {"effects:undeclared:effects_dumper"}
    state["due"] = "2031-01-01T00:00:00Z"
    report = oc.replay_case(tmp_path / "c" / "config.path", "x", run, effects_dumper=bare)
    first = report.summary().splitlines()[0]
    assert first.startswith("FLAGGED[") and "effects:undeclared:effects_dumper" in first
    entry = json.loads((tmp_path / "c" / "config.path" / "cases.json").read_text())["cases"]["x"]
    assert "effects:undeclared:effects_dumper" in entry["effects_loosenings"]
    declared = oc.replay_case(
        tmp_path / "c" / "config.path", "x", run, effects_dumper=fx.Dumper(bare, {})
    )
    assert not declared.ok  # a Dumper that declares nothing is not the undeclared callable


def test_a_dumper_must_declare_its_loosenings():
    with pytest.raises(TypeError):
        fx.Dumper(lambda: "x\n")  # no silent "loosens nothing"
    for bad in (None, {"effects:x": 1}, ["effects:x"]):
        with pytest.raises(OracleError, match="loosenings"):
            fx.Dumper(lambda: "x\n", bad)
    assert fx.compose(cfg=fx.Dumper(lambda: "x\n", {})).loosenings == {}


def test_recorded_loosenings_need_a_dumper_on_replay(tmp_path):
    run = lambda args: oc.CommandResult(0, "ok\n", "")  # noqa: E731
    dumper = fx.Dumper(lambda: "", {"effects:x": "1"})  # an empty dump, loosened all the same
    oc.record_case(
        tmp_path / "c",
        name="x",
        operation="config.path",
        args=["config", "path"],
        runner=run,
        effects_dumper=dumper,
    )
    report = oc.replay_case(tmp_path / "c" / "config.path", "x", run, effects_dumper=None)
    assert not report.ok and any("no dumper supplied" in p for p in report.problems)


def test_recording_refuses_effects_that_differ_between_runs(tmp_path):
    import itertools

    n = itertools.count()
    with pytest.raises(oc.UnstableRecording):
        oc.record_case(
            tmp_path / "c",
            name="x",
            operation="config.path",
            args=["config", "path"],
            runner=lambda args: oc.CommandResult(0, "ok\n", ""),
            effects_dumper=lambda: f"{next(n)}\n",
        )


# --- beads with a scripted reader --------------------------------------------------------------


def _reader(rows, gates=()):
    """A fixed store: every id in it pre-exists when a dumper is built on it."""
    return _live({"rows": rows, "gates": gates})


def _live(state):
    """A store whose rows (``state['rows']`` / ``state['gates']``) can change after the build."""

    def read(*args):
        if args[0] == "list":
            return [dict(r) for r in state["rows"]]
        if args[0] == "show":  # bd show ID... --include-comments: one row per id, in order
            ids = [a for a in args[1:] if a != fx.INCLUDE_COMMENTS]
            return [dict(next(r for r in state["rows"] if r["id"] == i)) for i in ids]
        return [dict(g) for g in state.get("gates", ())]

    return read


def _after(rows, *, before=(), gates=(), **options):
    """The dump of ``rows`` (and ``gates``) by a dumper whose snapshot saw ``before``: every other
    id was minted by the run."""
    state = {"rows": list(before), "gates": []}
    dumper = _now(_live(state), **options)
    state["rows"], state["gates"] = list(rows), list(gates)
    return dumper()


def _now(read, **options):
    """A bead dumper over ``read`` with its snapshot taken now (after setup, before the run)."""
    dumper = fx.beads_dump(Path("."), read=read, **options)
    dumper.before_run()
    return dumper


def _bead(bead_id, title, **kw):
    return {"id": bead_id, "title": title, "issue_type": "task", "status": "open", **kw}


def test_beads_dump_unreadable_fixture_raises_not_empty():
    with pytest.raises(OracleError):  # taking the id snapshot
        _now(lambda *a: None)
    with pytest.raises(OracleError):
        _now(lambda *a: None if a[0] == "gate" else [])
    state = {"rows": [], "gates": [], "broken": False}
    live = _live(state)
    dumper = _now(lambda *a: None if state["broken"] else live(*a))
    state["broken"] = True
    with pytest.raises(OracleError):  # at dump time
        dumper()


def test_beads_dump_reads_every_bead_in_one_bd_show_and_refuses_missing_comments():
    """bh-pxwg1m: one ``bd show ID... --include-comments`` for every row and its comments,
    whatever the bead count. The comments come from it, ``comments_omitted`` is what the plain
    ``bd show`` sets, and a counted comment that does not come back, a stray row and a missing
    row all fail."""
    calls = []
    rows = [_bead("bh-1", "a", comment_count=1), _bead("bh-2", "b", comment_count=0)]
    note = {"id": "c-1", "issue_id": "bh-1", "author": "Fixture", "text": "hi"}

    def store(with_note=True):
        def read(*args):
            calls.append(args)
            if args[0] == "list":
                return [dict(r) for r in rows]
            if args[0] == "show":
                assert args[-1] == fx.INCLUDE_COMMENTS
                out = [dict(r) for r in rows]
                if with_note:
                    out[0]["comments"] = [note]
                return out
            return []

        return read

    dumped = json.loads(fx.beads_dump(Path("."), read=store(), alias_ids=False)())
    assert dumped["beads"]["bh-1"]["comments"] == [{k: v for k, v in note.items() if k != "id"}]
    assert dumped["beads"]["bh-1"]["comments_omitted"] is True
    assert dumped["beads"]["bh-2"]["comments"] == []
    assert "comments_omitted" not in dumped["beads"]["bh-2"]
    assert calls == [
        ("list", "--all", "--limit", "0"),
        ("show", "bh-1", "bh-2", fx.INCLUDE_COMMENTS),
        ("gate", "list", "--all"),
    ]
    with pytest.raises(OracleError, match="comment_count 1 but no comments"):
        fx.beads_dump(Path("."), read=store(with_note=False), alias_ids=False)()

    def answering(shown):
        def read(*args):
            if args[0] == "show":
                return shown
            return [dict(r) for r in rows] if args[0] == "list" else []

        return read

    with pytest.raises(OracleError, match="unexpected or repeated row 'bh-9'"):
        fx.beads_dump(Path("."), read=answering([_bead("bh-9", "x")]), alias_ids=False)()
    with pytest.raises(OracleError, match="unexpected or repeated row 'bh-2'"):
        twice = [dict(rows[1]), dict(rows[1])]
        fx.beads_dump(Path("."), read=answering(twice), alias_ids=False)()
    with pytest.raises(OracleError, match=r"no row for \['bh-1'\]"):
        fx.beads_dump(Path("."), read=answering([dict(rows[1])]), alias_ids=False)()


def test_bead_ids_are_snapshotted_before_each_run_not_when_the_dumper_is_built(tmp_path):
    state = {"rows": [], "gates": []}
    dumper = fx.beads_dump(Path("."), read=_live(state))  # built BEFORE the fixture's beads
    twins = [_bead("bh-aaa", "twin"), _bead("bh-zzz", "twin")]
    state["rows"] = list(twins)  # fixture setup
    with pytest.raises(OracleError, match="no id snapshot"):
        dumper()  # dumping by hand without the snapshot fails loudly

    def claim(target):
        def run(args):
            state["rows"] = [
                {**r, "status": "in_progress"} if r["id"] == target else dict(r) for r in twins
            ]
            return oc.CommandResult(0, "ok\n", "")

        return run

    def reset():
        state["rows"] = list(twins)

    case = oc.record_case(
        tmp_path / "c",
        name="x",
        operation="config.path",
        args=["config", "path"],
        runner=claim("bh-aaa"),
        reset=reset,
        effects_dumper=dumper,
    )
    assert '"bh-aaa"' in case.effects  # snapshotted after the setup: the twins stay raw
    reset()
    folder = tmp_path / "c" / "config.path"
    assert oc.replay_case(folder, "x", claim("bh-aaa"), effects_dumper=dumper).ok
    reset()
    wrong = oc.replay_case(folder, "x", claim("bh-zzz"), effects_dumper=dumper)
    assert any("effects differ" in p for p in wrong.problems)


def test_a_label_may_not_equal_an_id_minted_by_the_run():
    rows = [_bead("bh-1", "a"), _bead("bh-2", "b")]
    with pytest.raises(OracleError, match="itself a bead id"):
        _after([*rows, _bead("bh-3", "c")], before=rows, fixed_ids={"bh-1": "bh-3"})


def test_beads_dump_catches_wrong_label_actor_and_dependency_direction():
    dep = [{"id": "bh-2", "dependency_type": "blocks"}]
    good = [_bead("bh-1", "a", labels=["x"], assignee="me", dependencies=dep), _bead("bh-2", "b")]
    base = _now(_reader(good))()
    wrong_label = [
        _bead("bh-1", "a", labels=["y"], assignee="me", dependencies=dep),
        _bead("bh-2", "b"),
    ]
    wrong_actor = [
        _bead("bh-1", "a", labels=["x"], assignee="you", dependencies=dep),
        _bead("bh-2", "b"),
    ]
    reversed_dep = [
        _bead("bh-1", "a", labels=["x"], assignee="me"),
        _bead("bh-2", "b", dependencies=[{"id": "bh-1", "dependency_type": "blocks"}]),
    ]
    for bad in (wrong_label, wrong_actor, reversed_dep):
        assert _now(_reader(bad))() != base


def test_preexisting_ids_stay_raw_so_acting_on_the_wrong_existing_bead_shows():
    # Two identical beads exist before the run; the right port claims bh-aaa, a wrong one bh-zzz.
    good = [_bead("bh-aaa", "twin", status="in_progress", assignee="me"), _bead("bh-zzz", "twin")]
    bad = [_bead("bh-aaa", "twin"), _bead("bh-zzz", "twin", status="in_progress", assignee="me")]
    before = [_bead("bh-aaa", "twin"), _bead("bh-zzz", "twin")]
    one, two = _after(good, before=before), _after(bad, before=before)
    assert one != two
    assert "bh-aaa" in one and "bead-1" not in one  # nothing here was minted by the run


def test_alias_ordinals_follow_content_not_raw_ids():
    def rows(first, second):
        return [
            _bead(first, "State change", labels=["L"]),
            _bead(second, "State change"),
        ]

    one = _after(rows("bh-aaa", "bh-zzz"))
    two = _after(rows("bh-zzz", "bh-aaa"))
    assert one == two  # the labelled one is bead-N in both, whichever raw id it got
    swapped = [_bead("bh-aaa", "State change"), _bead("bh-zzz", "State change", labels=["L"])]
    assert _after(swapped) == one


def test_alias_ties_are_split_by_the_neighbours_not_the_raw_ids():
    # The children are identical but for their parent; the parents differ only in their title.
    def children(x, z, p, q):
        return [
            _bead(x, "child", parent=p),
            _bead(z, "child", parent=q),
            _bead(p, "P"),
            _bead(q, "Q"),
        ]

    one = _after(children("bh-aaa", "bh-zzz", "bh-p", "bh-q"))
    assert one == _after(children("bh-zzz", "bh-aaa", "bh-p", "bh-q"))
    assert one == _after(children("bh-aaa", "bh-zzz", "bh-q2", "bh-p2"))

    # The parents are identical; only the child that names one of them is labelled (an in-edge).
    def parents(p, q):
        return [
            _bead("bh-c1", "child", parent=p, labels=["L"]),
            _bead("bh-c2", "child", parent=q),
            _bead(p, "P"),
            _bead(q, "P"),
        ]

    assert _after(parents("bh-p", "bh-q")) == _after(parents("bh-q", "bh-p"))


def _permuted(make, ids):
    """``make(*perm)`` dumped for every rotation of ``ids`` and of its reverse (a fixed sample of
    raw-id orders), as a set of distinct dumps."""
    orders = [ids[n:] + ids[:n] for n in range(len(ids))]
    orders += [list(reversed(o)) for o in orders]
    return {_after(make(*perm)) for perm in orders}


def test_alias_orders_ties_whose_order_shows_without_the_raw_ids():
    # Two identical epics, each with an identical child: refinement alone ties both pairs, and
    # the raw ids decided which child named which epic's alias. Individualising settles it.
    def two_epics(e1, e2, c1, c2):
        return [
            _bead(e1, "E"),
            _bead(e2, "E"),
            _bead(c1, "C", parent=e1),
            _bead(c2, "C", parent=e2),
        ]

    assert len(_permuted(two_epics, ["bh-a1", "bh-b2", "bh-c3", "bh-d4"])) == 1

    # Two triangles of identical beads, each naming the next (colour refinement cannot split them).
    def triangles(*ids):
        def ring(three):
            return [
                _bead(
                    i,
                    "same",
                    dependencies=[{"id": three[(n + 1) % 3], "dependency_type": "related"}],
                )
                for n, i in enumerate(three)
            ]

        return ring(ids[:3]) + ring(ids[3:])

    assert len(_permuted(triangles, ["bh-a", "bh-b", "bh-c", "bh-d", "bh-e", "bh-f"])) == 1


def test_alias_search_gives_up_with_a_remedy_the_caller_can_use(monkeypatch):
    def two_epics(e1, e2, c1, c2):
        return [
            _bead(e1, "E"),
            _bead(e2, "E"),
            _bead(c1, "C", parent=e1),
            _bead(c2, "C", parent=e2),
        ]

    monkeypatch.setattr(fx, "ALIAS_SEARCH_BUDGET", 0)
    with pytest.raises(OracleError, match="alias_ids=False or make the entities distinguishable"):
        _after(two_epics("bh-a1", "bh-b2", "bh-c3", "bh-d4"))
    out = fx.beads_dump(
        Path("."), read=_reader(two_epics("bh-a1", "bh-b2", "bh-c3", "bh-d4")), alias_ids=False
    )()
    assert "bh-a1" in out  # the remedy named in the error works


def test_alias_keeps_fixture_ids_labelled_and_hierarchical_suffixes():
    rows = [_bead("bh-epic", "epic"), _bead("bh-new1", "new"), _bead("bh-new1.1", "child")]
    rows.append(_bead("bh-epic.1", "state change"))
    out = json.loads(_after(rows, before=rows[:1], fixed_ids={"bh-epic": "<EPIC>"}))
    assert sorted(out["beads"]) == ["<EPIC>", "<EPIC>.1", "bead-1", "bead-1.1"]
    dumper = fx.beads_dump(Path("."), read=_reader(rows[:1]), fixed_ids={"bh-epic": "<EPIC>"})
    assert "effects:fixture-id:<EPIC>" in dumper.loosenings


@pytest.mark.parametrize(
    ("fixed", "why"),
    [
        ({"bh-1": "bead-1"}, "shape of a minted alias"),
        ({"bh-1": "gate-2.1"}, "shape of a minted alias"),
        ({"bh-1": "<F>", "bh-2": "<F>"}, "more than one id"),
        ({"bh-1": "bh-2"}, "itself a bead id"),
        ({"bh-1": ""}, "non-empty"),
        ({"bh-1": "<0>"}, "refinement token"),
        ({"bh-1": "<SELF>"}, "refinement token"),
        ({"bh-1": "<TARGET>"}, "refinement token"),
        ({"bh-9": "<GONE>"}, "not in the store"),
    ],
)
def test_fixed_ids_labels_are_validated(fixed, why):
    rows = [_bead("bh-1", "a"), _bead("bh-2", "b")]
    with pytest.raises(OracleError, match=why):
        _now(_reader(rows), fixed_ids=fixed)


def test_volatile_bead_keys_are_dropped_at_the_top_level_and_declared():
    one = _after([_bead("bh-1", "a", updated_at="x", revision="1")])
    two = _after([_bead("bh-2", "a", updated_at="y", revision="2")])
    assert one == two
    dumper = fx.beads_dump(Path("."), read=_reader([]))
    assert "effects:volatile-keys:top-level" in dumper.loosenings


@pytest.mark.parametrize(
    "key", ["labels", "comments", "dependencies", "dependents", "started_at", "revision"]
)
def test_nested_structural_and_volatile_keys_are_effects(key):
    def dump(value):
        rows = [_bead("bh-1", "a", metadata={key: [value], "keep": 1})]
        return _now(_reader(rows))()

    assert dump("x") != dump("y")


def test_dependents_are_compared_as_edges_and_the_projection_is_declared():
    def dump(dependents):
        return _now(_reader([_bead("bh-1", "a", dependents=dependents)]))()

    assert dump([{"id": "ext-9", "dependency_type": "blocks"}]) != dump([])
    edges = json.loads(dump([{"id": "ext-9", "dependency_type": "blocks"}]))["beads"]["bh-1"]
    assert edges["dependents"] == [["ext-9", "blocks", "bh-1"]]
    assert "effects:dependency-edges" in fx.beads_dump(Path("."), read=_reader([])).loosenings


def test_a_nested_gate_key_is_an_effect():
    def dump(revision):
        gate = {"id": "g-1", "title": "t", "metadata": {"revision": revision}}
        return _now(_reader([], gates=[gate]))()

    assert dump(1) != dump(2)


def test_the_lease_length_is_an_effect_though_its_timestamps_are_normalized():
    def dump(expires):
        row = _bead("bh-1", "a", heartbeat_at="2026-12-01T10:00:00Z", lease_expires_at=expires)
        return _now(_reader([row]))()

    short, long = dump("2026-12-01T10:10:00Z"), dump("2026-12-01T11:00:00Z")
    assert short != long
    assert json.loads(short)["beads"]["bh-1"]["derived:lease_seconds"] == 600


# --- real bd store -----------------------------------------------------------------------------


@FENCED
def test_beads_dump_covers_deps_labels_comments_gates_and_is_stable(world):
    hive = make_hive(world)
    repo = hive.main
    old = beads.create(repo, "existing")
    dump = fx.beads_dump(repo)
    dump.before_run()  # after the fixture setup, before the "run": only ``old`` pre-exists
    a = beads.create(repo, "alpha")
    b = beads.create(repo, "beta")
    beads.dep_add(repo, a, b)
    beads.bd("label", "add", a, "x", cwd=repo, capture=True)
    beads.bd("comments", "add", a, "hello", cwd=repo, capture=True)
    beads.bd("create", "gate-one", "--type", "gate", cwd=repo, capture=True)
    assert {"effects:alias-ids", "effects:volatile-keys:top-level", "effects:comment-ids"} <= set(
        dump.loosenings
    )
    first = dump()
    assert dump() == first
    report = json.loads(first)
    (alpha_id,) = [k for k, v in report["beads"].items() if v["title"] == "alpha"]
    (beta_id,) = [k for k, v in report["beads"].items() if v["title"] == "beta"]
    alpha = report["beads"][alpha_id]
    assert alpha["labels"] == ["x"]
    assert alpha["dependencies"] == [[alpha_id, "blocks", beta_id]]
    assert alpha["comments"] == [{"author": "Human Dev", "issue_id": alpha_id, "text": "hello"}]
    assert "created_at" not in alpha and a not in first and b not in first
    assert old in report["beads"]  # a pre-existing id stays raw
    assert [g["title"] for g in report["gates"]] == ["gate-one"]
    beads.bd("comments", "add", a, "again", cwd=repo, capture=True)
    assert dump() != first


# --- the World's config layers -----------------------------------------------------------------


def test_world_config_layers_use_the_worlds_env_and_refuse_a_path_outside_it(world, monkeypatch):
    layers = fx.world_config_layers(world)
    assert layers == {"host": world.cfg_path, "fleet": world.home / "hq" / "fleet.yaml"}
    monkeypatch.setenv("BH_HOME", str(world.tmp.parent / "not-the-world"))
    assert fx.world_config_layers(world) == layers  # the World's BH_HOME, not the ambient one
    monkeypatch.setenv("BH_HQ", str(world.tmp.parent / "elsewhere"))
    with pytest.raises(OracleError, match="outside the World"):
        fx.world_config_layers(world)


# --- acceptance: a port that prints the right stdout but skips the effect ----------------------


def _bh():
    return Path(sys.executable).parent / "bh"


def _canned(real_stdout):
    """The 'port': prints exactly what the real command printed and does nothing."""

    def run(args):
        return oc.CommandResult(0, real_stdout, "")

    return run


@FENCED
def test_config_set_effects_catch_a_port_that_skips_the_write(tmp_path, world, monkeypatch):
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    real = oc.subprocess_runner([str(_bh())], env=dict(os.environ))
    layers = fx.world_config_layers(world)
    assert layers["fleet"].name == "fleet.yaml" and layers["fleet"].parent.name == "hq"
    scrub = {str(world.tmp): "<WORLD>"}
    dumper = fx.config_layers_dump(layers, scrub=scrub)
    original = world.cfg_path.read_text()
    root = tmp_path / "corpus"

    case = oc.record_case(
        root,
        name="set",
        operation="config.set",
        args=["config", "set", "otel.enabled", "true"],
        runner=real,
        normalizers=["worktree-path", "timestamp"],
        reset=lambda: world.cfg_path.write_text(original),
        effects_dumper=dumper,
    )
    assert "otel" in case.effects and case.effects == dumper()
    folder = root / "config.set"

    world.cfg_path.write_text(original)
    assert oc.replay_case(folder, "set", real, effects_dumper=dumper).ok

    world.cfg_path.write_text(original)
    report = oc.replay_case(folder, "set", _canned(case.stdout), effects_dumper=dumper)
    assert not report.ok
    assert any("effects differ" in p for p in report.problems)
    assert not any("stdout differs" in p for p in report.problems)  # the stdout was right


@FENCED
def test_work_claim_effects_catch_a_port_that_skips_the_claim(tmp_path, world, monkeypatch):
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    monkeypatch.setenv("BH_DEV", "dev/oracle")
    hive = make_hive(world)
    bead = beads.create(hive.main, "claimable")
    env = dict(os.environ)
    real = oc.subprocess_runner([str(_bh())], env=env, cwd=hive.main)
    scrub = {str(world.tmp): "<WORLD>", bead: "<BEAD>"}
    dumper = fx.compose(
        beads=fx.beads_dump(hive.main, fixed_ids={bead: "<BEAD>"}),
        git=fx.git_dump(hive.main, scrub=scrub),
    )
    dumper.before_run()
    before = dumper()

    def unclaim():
        """Put the fixture back: release the claim, drop the worktree, branch and its traces."""
        for extra in ([], ["--rm"]):
            real(["work", "abandon", bead, *extra])
        beads.bd("label", "remove", bead, "review:abandoned", cwd=hive.main, capture=True)
        _git(hive.main, "branch", "-D", f"wt/bead/issue/{bead}")
        _git(hive.main, "config", "--unset", "extensions.worktreeConfig")

    root = tmp_path / "corpus"
    case = oc.record_case(
        root,
        name="claim",
        operation="work.claim",
        args=["work", "claim", bead, "--as", "dev/oracle"],
        runner=real,
        normalizers=["worktree-path", "timestamp", "revision-hash"],
        reset=unclaim,
        effects_dumper=dumper,
    )
    assert case.status == 0, case.stderr
    assert "in_progress" in case.effects
    assert "wt/bead/issue/<BEAD>" in case.effects  # the branch name is a real effect
    assert '"derived:lease_seconds"' in case.effects  # the claim's lease length, stable per run
    assert '"merge_base": "commit-1"' in case.effects  # the bead branch forks from main
    assert "effects:alias-oids" in case.effects_loosenings
    assert dumper() == case.effects  # identical across runs
    folder = root / "work.claim"

    unclaim()
    assert dumper() == before  # the reset really restores the fixture
    assert oc.replay_case(folder, "claim", real, effects_dumper=dumper).ok

    unclaim()
    report = oc.replay_case(folder, "claim", _canned(case.stdout), effects_dumper=dumper)
    assert not report.ok
    assert any("effects differ" in p for p in report.problems)
    assert not any("stdout differs" in p for p in report.problems)  # the stdout was right
