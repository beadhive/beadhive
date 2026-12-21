"""bh-ggzzgt.4: push the validate ref, verify the wrapper, prune, push-target choke point."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from beadhive.modules.config.contracts import RemoteValidationConfig
from beadhive.modules.work.application import remote_push as rp
from beadhive.modules.work.contracts.remote_backend import RunRef
from beadhive.modules.work.domain.remote_validation import (
    LEGACY_REF_PREFIX,
    REQUEST_PATH,
    parse_request,
)

TOKEN = "ghp_DUMMYTOKENDUMMYTOKEN0123456789"
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def sh(repo: Path, *args: str, env: dict | None = None) -> str:
    import os

    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **ENV, **(env or {})},
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    sh(work, "init", "-q", "-b", "main")
    sh(work, "config", "commit.gpgsign", "false")
    (work / "a.txt").write_text("a\n")
    sh(work, "add", "a.txt")
    sh(work, "commit", "-q", "-m", "feat: c")
    return work


@pytest.fixture
def bare(tmp_path):
    path = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", str(path))
    return path


def cfg(**kw) -> RemoteValidationConfig:
    base = dict(enabled=True, repository="o/r", keys=["unit", "stateful"], shards={"stateful": 4})
    return RemoteValidationConfig(**{**base, **kw})


class Spy:
    """A runner that records every git call and delegates to the real git (or refuses)."""

    def __init__(self, real=True):
        self.calls: list[list[str]] = []
        self.real = real

    def __call__(self, args, *, cwd, env=None, input=None):
        self.calls.append(list(args))
        if not self.real:
            raise AssertionError(f"unexpected git call: {args}")
        import os

        done = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env={**os.environ, **ENV, **(env or {})},
            input=input,
            capture_output=True,
            text=True,
            check=False,
        )
        return rp.GitResult(done.returncode, done.stdout, done.stderr)


def head(repo):
    return sh(repo, "rev-parse", "HEAD")


def push(repo, bare, **kw):
    return rp.push_validate_ref(
        kw.pop("config", cfg()),
        repo=repo,
        bead="bh-x1",
        commit=head(repo),
        requester="dev/t",
        remote=str(bare),
        runner=kw.pop("runner", Spy()),
        clock=lambda: NOW,
        **kw,
    )


def test_disabled_makes_no_git_call_and_no_network(repo, bare):
    spy = Spy(real=False)
    got = rp.push_validate_ref(
        cfg(enabled=False),
        repo=repo,
        bead="bh-x1",
        commit=head(repo),
        requester="d",
        remote=str(bare),
        runner=spy,
    )
    assert got is None and spy.calls == []
    assert (
        rp.prune_validate_refs(cfg(enabled=False), repo=repo, runner=spy) == [] and spy.calls == []
    )
    assert sh(bare, "for-each-ref") == ""


def test_enabled_pushes_exactly_one_wrapper_ref(repo, bare):
    c = head(repo)
    ref = push(repo, bare)
    refs = sh(bare, "for-each-ref", "--format=%(refname) %(objectname)").splitlines()
    assert refs == [f"refs/heads/bh/validate/bh-x1-{c[:12]} {ref.head_sha}"]
    assert ref.ref == f"refs/heads/bh/validate/bh-x1-{c[:12]}"
    w = ref.head_sha
    assert sh(bare, "rev-list", "--parents", "-n1", w).split() == [w, c]
    assert (ref.commit, ref.tree, ref.bead, ref.repository) == (
        c,
        sh(repo, "rev-parse", "HEAD^{tree}"),
        "bh-x1",
        "o/r",
    )
    # tree = C's tree + the request file, nothing else
    assert sh(bare, "diff-tree", "-r", "--name-status", c, w) == f"A\t{REQUEST_PATH}"
    req = parse_request(json.loads(sh(bare, "show", f"{w}:{REQUEST_PATH}")))
    assert (req.commit, req.tree, req.bead) == (c, ref.tree, "bh-x1")
    assert [(k.key, k.shards) for k in req.keys] == [("unit", 1), ("stateful", 4)]
    # the local branch, index and working tree are untouched
    assert sh(repo, "status", "--porcelain") == "" and sh(repo, "branch", "--list") == "* main"
    rp.verify_wrapper(Spy(), repo, ref)


def test_repush_reuses_the_same_ref(repo, bare):
    first = push(repo, bare)
    second = rp.push_validate_ref(
        cfg(),
        repo=repo,
        bead="bh-x1",
        commit=head(repo),
        requester="d",
        remote=str(bare),
        runner=Spy(),
        clock=lambda: NOW + timedelta(seconds=5),
    )
    assert first.ref == second.ref and first.head_sha != second.head_sha
    assert len(sh(bare, "for-each-ref").splitlines()) == 1


def test_an_enabled_but_unusable_section_is_refused(repo, bare):
    spy = Spy(real=False)
    with pytest.raises(rp.RemotePushError, match="unusable"):
        push(repo, bare, config=cfg(repository=""), runner=spy)
    assert spy.calls == []


def test_parent_check_refuses_when_the_parent_is_not_c(repo, bare):
    ref = push(repo, bare)
    (repo / "b.txt").write_text("b\n")
    sh(repo, "add", "b.txt")
    sh(repo, "commit", "-q", "-m", "feat: other")
    other = head(repo)
    forged = RunRef(**{**ref.__dict__, "commit": other})
    with pytest.raises(rp.WrapperMismatch, match="parents"):
        rp.verify_wrapper(Spy(), repo, forged)


def test_parent_check_refuses_two_parents(repo, bare):
    ref = push(repo, bare)
    other = sh(repo, "commit-tree", ref.tree, "-m", "x")
    w2 = sh(
        repo,
        "commit-tree",
        sh(repo, "rev-parse", f"{ref.head_sha}^{{tree}}"),
        "-p",
        ref.commit,
        "-p",
        other,
        "-m",
        "w",
    )
    with pytest.raises(rp.WrapperMismatch, match="parents"):
        rp.verify_wrapper(Spy(), repo, RunRef(**{**ref.__dict__, "head_sha": w2}))


def test_verify_refuses_a_wrapper_that_changes_more_than_the_request_file(repo, bare):
    ref = push(repo, bare)
    idx = {"GIT_INDEX_FILE": str(repo / ".git" / "evil-index")}
    sh(repo, "read-tree", ref.head_sha, env=idx)
    evil_blob = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
        input="evil\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    sh(repo, "update-index", "--add", "--cacheinfo", f"100644,{evil_blob},a.txt", env=idx)
    tree = sh(repo, "write-tree", env=idx)
    w = sh(repo, "commit-tree", tree, "-p", ref.commit, "-m", "w")
    with pytest.raises(rp.WrapperMismatch, match="differs"):
        rp.verify_wrapper(Spy(), repo, RunRef(**{**ref.__dict__, "head_sha": w}))


def test_verify_refuses_a_request_naming_another_commit(repo, bare):
    ref = push(repo, bare)
    with pytest.raises(rp.WrapperMismatch):
        rp.verify_wrapper(Spy(), repo, RunRef(**{**ref.__dict__, "bead": "bh-other"}))


@pytest.mark.parametrize(
    "target",
    [
        "refs/heads/main",
        "refs/heads/validate",
        "refs/tags/bh/validate/bh-x1-0123456789ab",
        "refs/heads/bh/validate/../main",
        "refs/heads/bh/validate/not-a-ref",
        "refs/dolt/data",
        "refs/heads/wt/bead/issue/x",
    ],
)
def test_a_push_target_outside_validate_is_refused_before_git_runs(repo, bare, target):
    spy = Spy(real=False)
    with pytest.raises(rp.RemotePushError, match="refusing to push"):
        rp._push(spy, repo, str(bare), [(target, "a" * 40)], prefix="refs/heads/bh/validate/")
    with pytest.raises(rp.RemotePushError, match="refusing to push"):
        rp._push(spy, repo, str(bare), [(target, None)], prefix="refs/heads/bh/validate/")
    assert spy.calls == []


def test_one_bad_target_refuses_the_whole_push(repo, bare):
    spy = Spy(real=False)
    good = "refs/heads/bh/validate/bh-x1-0123456789ab"
    with pytest.raises(rp.RemotePushError):
        rp._push(
            spy,
            repo,
            str(bare),
            [(good, "a" * 40), ("refs/heads/main", "a" * 40)],
            prefix="refs/heads/bh/validate/",
        )
    assert spy.calls == []


def test_a_prefix_outside_validate_is_refused():
    with pytest.raises(rp.RemotePushError):
        rp.assert_validate_target("refs/heads/x/bh-x1-0123456789ab", prefix="refs/heads/x/")


def test_every_push_the_module_makes_stays_in_the_validate_namespace(repo, bare):
    spy = Spy()
    push(repo, bare, runner=spy)
    pushes = [c for c in spy.calls if c[0] == "push"]
    assert len(pushes) == 1
    assert all(
        spec.split(":", 1)[1].startswith("refs/heads/bh/validate/") for spec in pushes[0][3:]
    )
    assert "--no-verify" not in sum(spy.calls, [])


def _stale_ref(repo, bare, name, when):
    env = {
        "GIT_COMMITTER_DATE": f"{int(when.timestamp())} +0000",
        "GIT_AUTHOR_DATE": f"{int(when.timestamp())} +0000",
    }
    tree = sh(repo, "rev-parse", "HEAD^{tree}")
    sha = sh(repo, "commit-tree", tree, "-m", name, env=env)
    sh(repo, "push", "-q", str(bare), f"{sha}:{name}")
    return name


def test_prune_deletes_only_old_validate_refs_with_an_injected_clock(repo, bare):
    old = _stale_ref(
        repo, bare, "refs/heads/bh/validate/bh-a-aaaaaaaaaaaa", NOW - timedelta(days=8)
    )
    edge = _stale_ref(
        repo, bare, "refs/heads/bh/validate/bh-b-bbbbbbbbbbbb", NOW - timedelta(days=6, hours=23)
    )
    new = _stale_ref(
        repo, bare, "refs/heads/bh/validate/bh-c-cccccccccccc", NOW - timedelta(hours=1)
    )
    # outside the namespace, however old, is never touched
    other = _stale_ref(repo, bare, "refs/heads/main", NOW - timedelta(days=400))
    junk = _stale_ref(repo, bare, "refs/heads/bh/validate/free-form", NOW - timedelta(days=400))
    gone = rp.prune_validate_refs(
        cfg(), repo=repo, remote=str(bare), runner=Spy(), clock=lambda: NOW
    )
    assert gone == [old]
    left = sh(bare, "for-each-ref", "--format=%(refname)").splitlines()
    assert sorted(left) == sorted([edge, new, other, junk])
    assert sh(repo, "for-each-ref", "refs/bh-validate-prune/") == ""  # local scratch cleaned


def test_prune_honours_a_shorter_window_and_an_empty_remote(repo, bare):
    assert (
        rp.prune_validate_refs(cfg(), repo=repo, remote=str(bare), runner=Spy(), clock=lambda: NOW)
        == []
    )
    young = _stale_ref(
        repo, bare, "refs/heads/bh/validate/bh-a-aaaaaaaaaaaa", NOW - timedelta(days=2)
    )
    gone = rp.prune_validate_refs(
        cfg(prune_after_days=1), repo=repo, remote=str(bare), runner=Spy(), clock=lambda: NOW
    )
    assert gone == [young]


# ---- a configured ref_base and the legacy migration (bh-am7yv4) ------------------------------


def _wrapper_ref(repo, bare, name, when, subject=rp.WRAPPER_SUBJECT):
    env = {
        "GIT_COMMITTER_DATE": f"{int(when.timestamp())} +0000",
        "GIT_AUTHOR_DATE": f"{int(when.timestamp())} +0000",
    }
    tree = sh(repo, "rev-parse", "HEAD^{tree}")
    sha = sh(repo, "commit-tree", tree, "-p", "HEAD", "-m", subject, env=env)
    sh(repo, "push", "-q", str(bare), f"{sha}:{name}")
    return name


def test_a_configured_base_keeps_push_force_update_and_prune_under_it(repo, bare):
    alice = cfg(ref_base="refs/heads/alice/ci/")
    spy = Spy()
    first = push(repo, bare, config=alice, runner=spy)
    again = push(repo, bare, config=alice, runner=spy)  # a re-push force-updates the same ref
    assert first.ref == again.ref == f"refs/heads/alice/ci/bh-x1-{head(repo)[:12]}"
    pushed = [spec for call in spy.calls if call[0] == "push" for spec in call[3:]]
    assert pushed and all(
        spec.split(":", 1)[1].startswith("refs/heads/alice/ci/") for spec in pushed
    )
    outside = _stale_ref(
        repo, bare, "refs/heads/bh/validate/bh-a-aaaaaaaaaaaa", NOW - timedelta(days=400)
    )
    later = NOW + timedelta(days=8)
    gone = rp.prune_validate_refs(
        alice, repo=repo, remote=str(bare), runner=Spy(), clock=lambda: later
    )
    assert gone == [first.ref]
    left = sh(bare, "for-each-ref", "--format=%(refname)").splitlines()
    assert outside in left and first.ref not in left


def test_a_computed_ref_outside_the_base_is_refused_before_git_runs(repo, bare):
    spy = Spy(real=False)
    base = "refs/heads/alice/ci/"
    for target, prefix in (
        ("refs/heads/bh/validate/bh-x1-0123456789ab", "refs/heads/bh/validate/"),
        ("refs/heads/alice/bh-x1-0123456789ab", "refs/heads/alice/"),
    ):
        with pytest.raises(rp.RemotePushError, match="only refs/heads/alice/ci/\\* may be pushed"):
            rp._push(spy, repo, str(bare), [(target, "a" * 40)], prefix=prefix, base=base)
    with pytest.raises(rp.RemotePushError, match="at least one namespace segment"):
        rp.assert_validate_target(
            "refs/heads/bh-x1-0123456789ab", prefix="refs/heads/", base="refs/heads/"
        )
    assert spy.calls == []


@pytest.mark.parametrize(
    ("base", "rule"),
    [
        ("refs/heads/main/", "refs/heads/main"),
        ("refs/heads/wt/", "refs/heads/wt"),
        ("refs/heads/wt/bead/", "refs/heads/wt"),
        ("refs/tags/v/", "must start with refs/heads/"),
        ("refs/heads/a..b/", "valid ref name"),
        ("refs/heads/x.lock/", "valid ref name"),
    ],
)
def test_the_choke_point_re_applies_the_full_ref_base_limits(repo, bare, base, rule):
    """bh-am7yv4 review (hardening): a base that never passed config validation (here handed
    straight to the choke point) is refused with the config's own rule before git runs."""
    spy = Spy(real=False)
    ref = base + "bh-x1-0123456789ab"
    with pytest.raises(rp.RemotePushError, match=re.escape(rule)):
        rp._push(spy, repo, str(bare), [(ref, "a" * 40)], prefix=base, base=base)
    assert spy.calls == []


def test_the_legacy_sweep_deletes_only_exact_lane_wrappers_under_the_legacy_base(repo, bare):
    stranded = _wrapper_ref(
        repo, bare, "refs/heads/validate/bh-a-aaaaaaaaaaaa", NOW - timedelta(hours=1)
    )
    phase2 = _wrapper_ref(
        repo,
        bare,
        "refs/heads/validate/bh-b-bbbbbbbbbbbb",
        NOW - timedelta(days=30),
        subject=rp.PHASE2_WRAPPER_SUBJECT,
    )
    # Untouched: a nested legacy ref, a free-form name, a lane-shaped name that is not a lane
    # wrapper, and anything outside the legacy base.
    nested = _wrapper_ref(
        repo, bare, "refs/heads/validate/shadow/bh-c-cccccccccccc", NOW - timedelta(days=30)
    )
    free = _wrapper_ref(repo, bare, "refs/heads/validate/free-form", NOW - timedelta(days=30))
    foreign = _wrapper_ref(
        repo,
        bare,
        "refs/heads/validate/bh-d-dddddddddddd",
        NOW - timedelta(days=30),
        subject="feat: somebody else's branch",
    )
    main = _stale_ref(repo, bare, "refs/heads/main", NOW - timedelta(days=400))
    gone = rp.sweep_legacy_refs(cfg(), repo=repo, remote=str(bare), runner=Spy())
    assert gone == sorted([stranded, phase2])
    left = sh(bare, "for-each-ref", "--format=%(refname)").splitlines()
    assert sorted(left) == sorted([nested, free, foreign, main])
    assert sh(repo, "for-each-ref", "refs/bh-validate-prune/") == ""


def test_the_legacy_sweep_is_a_no_op_when_the_base_is_the_legacy_one(repo, bare):
    kept = _wrapper_ref(repo, bare, "refs/heads/validate/bh-a-aaaaaaaaaaaa", NOW)
    spy = Spy(real=False)
    legacy = cfg(ref_base=LEGACY_REF_PREFIX)
    assert rp.sweep_legacy_refs(legacy, repo=repo, remote=str(bare), runner=spy) == []
    # A pre-upgrade config (ref_prefix under the legacy base, no ref_base) keeps the legacy base
    # as its effective one, so it has nothing stranded to sweep either (bh-am7yv4 review).
    old_config = cfg(ref_prefix=LEGACY_REF_PREFIX)
    assert rp.ref_base_of(old_config) == LEGACY_REF_PREFIX
    assert rp.sweep_legacy_refs(old_config, repo=repo, remote=str(bare), runner=spy) == []
    assert rp.sweep_legacy_refs(cfg(enabled=False), repo=repo, remote=str(bare), runner=spy) == []
    assert spy.calls == []
    assert kept in sh(bare, "for-each-ref", "--format=%(refname)").splitlines()


def test_prune_with_legacy_also_sweeps_and_without_it_never_does(repo, bare):
    stranded = _wrapper_ref(repo, bare, "refs/heads/validate/bh-a-aaaaaaaaaaaa", NOW)
    plain = rp.prune_validate_refs(
        cfg(), repo=repo, remote=str(bare), runner=Spy(), clock=lambda: NOW
    )
    assert plain == []
    swept = rp.prune_validate_refs(
        cfg(), repo=repo, remote=str(bare), runner=Spy(), clock=lambda: NOW, legacy=True
    )
    assert swept == [stranded]


# ---- tokens never surface --------------------------------------------------------------------


def test_redact_strips_userinfo():
    url = f"https://x-access-token:{TOKEN}@example.invalid/o/r.git"
    assert TOKEN not in rp.redact(f"fatal: unable to access '{url}'") and "***@" in rp.redact(url)


def test_a_planted_token_never_reaches_logs_errors_or_records(repo, tmp_path, caplog):
    url = f"https://x-access-token:{TOKEN}@example.invalid/o/r.git"

    def failing(args, *, cwd, env=None, input=None):
        if args[0] == "push":
            return rp.GitResult(128, "", f"fatal: unable to access '{url}': could not resolve host")
        return Spy()(args, cwd=cwd, env=env, input=input)

    caplog.set_level(logging.DEBUG)
    with pytest.raises(rp.RemotePushError) as err:
        rp.push_validate_ref(
            cfg(),
            repo=repo,
            bead="bh-x1",
            commit=head(repo),
            requester="d",
            remote=url,
            runner=failing,
            clock=lambda: NOW,
        )
    assert TOKEN not in str(err.value) and TOKEN not in repr(err.value)
    assert TOKEN not in caplog.text and "***@" in caplog.text

    bare = tmp_path / "ok.git"
    sh(tmp_path, "init", "-q", "--bare", str(bare))
    caplog.clear()
    ref = rp.push_validate_ref(
        cfg(),
        repo=repo,
        bead="bh-x1",
        commit=head(repo),
        requester="d",
        remote=str(bare),
        runner=Spy(),
        clock=lambda: NOW,
    )
    assert TOKEN not in repr(ref) and TOKEN not in caplog.text
    assert TOKEN not in sh(bare, "show", f"{ref.head_sha}:{REQUEST_PATH}")


# ---- bh-ggzzgt.5: push an already-built request, delete one ref, a non-blocking runner -------


def _request(repo, **changes):
    from beadhive.modules.work.domain.remote_validation import KeyRequest, RemoteRequest

    fields = dict(
        tree=sh(repo, "rev-parse", "HEAD^{tree}"),
        commit=head(repo),
        bead="bh-x1",
        requester="dev/t",
        keys=(KeyRequest("docs"), KeyRequest("stateful", 2)),
        max_parallel=5,
    )
    return RemoteRequest(**{**fields, **changes})


def test_push_request_pushes_the_given_request_and_verifies_before_pushing(repo, bare):
    spy = Spy()
    request = _request(repo)
    ref = rp.push_request(
        cfg(), repo=repo, request=request, remote=str(bare), runner=spy, clock=lambda: NOW
    )
    assert ref.ref == f"refs/heads/bh/validate/bh-x1-{request.commit[:12]}"
    assert (ref.commit, ref.tree, ref.bead) == (request.commit, request.tree, request.bead)
    # The config's keys do not matter: the pushed request file is the backend's request.
    pushed = json.loads(sh(bare, "show", f"{ref.head_sha}:{REQUEST_PATH}"))
    assert parse_request(pushed) == request
    verbs = [call[0] for call in spy.calls]
    assert verbs.index("show") < verbs.index("push") and verbs.count("push") == 1


def test_push_request_refuses_a_disabled_or_unusable_section(repo, bare):
    spy = Spy(real=False)
    for config in (cfg(enabled=False), cfg(repository="")):
        with pytest.raises(rp.RemotePushError):
            rp.push_request(config, repo=repo, request=_request(repo), remote=str(bare), runner=spy)
    assert spy.calls == []


def test_delete_validate_ref_removes_exactly_that_ref(repo, bare):
    first = push(repo, bare)
    sh(repo, "commit", "-q", "--allow-empty", "-m", "feat: d")
    second = push(repo, bare)
    spy = Spy()
    rp.delete_validate_ref(cfg(), repo=repo, ref=first.ref, remote=str(bare), runner=spy)
    assert sh(bare, "for-each-ref", "--format=%(refname)", "refs/heads/") == second.ref
    assert spy.calls == [["push", "--quiet", str(bare), f":{first.ref}"]]


@pytest.mark.parametrize(
    "ref", ["refs/heads/main", "refs/heads/bh/validate/../main", "refs/tags/x"]
)
def test_delete_validate_ref_refuses_anything_else_before_git_runs(repo, bare, ref):
    spy = Spy(real=False)
    with pytest.raises(rp.RemotePushError, match="refusing to push"):
        rp.delete_validate_ref(cfg(), repo=repo, ref=ref, remote=str(bare), runner=spy)
    with pytest.raises(rp.RemotePushError, match="disabled"):
        rp.delete_validate_ref(
            cfg(enabled=False),
            repo=repo,
            ref="refs/heads/bh/validate/bh-x1-" + "a" * 12,
            runner=spy,
        )
    assert spy.calls == []


def test_run_git_never_waits_on_a_prompt(monkeypatch, tmp_path):
    seen: list[dict] = []

    def fake_run(argv, **kwargs):
        seen.append(kwargs)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(rp.subprocess, "run", fake_run)
    rp.run_git(["status"], cwd=tmp_path)
    rp.run_git(["hash-object", "--stdin"], cwd=tmp_path, input="x")
    assert seen[0]["stdin"] is subprocess.DEVNULL and "input" not in seen[0]
    assert seen[1]["input"] == "x" and "stdin" not in seen[1]
    for kwargs in seen:
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["env"]["GCM_INTERACTIVE"] == "never"


# ---- every git call is bounded (bh-og176l) ---------------------------------------------------


def test_run_git_passes_its_timeout_and_a_hang_becomes_a_failed_result(tmp_path, monkeypatch):
    seen = []

    def hang(cmd, **kw):
        seen.append(kw.get("timeout"))
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    runner = rp.bounded_git_runner(git_timeout=4, push_timeout=9)
    out = [runner(["push", "r"], cwd=tmp_path), runner(["ls-remote", "r"], cwd=tmp_path)]
    assert seen == [9, 4] and [r.returncode for r in out] == [124, 124]
    with pytest.raises(subprocess.TimeoutExpired):
        rp.run_git(["status"], cwd=tmp_path)  # the raw runner keeps the default bound, raises
    assert seen[-1] == rp.DEFAULT_GIT_TIMEOUT


def test_a_timed_out_prune_is_a_remote_push_error_not_a_hang(repo, bare, monkeypatch):
    def hang(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(rp.RemotePushError, match="timed out"):
        rp.prune_validate_refs(
            cfg(),
            repo=repo,
            remote=str(bare),
            runner=rp.bounded_git_runner(1, 1),
            clock=lambda: NOW,
        )
