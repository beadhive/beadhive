"""The container refresh's regenerate tier and retired-path rule (bh-eceyr0).

Generated-artifacts ADR, Amendment 1: A1.3-A1.6 (entries, refresh semantics, fail-closed rules,
execution environment), A1.8 (retired paths) and A1.11 (trailers and the tree audit). One test per
A1.15 row, each on a scratch hive under pytest's tmp_path with a fake generator, a fake resolver
and a fake check. Nothing touches the real checkout, its refresh, a remote or HQ, and no test
sleeps: a timeout is injected through the ``run_tier_command`` seam.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from beadhive import work_logic, worktree
from beadhive.run import run as real_run

BRANCH = "wt/bead/epic/ag-epic"
SUBJECT = f"chore(merge): refresh {BRANCH} from main"
RETIRED = "docs/design/module-inventory-v1.json"
BASE_LINES = [f"line {n}\n" for n in range(1, 11)]

# The fake generator: gen/out.txt is the digest of the files inputs.txt lists under src/. Every
# invocation appends one JSON line (argv and the environment names the tier controls) to a log
# OUTSIDE the tree, so a test can count runs without tripping rule 2.
GENERATOR = r"""
import hashlib, json, os, pathlib, subprocess, sys

mode, log, *opts = sys.argv[1:]
root = pathlib.Path.cwd()
keys = ("PYTHONPATH", "UV_FROZEN", "NO_COLOR", "OTEL_SDK_DISABLED", "VIRTUAL_ENV", "PYTHONHOME")
with open(log, "a") as handle:
    handle.write(json.dumps({"argv": sys.argv[1:], "env": {k: os.environ.get(k) for k in keys}}))
    handle.write("\n")

def digest():
    h = hashlib.sha256()
    for name in (root / "inputs.txt").read_text().split():
        h.update(name.encode() + b"\0" + (root / "src" / name).read_bytes())
    return h.hexdigest() + "\n"

out = root / "gen" / "out.txt"
if mode == "check":
    sys.exit(0 if "--red" not in opts and out.exists() and out.read_text() == digest() else 1)
if "--exit" in opts:
    sys.exit(3)
if "--noop" not in opts:
    out.write_text(digest())
if "--stray" in opts:
    (root / "stray.txt").write_text("untracked output\n")
if "--tracked" in opts:
    (root / "f.txt").write_text("edited by the generator\n")
if "--append" in opts:  # rewrites f.txt's bytes but keeps git's conflict markers
    with (root / "f.txt").open("a") as handle:
        handle.write("appended\n")
if "--stage" in opts:  # edits a file outside its globs AND stages it, hiding it from git diff
    (root / "f.txt").write_text("staged by the generator\n")
    subprocess.run(["git", "add", "f.txt"], check=True)
if "--switch" in opts:  # moves HEAD onto another branch that sits at the same commit
    subprocess.run(["git", "branch", "other"], check=True)
    subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/other"], check=True)
"""

# The fake resolver: concatenates ours and theirs (minus the base) into {ours}.
RESOLVER = r"""
import json, pathlib, sys

log, base, ours, theirs, path = sys.argv[1:]
with open(log, "a") as handle:
    handle.write(json.dumps({"argv": sys.argv[1:]}) + "\n")
b, o, t = (pathlib.Path(p).read_text().splitlines(True) for p in (base, ours, theirs))
pathlib.Path(ours).write_text("".join([*o, *(line for line in t if line not in b)]))
"""


def _git(*args, cwd):
    res = real_run(["git", *args], cwd=str(cwd), check=False, capture=True)
    assert res.returncode == 0, (args, res.stdout, res.stderr)
    return res.stdout


def _try_git(*args, cwd):
    return real_run(["git", *args], cwd=str(cwd), check=False, capture=True)


def _digest(root: Path) -> str:
    h = hashlib.sha256()
    for name in (root / "inputs.txt").read_text().split():
        h.update(name.encode() + b"\0" + (root / "src" / name).read_bytes())
    return h.hexdigest() + "\n"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _commit(root: Path, message: str, *, regen: bool = False, rm: tuple[str, ...] = ()) -> None:
    if regen:
        _write(root, "gen/out.txt", _digest(root))
    for path in rm:
        _git("rm", "-q", "--", path, cwd=root)
    _git("add", "-A", cwd=root)
    _git("commit", "-qm", message, cwd=root)


class Hive:
    """A scratch hive: the main clone on `main` and the epic container's seat worktree."""

    def __init__(self, tmp_path: Path, monkeypatch):
        ws = tmp_path / "ws"
        self.main = ws / "github" / "myorg" / "myrepo"
        self.main.mkdir(parents=True)
        self.tools = tmp_path / "tools"
        self.tools.mkdir()
        (self.tools / "gen.py").write_text(GENERATOR)
        (self.tools / "resolve.py").write_text(RESOLVER)
        self.log = tmp_path / "calls.jsonl"
        (tmp_path / "home").mkdir()
        monkeypatch.setenv("GIT_WORKSPACE", str(ws))
        monkeypatch.setenv("BH_WORKTREES", str(tmp_path / "wts"))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.chdir(tmp_path)
        _git("init", "-q", "-b", "main", cwd=self.main)
        _git("config", "user.email", "t@example.com", cwd=self.main)
        _git("config", "user.name", "t", cwd=self.main)
        _write(self.main, "f.txt", "hand-written\n")
        _write(self.main, "inputs.txt", "base.txt\n")
        _write(self.main, "src/base.txt", "".join(BASE_LINES))
        _write(self.main, "src/x.txt", "x v1\n")
        _write(self.main, RETIRED, '{"retired": "v1"}\n')
        _commit(self.main, "chore: init", regen=True)
        self.entry = {"provider": "github", "org": "myorg", "repo": "myrepo", "prefix": "ag"}
        cfg = {"managed_repos": [self.entry]}
        _, self.seat, branch = worktree.ensure(cfg, "ag", "ag-epic", kind="epic")
        assert branch == BRANCH

    # ---- config -------------------------------------------------------------------------------

    def generator(self, *, name="gen", paths=("gen/*",), run=(), check=(), **extra) -> dict:
        script = [sys.executable, str(self.tools / "gen.py")]
        return {
            "name": name,
            "kind": "generator",
            "paths": list(paths),
            "run": [*script, "write", str(self.log), *run],
            "check": [*script, "check", str(self.log), *check],
            **extra,
        }

    def resolver(self, *, name="merge", paths=("ledger/*",)) -> dict:
        return {
            "name": name,
            "kind": "resolver",
            "paths": list(paths),
            "run": [
                sys.executable,
                str(self.tools / "resolve.py"),
                str(self.log),
                "{base}",
                "{ours}",
                "{theirs}",
                "{path}",
            ],
            "check": [sys.executable, "-c", "pass"],
        }

    def configure(self, *entries: dict) -> None:
        self.entry["work"] = {"conflict": {"regenerate": list(entries)}}

    # ---- observation --------------------------------------------------------------------------

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def rev(self, ref: str) -> str:
        return _git("rev-parse", ref, cwd=self.main).strip()

    def message(self, ref: str = BRANCH) -> str:
        return _git("log", "-1", "--format=%B", ref, cwd=self.main).strip()

    def parents(self, ref: str = BRANCH) -> list[str]:
        return _git("show", "-s", "--format=%P", ref, cwd=self.main).split()

    def remerge_tree(self, ref: str = BRANCH) -> str:
        first, second = self.parents(ref)
        out = _try_git("merge-tree", "--write-tree", first, second, cwd=self.main).stdout
        return out.splitlines()[0]

    def show(self, path: str, ref: str = BRANCH) -> str:
        return _git("show", f"{ref}:{path}", cwd=self.main)

    def assert_seat_clean(self) -> None:
        assert worktree.is_clean(self.seat), worktree.dirty_paths(self.seat)
        assert _try_git("rev-parse", "-q", "--verify", "MERGE_HEAD", cwd=self.seat).returncode
        assert not (self.seat / ".bh" / "regenerate-stages").exists()

    def audit(self, ref: str = BRANCH) -> list[str]:
        sha = self.rev(ref)
        first, second = self.parents(ref)
        row = {"sha": sha, "short": sha[:8], "subject": SUBJECT, "parents": [first, second]}
        return work_logic._refresh_identity_errors(self.entry, row, BRANCH, "main")

    def refresh(self, *, warn: bool = True):
        return worktree.refresh_container(self.entry, BRANCH, "main", warn=warn)

    # ---- histories ------------------------------------------------------------------------------

    def generated_only_conflict(self) -> None:
        """Both sides edit src/base.txt in distant lines and regenerate: only gen/out.txt
        conflicts (src/base.txt merges cleanly)."""
        lines = list(BASE_LINES)
        lines[0] = "line 1 (container)\n"
        _write(self.seat, "src/base.txt", "".join(lines))
        _commit(self.seat, "feat: container edits the input", regen=True)
        lines = list(BASE_LINES)
        lines[-1] = "line 10 (main)\n"
        _write(self.main, "src/base.txt", "".join(lines))
        _commit(self.main, "fix: main edits the input", regen=True)

    def hand_written_conflict(self) -> None:
        _write(self.seat, "f.txt", "container's hand edit\n")
        _commit(self.seat, "feat: container hand edit")
        _write(self.main, "f.txt", "main's hand edit\n")
        _commit(self.main, "fix: main hand edit")

    def clean_merge(self) -> None:
        _write(self.seat, "c.txt", "container only\n")
        _commit(self.seat, "feat: container file")
        _write(self.main, "m.txt", "main only\n")
        _commit(self.main, "fix: main file")

    def clean_but_stale(self) -> None:
        """The container lists src/x.txt and regenerates; main edits src/x.txt, which it does not
        list, so main is green too. The textual merge is clean and gen/out.txt is stale."""
        _write(self.seat, "inputs.txt", "base.txt\nx.txt\n")
        _commit(self.seat, "feat: container lists x", regen=True)
        _write(self.main, "src/x.txt", "x v2\n")
        _commit(self.main, "fix: main edits x")

    def retired_upstream_delete(self) -> None:
        _write(self.seat, RETIRED, '{"retired": "container"}\n')
        _commit(self.seat, "feat: container still modifies the retired file")
        _commit(self.main, "chore: retire the generated file", rm=(RETIRED,))


@pytest.fixture
def hive(tmp_path, monkeypatch) -> Hive:
    return Hive(tmp_path, monkeypatch)


@pytest.fixture
def no_commands(monkeypatch):
    """Fail the test if the tier runs any command."""

    def refuse(argv, **_kw):
        raise AssertionError(f"the tier ran {argv}")

    monkeypatch.setattr(worktree, "run_tier_command", refuse)


def _timeout_on(monkeypatch, mode: str) -> None:
    """Make every `mode` ("write" or "check") command time out, without waiting."""
    real = worktree.run_tier_command

    def runner(argv, **kw):
        if mode in argv:
            return worktree.TierCommandResult(None, "timed out")
        return real(argv, **kw)

    monkeypatch.setattr(worktree, "run_tier_command", runner)


# ---- no entries configured (the default) -----------------------------------------------------


def test_no_entries_fast_forward_is_today(hive, no_commands):
    _write(hive.main, "m.txt", "main only\n")
    _commit(hive.main, "fix: main file")

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert hive.rev(BRANCH) == hive.rev("main")
    assert (outcome.regenerated, outcome.stale, outcome.retired, outcome.reason) == ((), (), (), "")


def test_no_entries_clean_merge_is_today(hive, no_commands):
    hive.clean_merge()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert hive.message() == SUBJECT
    assert hive.parents() == [prior, hive.rev("main")]
    assert hive.rev(f"{BRANCH}^{{tree}}") == hive.remerge_tree()
    assert hive.audit() == []


def test_no_entries_conflict_aborts_exactly_as_today(hive, no_commands, capsys):
    hive.hand_written_conflict()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert outcome.conflicts == ("f.txt",)
    assert outcome.reason == ""
    assert (
        outcome.detail
        == f"container {BRANCH} is 1 commit(s) behind main and merging it CONFLICTS (f.txt)"
    )
    assert "regenerate" not in capsys.readouterr().err
    assert hive.rev(BRANCH) == prior
    hive.assert_seat_clean()


def test_no_entries_retired_upstream_delete_is_removed_with_a_trailer(hive, no_commands):
    hive.retired_upstream_delete()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert outcome.retired == (RETIRED,)
    assert hive.message() == f"{SUBJECT}\n\nBh-Retired: {RETIRED}"
    assert hive.parents() == [prior, hive.rev("main")]
    assert _try_git("cat-file", "-e", f"{BRANCH}:{RETIRED}", cwd=hive.main).returncode != 0
    hive.assert_seat_clean()
    assert hive.audit() == []


def test_no_entries_retired_plus_another_conflict_aborts_as_today(hive, no_commands):
    hive.retired_upstream_delete()
    hive.hand_written_conflict()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert set(outcome.conflicts) == {"f.txt", RETIRED}
    assert outcome.reason == ""
    assert hive.rev(BRANCH) == prior
    hive.assert_seat_clean()


def test_a_global_entry_is_ignored_by_the_refresh(hive, no_commands):
    """`work.conflict.regenerate` is per hive only (A1.7); `bh config validate`'s warning is
    tested in tests/test_config_regenerate.py."""
    hive.generated_only_conflict()
    hive.entry.pop("work", None)
    global_cfg = {"work": {"conflict": {"regenerate": [hive.generator()]}}}
    assert worktree.config.regenerate_entries(global_cfg, hive.entry) == []

    assert hive.refresh().status == "conflict"
    hive.assert_seat_clean()


# ---- entries configured: fast-forward and clean merges -----------------------------------------


def test_fast_forward_runs_no_command(hive, no_commands):
    hive.configure(hive.generator())
    _write(hive.main, "m.txt", "main only\n")
    _commit(hive.main, "fix: main file")

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert hive.rev(BRANCH) == hive.rev("main")


def test_clean_merge_with_green_checks_has_no_trailer(hive):
    hive.configure(hive.generator())
    hive.clean_merge()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert (outcome.regenerated, outcome.stale) == ((), ())
    assert hive.message() == SUBJECT
    assert hive.parents() == [prior, hive.rev("main")]
    assert hive.rev(f"{BRANCH}^{{tree}}") == hive.remerge_tree()
    assert [call["argv"][0] for call in hive.calls()] == ["check", "check"]  # no run
    hive.assert_seat_clean()
    assert hive.audit() == []


def test_clean_but_stale_file_is_regenerated_in_the_bubble(hive):
    hive.configure(hive.generator())
    hive.clean_but_stale()

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert outcome.regenerated == (("gen", "gen/out.txt"),)
    assert hive.message() == f"{SUBJECT}\n\nBh-Regenerated: gen gen/out.txt"
    assert hive.show("gen/out.txt") == _digest(hive.seat)
    assert [call["argv"][0] for call in hive.calls()].count("write") == 1  # one run
    hive.assert_seat_clean()
    assert hive.audit() == []


@pytest.mark.parametrize("failure", ["still-red", "run-timeout"])
def test_clean_merge_still_red_falls_back_to_the_plain_merge(hive, monkeypatch, capsys, failure):
    if failure == "still-red":
        hive.configure(hive.generator(run=["--noop"]))
    else:
        hive.configure(hive.generator())
        _timeout_on(monkeypatch, "write")
    hive.clean_but_stale()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert outcome.stale == ("gen",)
    assert outcome.regenerated == ()
    assert hive.message() == SUBJECT  # today's plain merge commit
    assert hive.parents() == [prior, hive.rev("main")]
    assert hive.rev(f"{BRANCH}^{{tree}}") == hive.remerge_tree()
    err = capsys.readouterr().err
    assert "WARNING:" in err and "regenerate entry gen is STALE" in err
    if failure == "run-timeout":
        assert "timed out" in outcome.reason
    hive.assert_seat_clean()
    assert hive.audit() == []


def test_a_red_resolver_check_on_a_clean_merge_is_stale(hive):
    resolver = hive.resolver()
    resolver["check"] = [sys.executable, "-c", "raise SystemExit(1)"]
    hive.configure(resolver)
    hive.clean_merge()

    outcome = hive.refresh(warn=False)

    assert outcome.status == "refreshed"
    assert outcome.stale == ("merge",)
    assert hive.message() == SUBJECT
    assert hive.calls() == []  # a resolver never runs on a clean merge
    hive.assert_seat_clean()


# ---- entries configured: conflicts -------------------------------------------------------------


def test_generated_only_conflict_is_resolved_in_a_bubble_with_a_trailer(hive):
    hive.configure(hive.generator(pythonpath=["src"]))
    hive.generated_only_conflict()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert outcome.regenerated == (("gen", "gen/out.txt"),)
    assert hive.message() == f"{SUBJECT}\n\nBh-Regenerated: gen gen/out.txt"
    assert hive.parents() == [prior, hive.rev("main")]
    assert hive.show("gen/out.txt") == _digest(hive.seat)
    hive.assert_seat_clean()
    assert hive.audit() == []
    calls = hive.calls()
    assert [call["argv"][0] for call in calls].count("write") == 1
    assert calls[0]["env"] == {
        "PYTHONPATH": str(hive.seat / "src"),
        "UV_FROZEN": "1",
        "NO_COLOR": "1",
        "OTEL_SDK_DISABLED": "true",
        "VIRTUAL_ENV": None,
        "PYTHONHOME": None,
    }


def test_mixed_conflict_aborts_and_runs_no_command(hive, no_commands):
    hive.configure(hive.generator())
    hive.generated_only_conflict()
    hive.hand_written_conflict()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert set(outcome.conflicts) == {"f.txt", "gen/out.txt"}
    assert "f.txt: no regenerate entry covers it (hand-written)" in outcome.reason
    assert hive.rev(BRANCH) == prior
    hive.assert_seat_clean()


@pytest.mark.parametrize(
    ("run", "needle"),
    [((), "was not rewritten"), (("--append",), "still holds conflict markers")],
)
def test_a_glob_covering_a_conflicting_hand_written_file_aborts_on_rule_1(hive, run, needle):
    hive.configure(hive.generator(paths=("gen/*", "f.txt"), run=run))
    hive.generated_only_conflict()
    hive.hand_written_conflict()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert f"entry 'gen': conflicted f.txt {needle} (rule 1)" in outcome.reason
    assert hive.rev(BRANCH) == prior
    hive.assert_seat_clean()


@pytest.mark.parametrize(("flag", "path"), [("--tracked", "f.txt"), ("--stray", "stray.txt")])
def test_a_generator_writing_outside_its_globs_aborts_on_rule_2(hive, flag, path):
    hive.configure(hive.generator(run=[flag]))
    hive.generated_only_conflict()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert f"entry 'gen' changed {path}, outside the globs" in outcome.reason
    assert "(rule 2)" in outcome.reason
    assert hive.rev(BRANCH) == prior
    hive.assert_seat_clean()
    assert not (hive.seat / "stray.txt").exists()  # untracked output removed


def test_a_generator_staging_outside_its_globs_aborts_on_rule_2(hive):
    hive.configure(hive.generator(run=["--stage"]))
    hive.generated_only_conflict()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert "entry 'gen': run changed the index at f.txt" in outcome.reason
    assert "(rule 2)" in outcome.reason
    assert hive.rev(BRANCH) == prior
    assert hive.show("f.txt") == "hand-written\n"
    hive.assert_seat_clean()


def test_a_generator_staging_on_a_clean_merge_falls_back_to_the_plain_merge(hive):
    hive.configure(hive.generator(run=["--stage"]))
    hive.clean_but_stale()

    outcome = hive.refresh(warn=False)

    assert outcome.status == "refreshed"
    assert outcome.stale == ("gen",)
    assert "changed the index at f.txt" in outcome.reason
    assert hive.message() == SUBJECT
    assert hive.show("f.txt") == "hand-written\n"
    hive.assert_seat_clean()
    assert hive.audit() == []


def test_the_written_bubble_is_audited_before_the_branch_moves(hive, monkeypatch):
    """Even with the index check out of the way, the merge-tree audit refuses the bubble."""
    hive.configure(hive.generator(run=["--stage"]))
    hive.generated_only_conflict()
    prior = hive.rev(BRANCH)
    monkeypatch.setattr(worktree, "_index_entries", lambda workdir: {})

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert "the bubble fails the refresh audit" in outcome.reason
    assert "differs from the clean re-merge at f.txt, which no trailer names" in outcome.reason
    assert hive.rev(BRANCH) == prior
    hive.assert_seat_clean()


def test_a_command_that_moves_head_never_moves_another_branch(hive):
    hive.configure(hive.generator(run=["--switch"]))
    hive.generated_only_conflict()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert f"HEAD is no longer refs/heads/{BRANCH}" in outcome.reason
    assert hive.rev(BRANCH) == prior
    assert hive.rev("other") == prior  # the old `update-ref HEAD` would have moved this one
    assert _git("symbolic-ref", "HEAD", cwd=hive.seat).strip() == f"refs/heads/{BRANCH}"
    hive.assert_seat_clean()


def test_staging_uses_literal_pathspecs(hive, monkeypatch):
    hive.configure(hive.generator())
    hive.generated_only_conflict()
    hive.retired_upstream_delete()
    seen: list[list[str]] = []
    real = worktree._run_git

    def spy(argv, *args, **kw):
        seen.append(list(argv))
        return real(argv, *args, **kw)

    monkeypatch.setattr(worktree, "_run_git", spy)

    assert hive.refresh().status == "refreshed"
    staging = [argv[3:5] for argv in seen if {"add", "rm"} & set(argv[3:5])]
    assert ["--literal-pathspecs", "rm"] in staging
    assert ["--literal-pathspecs", "add"] in staging
    assert all(pair[0] == "--literal-pathspecs" for pair in staging)


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
def test_a_tier_bubble_is_signed_when_the_seat_signs(hive, tmp_path):
    hive.configure(hive.generator())
    hive.generated_only_conflict()
    key = tmp_path / "signing"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f"t@example.com {key.with_suffix('.pub').read_text()}")
    for name, value in (
        ("gpg.format", "ssh"),
        ("user.signingkey", str(key)),
        ("gpg.ssh.allowedSignersFile", str(allowed)),
        ("commit.gpgsign", "true"),
    ):
        _git("config", name, value, cwd=hive.main)

    outcome = hive.refresh()

    assert outcome.regenerated == (("gen", "gen/out.txt"),)
    assert "\ngpgsig " in _git("cat-file", "commit", BRANCH, cwd=hive.main)
    assert _try_git("verify-commit", BRANCH, cwd=hive.main).returncode == 0


def test_a_failed_plain_merge_after_the_tier_is_named_as_such(hive, tmp_path):
    hive.configure(hive.generator(run=["--noop"]))
    hive.clean_but_stale()
    prior = hive.rev(BRANCH)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    hook = hooks / "pre-merge-commit"
    hook.write_text("#!/bin/sh\necho the merge hook refuses >&2\nexit 1\n")
    hook.chmod(0o755)
    _git("config", "core.hooksPath", str(hooks), cwd=hive.main)

    outcome = hive.refresh(warn=False)

    assert outcome.status == "conflict"
    assert "merging it FAILED" in outcome.detail and "CONFLICTS" not in outcome.detail
    assert "check still red after the tier" in outcome.reason
    assert "the tier was abandoned, then the plain merge commit failed" in outcome.reason
    assert "not eligible" not in outcome.reason
    assert hive.rev(BRANCH) == prior
    hive.assert_seat_clean()


@pytest.mark.parametrize(
    ("case", "needle"),
    [
        ("run-exit", "entry 'gen': run exited 3 (rule 4)"),
        ("check-exit", "check still red after the tier (rule 4)"),
        ("run-timeout", "entry 'gen': run timed out after 300s (rule 4)"),
    ],
)
def test_a_failing_command_aborts_the_conflict(hive, monkeypatch, case, needle):
    if case == "run-exit":
        hive.configure(hive.generator(run=["--exit"]))
    elif case == "check-exit":
        hive.configure(hive.generator(check=["--red"]))
    else:
        hive.configure(hive.generator())
        _timeout_on(monkeypatch, "write")
    hive.generated_only_conflict()
    prior = hive.rev(BRANCH)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert needle in outcome.reason
    assert hive.rev(BRANCH) == prior
    hive.assert_seat_clean()


def test_a_missing_executable_is_a_non_zero_exit(hive):
    entry = hive.generator()
    entry["run"] = [str(hive.tools / "no-such-generator")]
    hive.configure(entry)
    hive.generated_only_conflict()

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert "run exited 127 (rule 4)" in outcome.reason
    hive.assert_seat_clean()


def test_a_resolver_merges_a_three_stage_conflict(hive):
    hive.configure(hive.resolver())
    _write(hive.main, "ledger/l.txt", "a\n")
    _commit(hive.main, "chore: ledger")
    _git("merge", "-q", "main", cwd=hive.seat)  # the container forks after the ledger exists
    _write(hive.seat, "ledger/l.txt", "a\ncontainer\n")
    _commit(hive.seat, "feat: container ledger row")
    _write(hive.main, "ledger/l.txt", "a\nmain\n")
    _commit(hive.main, "fix: main ledger row")

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert outcome.regenerated == (("merge", "ledger/l.txt"),)
    assert hive.show("ledger/l.txt") == "a\ncontainer\nmain\n"
    (call,) = hive.calls()
    assert call["argv"][-1] == "ledger/l.txt"
    hive.assert_seat_clean()
    assert hive.audit() == []


def test_a_resolver_conflict_with_no_base_stage_is_not_eligible(hive, no_commands):
    hive.configure(hive.resolver())
    _write(hive.seat, "ledger/l.txt", "container\n")
    _commit(hive.seat, "feat: container adds the ledger")
    _write(hive.main, "ledger/l.txt", "main\n")
    _commit(hive.main, "fix: main adds the ledger")  # add/add: no :1: stage

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert "ledger/l.txt: it lacks an index stage" in outcome.reason
    hive.assert_seat_clean()


def test_a_path_matching_two_entries_is_not_eligible(hive, no_commands):
    hive.configure(hive.generator(), hive.generator(name="other", paths=("gen/out*",)))
    hive.generated_only_conflict()

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert "more than one regenerate entry covers it (gen, other)" in outcome.reason
    hive.assert_seat_clean()


def test_retired_delete_joins_the_regenerated_paths_in_one_bubble(hive):
    hive.configure(hive.generator())
    hive.retired_upstream_delete()
    hive.generated_only_conflict()

    outcome = hive.refresh()

    assert outcome.status == "refreshed"
    assert outcome.regenerated == (("gen", "gen/out.txt"),)
    assert outcome.retired == (RETIRED,)
    assert hive.message() == (
        f"{SUBJECT}\n\nBh-Regenerated: gen gen/out.txt\nBh-Retired: {RETIRED}"
    )
    assert _try_git("cat-file", "-e", f"{BRANCH}:{RETIRED}", cwd=hive.main).returncode != 0
    hive.assert_seat_clean()
    assert hive.audit() == []


def test_a_retired_path_in_any_other_shape_aborts(hive, no_commands):
    hive.configure(hive.generator())
    _commit(hive.seat, "feat: container deletes the retired file", rm=(RETIRED,))
    _write(hive.main, RETIRED, '{"retired": "main"}\n')
    _commit(hive.main, "fix: main still modifies it")  # delete/modify: the container deleted

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert "shape other than an upstream delete" in outcome.reason
    hive.assert_seat_clean()


def test_an_exception_inside_the_tier_aborts_with_cleanup(hive, monkeypatch):
    hive.configure(hive.generator())
    hive.generated_only_conflict()

    def explode(*_args, **_kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(worktree, "run_tier_command", explode)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert outcome.reason == "boom"
    hive.assert_seat_clean()


def test_a_cleanup_that_cannot_restore_the_seat_is_loud(hive, monkeypatch, capsys):
    hive.configure(hive.generator(run=["--exit"]))
    hive.generated_only_conflict()
    monkeypatch.setattr(worktree, "_tier_cleanup", lambda seat: False)

    outcome = hive.refresh()

    assert outcome.status == "conflict"
    assert "cleanup could NOT restore a clean seat, dirty:" in outcome.reason
    assert "cleanup could NOT restore a clean seat" in capsys.readouterr().err


# ---- the command runner -----------------------------------------------------------------------


class _HangingProc:
    pid = 4242
    stdout = None

    def __init__(self, log):
        self.log = log

    def communicate(self, timeout=None):
        self.log.append(("communicate", timeout))
        raise subprocess.TimeoutExpired("cmd", timeout)

    def kill(self):
        self.log.append(("kill",))

    def wait(self):
        self.log.append(("wait",))


def test_a_timeout_terms_then_kills_the_process_group(tmp_path):
    log: list = []
    seen: dict = {}

    def popen(argv, **kw):
        seen.update(kw)
        return _HangingProc(log)

    def killpg(pgid, sig):
        log.append(("killpg", pgid, sig))

    result = worktree.run_tier_command(
        ["gen"], cwd=tmp_path, env={}, timeout=5, popen=popen, killpg=killpg, grace=10
    )

    assert result.timed_out
    assert seen["start_new_session"] is True
    assert log[:4] == [
        ("communicate", 5),
        ("killpg", 4242, signal.SIGTERM),
        ("communicate", 10),
        ("killpg", 4242, signal.SIGKILL),
    ]


class _FinishedProc:
    pid = 4343
    returncode = 0
    stdout = None

    def communicate(self, timeout=None):
        return b"done\n", None


def test_a_finished_command_still_has_its_process_group_killed(tmp_path):
    log: list = []

    result = worktree.run_tier_command(
        ["gen"],
        cwd=tmp_path,
        env={},
        timeout=5,
        popen=lambda argv, **kw: _FinishedProc(),
        killpg=lambda pgid, sig: log.append((pgid, sig)),
    )

    assert (result.returncode, result.output) == (0, "done\n")
    assert log == [(4343, signal.SIGKILL)]


def test_the_runner_returns_exit_code_and_output(tmp_path):
    ok = worktree.run_tier_command(
        [sys.executable, "-c", "print('hi')"], cwd=tmp_path, env={}, timeout=60
    )
    missing = worktree.run_tier_command(
        [str(tmp_path / "missing")], cwd=tmp_path, env={}, timeout=60
    )

    assert (ok.returncode, ok.output.strip()) == (0, "hi")
    assert missing.returncode == 127 and not missing.timed_out


# ---- the refresh-bubble audit (A1.11) ---------------------------------------------------------


def _hand_bubble(hive: Hive, *, edit: str = "", trailers: str = "", resolve: bool = False) -> None:
    """A refresh bubble made by hand under the canonical subject."""
    res = _try_git("merge", "--no-ff", "--no-commit", "main", cwd=hive.seat)
    assert res.returncode == 0 or resolve, res.stderr
    if resolve:
        _write(hive.seat, "f.txt", "resolved by hand\n")
    if edit:
        _write(hive.seat, edit, "hand edit\n")
    _git("add", "-A", cwd=hive.seat)
    message = SUBJECT + (f"\n\n{trailers}" if trailers else "")
    _git("commit", "-q", "-m", message, cwd=hive.seat)


def test_audit_refuses_a_bubble_that_edits_a_path_no_trailer_names(hive):
    hive.clean_merge()
    _hand_bubble(hive, edit="m.txt")
    short = hive.rev(BRANCH)[:8]

    errors = hive.audit()

    assert errors == [
        f"unsafe container refresh {short} differs from the clean re-merge at m.txt, which no "
        "trailer names (a hand edit or hand resolution)"
    ]


def test_audit_refuses_a_hand_resolved_conflict(hive):
    hive.hand_written_conflict()
    _hand_bubble(hive, resolve=True)

    errors = hive.audit()

    assert any("at f.txt, which no trailer names" in error for error in errors)


def test_audit_refuses_a_trailer_outside_the_entry_globs(hive):
    hive.configure(hive.generator())
    hive.clean_merge()
    _hand_bubble(hive, edit="m.txt", trailers="Bh-Regenerated: gen m.txt")

    errors = hive.audit()

    assert any("regenerated m.txt, which is outside entry 'gen'" in error for error in errors)


def test_audit_refuses_once_the_named_entry_is_removed(hive):
    hive.configure(hive.generator())
    hive.generated_only_conflict()
    assert hive.refresh().status == "refreshed"
    assert hive.audit() == []

    hive.configure()  # the operator removes the entry while the container holds the bubble

    errors = hive.audit()

    assert any(
        "names regenerate entry 'gen', which the hive config does not have" in e for e in errors
    )


def test_audit_refuses_a_retired_trailer_for_a_path_still_in_the_tree(hive):
    hive.clean_merge()
    _hand_bubble(hive, trailers=f"Bh-Retired: {RETIRED}")

    errors = hive.audit()

    assert any(f"retires {RETIRED}, but its tree still holds it" in e for e in errors)


# ---- a folder that holds only ignored leftovers ----------------------------------------------


def _leftover(hive, folder: str) -> Path:
    (hive.main / ".git" / "info" / "exclude").write_text("__pycache__/\n")
    _write(hive.seat, f"{folder}/__pycache__/a.pyc", "leftover\n")
    return hive.seat / folder / "__pycache__" / "a.pyc"


def _script(code: str) -> list[str]:
    return [sys.executable, "-c", f"import pathlib, sys; p = pathlib.Path; {code}"]


def test_a_file_the_merge_adds_beside_leftovers_is_regenerated(hive):
    hive.configure(
        {
            "name": "inv",
            "kind": "generator",
            "paths": ["newpkg/*"],
            "run": _script("p('newpkg/inv.txt').write_text('fresh')"),
            "check": _script("sys.exit(p('newpkg/inv.txt').read_text() != 'fresh')"),
        }
    )
    hive.clean_merge()
    _write(hive.main, "newpkg/inv.txt", "old")
    _commit(hive.main, "feat: main adds the inventory")
    leftover = _leftover(hive, "newpkg")

    outcome = hive.refresh()

    assert (outcome.status, outcome.stale) == ("refreshed", ())
    assert outcome.regenerated == (("inv", "newpkg/inv.txt"),)
    assert leftover.exists()
    hive.assert_seat_clean()


def test_stray_output_beside_leftovers_is_removed(hive):
    hive.configure(hive.generator())
    hive.entry["work"]["conflict"]["regenerate"][0]["run"] = _script(
        "p('old/stray.txt').write_text('x')"
    )
    hive.clean_but_stale()
    leftover = _leftover(hive, "old")

    outcome = hive.refresh()

    assert (outcome.status, outcome.stale) == ("refreshed", ("gen",))
    assert not (hive.seat / "old" / "stray.txt").exists()
    assert leftover.exists()
    hive.assert_seat_clean()
